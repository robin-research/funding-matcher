"""Batch-extract funding programs from a harvested directory list into a JSONL artifact.

Runs the LangGraph scraper agent over a harvest list — a JSONL of directory entries
(`{title, source_url, provided_urls:[{text,url}]}`), e.g. collected from a funding database — and appends one JSONL line per emitted ScrapedProgram. No database / staging / API — the JSONL is
the frozen extraction that `generate_seed.py` later turns into a seed.

Design:
- Resumable: skips entries whose `source_url` is already in the output (every processed entry
  writes >=1 line, including the agent's own gave-ups). See `entry_url`.
- Rate-limit tolerant: the agent throttles SGAI + retries the LLM; a per-entry SIGALRM
  timeout bounds each entry. A HARD error (timeout/exception) writes nothing, so a
  re-run retries that entry.
- No-link entries short-circuit to a `gave-up:no-content` line (no wasted LLM call).
- Each link's text is passed as the per-URL `comment` hint to the agent.

Run from repo root (API keys from `.env`):
  uv run --env-file .env python db_seed/scrape_to_jsonl.py \
    --input harvest.jsonl --output db_seed/scraped_programs.jsonl --limit 50
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import signal
import sys
from contextlib import contextmanager

# Allow `from src...` when run as a plain script from repo root.
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from src.assistants.scraper.graph import graph  # noqa: E402

DEFAULT_DATASET = os.environ.get("SCRAPE_DATASET", "scraped")
JOB_TIMEOUT_S = int(os.environ.get("SCRAPE_JOB_TIMEOUT_S", "300"))


def entry_url(entry: dict) -> str:
    """The directory entry's own page (`source_url` in the harvest list)."""
    return entry.get("source_url") or ""


@contextmanager
def _time_limit(seconds: int):
    """Abort the wrapped block after `seconds` (SIGALRM, Unix only; no-op elsewhere)."""
    sigalrm = getattr(signal, "SIGALRM", None)
    alarm = getattr(signal, "alarm", None)
    if seconds <= 0 or sigalrm is None or alarm is None:
        yield
        return

    def _handler(_signum, _frame):
        raise TimeoutError(f"entry exceeded {seconds}s")

    old = signal.signal(sigalrm, _handler)
    alarm(seconds)
    try:
        yield
    finally:
        alarm(0)
        signal.signal(sigalrm, old)


def load_done(path: str) -> set:
    done = set()
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    done.add(entry_url(json.loads(line)))
                except Exception:
                    pass
    done.discard("")
    return done


def to_provided(entry: dict) -> list:
    """Harvest-list provided_urls [{text,url}] -> agent seeds [{url, comment}] (text = hint)."""
    out = []
    for u in entry.get("provided_urls", []) or []:
        if u.get("url"):
            item = {"url": u["url"]}
            if u.get("text"):
                item["comment"] = u["text"]
            out.append(item)
    return out


def gaveup_line(entry: dict, reason: str) -> dict:
    # New single-`sources` shape (matches ScrapedProgram). The attempted seed URL is
    # kept as the lone source so the record has an identity; generate_seed drops
    # gave-ups anyway, but this keeps the JSONL schema-consistent.
    seed = (entry.get("provided_urls") or [{}])[0].get("url", "")
    sources = (
        [{"title": entry.get("title") or "Programmseite", "url": seed,
          "type": "pdf" if seed.split("?", 1)[0].rstrip("/").lower().endswith(".pdf") else "html"}]
        if seed else []
    )
    return {
        "name": entry.get("title") or "(unbekannt)",
        "organization": "(unbekannt)",
        "description": "",
        "sources": sources,
        "status": f"gave-up:{reason}",
        "confidence": "low",
        "notes": "",
        "group_id": None,
        "provided_urls": to_provided(entry),
        "source_url": entry_url(entry),
        "source_title": entry.get("title"),
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", required=True,
                    help="harvest list JSONL ({title, source_url, provided_urls:[{text,url}]} per line)")
    ap.add_argument("--output", default="db_seed/scraped_programs.jsonl")
    ap.add_argument("--limit", type=int, default=0, help="process only the first N entries (0 = all)")
    ap.add_argument("--dataset", default=DEFAULT_DATASET,
                    help=f"dataset tag carried into the extraction (default {DEFAULT_DATASET})")
    ap.add_argument("--tier", default=os.environ.get("SCRAPE_TIER", "standard"),
                    choices=["sparsam", "standard", "gruendlich"],
                    help="budget tier: caps SGAI credits (5/20/40) and selects the reasoning model")
    args = ap.parse_args()

    entries = []
    with open(args.input, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                entries.append(json.loads(line))
    if args.limit:
        entries = entries[: args.limit]

    done = load_done(args.output)
    todo = [e for e in entries if entry_url(e) not in done]
    sys.stderr.write(f"{len(entries)} entries | {len(done)} already done | processing {len(todo)}\n")

    written = ok = partial = gaveup = errors = 0
    with open(args.output, "a", encoding="utf-8") as out:
        for i, e in enumerate(todo, 1):
            src = entry_url(e)
            provided = to_provided(e)
            try:
                if not provided:
                    progs = [gaveup_line(e, "no-content")]
                else:
                    state = {
                        "messages": [],
                        "provided_urls": provided,
                        # The listing's own title — the agent's anchor for recognising the right
                        # page again after repairing a stale seed link (see <REPARATUR>).
                        "program_hint": e.get("title") or "",
                        "dataset": args.dataset,
                        "tier": args.tier,
                        "extracted_at": datetime.date.today().isoformat(),
                    }
                    with _time_limit(JOB_TIMEOUT_S):
                        res = graph.invoke(state, config={"recursion_limit": 30})
                    emitted = res.get("agent_response")
                    plist = list(emitted.programs) if emitted else []
                    progs = (
                        # `provided_urls` are the seeds we fed IN. The agent no longer echoes them
                        # (it returns only `sources`, the pages it actually used), and the worker
                        # path stores the job's copy authoritatively — this batch path has no
                        # worker, so it records them here. Without it the seed link that produced a
                        # program is lost, which is exactly what you want when asking why the agent
                        # landed where it did, or why it gave up.
                        [{**p.model_dump(), "provided_urls": provided,
                          "source_url": src, "source_title": e.get("title")} for p in plist]
                        if plist
                        else [gaveup_line(e, "no-content")]
                    )
            except Exception as ex:  # noqa: BLE001 - hard failure: skip (no line) so resume retries
                errors += 1
                sys.stderr.write(f"! {src} :: {type(ex).__name__}: {ex}\n")
                continue

            for p in progs:
                out.write(json.dumps(p, ensure_ascii=False) + "\n")
                written += 1
                s = p.get("status", "")
                if s == "ok":
                    ok += 1
                elif s == "partial":
                    partial += 1
                elif s.startswith("gave-up"):
                    gaveup += 1
            out.flush()
            if i % 10 == 0:
                sys.stderr.write(f"...{i}/{len(todo)} (written {written})\n")

    sys.stderr.write(
        f"\nDONE: wrote {written} programs (ok {ok}, partial {partial}, gave-up {gaveup}), "
        f"errors {errors}. -> {args.output}\n"
    )


if __name__ == "__main__":
    main()
