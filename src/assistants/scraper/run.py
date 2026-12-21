"""Standalone runner for the scraper agent — no database involved.

Feed it a single URL or a JSON jobs file; it runs the LangGraph agent per job and
prints the validated ``list[ScrapedProgram]`` as JSON. This is the proof that the
agent works end-to-end before any DB wiring (scrape_jobs / staging) exists.

Requires ``SGAI_API_KEY`` (ScrapeGraph) and ``OPENROUTER_API_KEY`` (reasoning LLM)
in the environment / .env.

Examples
--------
    # one URL, default dataset
    uv run python -m src.assistants.scraper.run "https://www.example.de/foerderung/programm/"

    # a batch of jobs (list of {provided_urls:[{role,url}], dataset})
    uv run python -m src.assistants.scraper.run --jobs jobs.json --out results.json
"""

from __future__ import annotations

import argparse
import datetime
import json
import sys
from typing import Any, Dict, List

from dotenv import load_dotenv

from src.assistants.scraper.graph import graph

load_dotenv(override=True)


def _normalise_jobs(args: argparse.Namespace) -> List[Dict[str, Any]]:
    if args.jobs:
        with open(args.jobs, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if not isinstance(data, list):
            raise SystemExit("--jobs file must contain a JSON list of job objects")
        return data
    if args.url:
        return [
            {
                "provided_urls": [{"role": "Programm", "url": args.url}],
                "dataset": args.dataset,
            }
        ]
    raise SystemExit("Provide a URL positional argument or --jobs <file>.")


def run_job(job: Dict[str, Any], default_dataset: str) -> List[Dict[str, Any]]:
    state = {
        "messages": [],
        "provided_urls": job.get("provided_urls", []),
        "dataset": job.get("dataset", default_dataset),
        "extracted_at": job.get("extracted_at", datetime.date.today().isoformat()),
    }
    result = graph.invoke(state, config={"recursion_limit": 30})
    emitted = result.get("agent_response")
    if emitted is None:
        return []
    return [p.model_dump() for p in emitted.programs]


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the funding-program scraper agent.")
    parser.add_argument("url", nargs="?", help="A single program URL to scrape.")
    parser.add_argument("--jobs", help="Path to a JSON list of job objects.")
    parser.add_argument("--dataset", default="test", help="Dataset routing key.")
    parser.add_argument("--out", help="Write the resulting programs JSON to this path.")
    args = parser.parse_args()

    jobs = _normalise_jobs(args)
    all_programs: List[Dict[str, Any]] = []
    for i, job in enumerate(jobs, 1):
        label = (job.get("provided_urls") or [{}])[0].get("url", "?")
        print(f"[{i}/{len(jobs)}] scraping {label} ...", file=sys.stderr)
        try:
            programs = run_job(job, args.dataset)
        except Exception as err:  # noqa: BLE001 - report and continue the batch
            print(f"    job failed: {type(err).__name__}: {err}", file=sys.stderr)
            continue
        statuses = ", ".join(p.get("status", "?") for p in programs) or "(none)"
        print(f"    -> {len(programs)} program(s): {statuses}", file=sys.stderr)
        all_programs.extend(programs)

    output = json.dumps(all_programs, ensure_ascii=False, indent=2)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            fh.write(output + "\n")
        print(f"wrote {len(all_programs)} program(s) to {args.out}", file=sys.stderr)
    else:
        print(output)


if __name__ == "__main__":
    main()
