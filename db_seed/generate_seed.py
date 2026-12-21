"""Seed generator: turns a program list into supabase/seed.sql.

Supported inputs (one per run, selected by flag):
  --from-json / --use-example-data  ROBIN JSON (bundled: example_programs.json, fictional)
  --from-xlsx                       Excel sheet, one program per row (layout below)
  --from-scraped                    ScrapedProgram JSONL (db_seed/scrape_to_jsonl.py output)

The generated seed.sql is dataset-scoped: it DELETEs the chosen dataset and
re-INSERTs it, ending with ON CONFLICT DO NOTHING.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import List, Dict, Any

import openpyxl

SUPABASE_DIR = Path(__file__).resolve().parents[1] / "supabase"
OUT_SQL = SUPABASE_DIR / "seed.sql"


def load_rows_from_json(json_path: Path) -> List[Dict[str, str]]:
    """Load rows from a JSON file and map fields to the seed schema.

    Mapping (description is one merged markdown-ish blob now):
      - name <- funding_opportunity_name
      - organization <- funding_body_name
      - url <- funding_opportunity_url
      - description <- funding_objective + general_description + structured extras
      - code <- "" (empty)
    """
    data: Any
    with open(json_path, "r", encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, list):
        raise ValueError("Expected a JSON array of objects in the input file")
    rows: List[Dict[str, str]] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        name = str(item.get("funding_opportunity_name") or "").replace("'", "''")
        org = str(item.get("funding_body_name") or "").replace("'", "''")
        url = str(item.get("funding_opportunity_url") or "").replace("'", "''")
        objective = str(item.get("funding_objective") or "").strip()
        general = str(item.get("general_description") or "").strip()
        # Build additional structured details if provided
        extras: List[str] = []
        ga = item.get("geographical_area")
        if ga is not None:
            extras.append(f"Geografischer Bereich: {str(ga)}.")
        famax = item.get("funding_amount_max")
        if famax is not None:
            try:
                famax_fmt = f"{int(famax):,}"
            except Exception:
                famax_fmt = str(famax)
            extras.append(f"Maximale Fördersumme: {famax_fmt} EUR.")
        famin = item.get("funding_amount_min")
        if famin is not None:
            try:
                famin_fmt = f"{int(famin):,}"
            except Exception:
                famin_fmt = str(famin)
            extras.append(f"Minimale Fördersumme: {famin_fmt} EUR.")
        dur = item.get("project_duration_max_months")
        if dur is not None:
            extras.append(f"Maximale Projektdauer: {dur} Monate.")
        # Funding conditions (list of strings)
        fc = item.get("funding_conditions")
        if isinstance(fc, list) and fc:
            conds: List[str] = []
            for c in fc:
                try:
                    s = str(c).strip()
                except Exception:
                    continue
                if not s:
                    continue
                s = s.rstrip(".")
                conds.append(s)
            if conds:
                extras.append("Förderbedingungen: " + "; ".join(conds) + ".")

        # Single description: objective paragraph, then general description,
        # then a paragraph of structured details. Blank-line separators keep
        # it readable as plain text and valid as markdown.
        parts: List[str] = []
        if objective:
            parts.append(objective)
        if general:
            parts.append(general)
        if extras:
            parts.append(" ".join(extras))
        description = "\n\n".join(parts)

        rows.append({
            "name": name,
            "organization": org,
            "url": url,
            "description": description.replace("'", "''"),
            "code": "",
        })
    return rows


def load_rows_from_xlsx(xlsx_path: Path) -> List[Dict[str, str]]:
    """Load rows from an Excel sheet with one funding program per row.

    Expected sheet layout (row 2 = headers, rows 3+ = data). All textual fields
    are merged into a single description blob.
      A  Aktiv/Inaktiv
      B  Letzte Aktualisierung
      C  Name Fördergeber       → organization
      D  Fördergeber            (funder type)
      E  Antragsberechtigte     (eligible applicants)
      F  Förderschwerpunkt      (focus areas — description lead-in)
      G  Name Förderungen       → name
      H  Förderumfang           (funding scope)
      I  Art der Förderung      (funding type)
      J  Antragszeitraum        (deadline)
      K  Links                  → url
      L  Gut zu wissen          (conditions/notes)
      M  Beschreibung           (body text)
    """
    import datetime

    # Column letter → 1-based index mapping for the fixed layout above
    COL = {"A": 1, "B": 2, "C": 3, "D": 4, "E": 5, "F": 6, "G": 7,
            "H": 8, "I": 9, "J": 10, "K": 11, "L": 12, "M": 13}

    DATA_START = 3  # row 2 is the header row

    wb = openpyxl.load_workbook(xlsx_path, data_only=True)
    ws = wb.active

    def _cell(row_idx: int, col: str) -> str:
        val = ws.cell(row=row_idx, column=COL[col]).value  # type: ignore[union-attr]
        if val is None:
            return ""
        if isinstance(val, datetime.datetime):
            return val.strftime("%Y-%m-%d")
        return " ".join(str(val).split())  # collapse newlines and extra whitespace

    rows: List[Dict[str, str]] = []
    for row_idx in range(DATA_START, (ws.max_row or DATA_START) + 1):  # type: ignore[operator]
        name_raw = _cell(row_idx, "G").strip("\xa0").strip()
        if not name_raw:
            continue

        org = _cell(row_idx, "C")
        url = _cell(row_idx, "K")
        foerderschwerpunkt = _cell(row_idx, "F").strip("\xa0").strip()
        beschreibung = _cell(row_idx, "M").strip("\xa0").strip()

        extras: List[str] = []
        funder_type = _cell(row_idx, "D")
        if funder_type:
            extras.append(f"Fördergebertyp: {funder_type}.")
        art = _cell(row_idx, "I")
        if art:
            extras.append(f"Art der Förderung: {art}.")
        applicants = _cell(row_idx, "E")
        if applicants:
            extras.append(f"Antragsberechtigte: {applicants}.")
        foerderumfang = _cell(row_idx, "H")
        if foerderumfang:
            extras.append(f"Förderumfang: {foerderumfang}.")
        zeitraum = _cell(row_idx, "J")
        if zeitraum:
            extras.append(f"Antragszeitraum: {zeitraum}.")
        gut_zu_wissen = _cell(row_idx, "L")
        if gut_zu_wissen:
            extras.append(f"Gut zu wissen: {gut_zu_wissen}.")

        # Single description: focus area, body, then structured extras as a
        # final paragraph. Beschreibung (M) appears once — the previous split
        # version duplicated it across description and requirements.
        parts: List[str] = []
        if foerderschwerpunkt:
            parts.append(foerderschwerpunkt)
        if beschreibung:
            parts.append(beschreibung)
        if extras:
            parts.append(" ".join(extras))
        description = "\n\n".join(parts)

        rows.append({
            "name": name_raw.replace("'", "''"),
            "organization": org.replace("'", "''"),
            "url": url.replace("'", "''"),
            "description": description.replace("'", "''"),
            "code": "",
        })
    return rows


def _sql_text(v: Any) -> str:
    """SQL text literal (or NULL). Escapes single quotes here (raw values in)."""
    if v is None:
        return "NULL"
    return "'" + str(v).replace("'", "''") + "'"


def _sql_json(v: Any) -> str:
    """SQL jsonb literal (or NULL)."""
    if v is None:
        return "NULL"
    return "'" + json.dumps(v, ensure_ascii=False).replace("'", "''") + "'::jsonb"


def _url_type(u: str) -> str:
    base = (u or "").split("?", 1)[0].rstrip("/").lower()
    return "pdf" if base.endswith(".pdf") else "html"


def _unify_sources(p: Dict[str, Any]) -> List[Dict[str, str]]:
    """Merge a program's URL fields into one ranked, de-duplicated `sources` list —
    main page first. Mirrors supabase/migrations/20260707000000_unify_program_sources.sql
    so a from-scratch reseed produces the same shape as a migrated DB.

    Handles both jsonl shapes: OLD (canonical_url + canonical_urls + sources) and NEW
    (sources only). Order/dedup: the main page (canonical_url, if present) first, then
    existing `sources` in order, then `canonical_urls` extras. Dedup is case- and
    trailing-slash-insensitive.
    """
    name = str(p.get("name") or "").strip()
    out: List[Dict[str, str]] = []
    seen: set = set()

    def add(url: Any, title: Any, typ: Any = None) -> None:
        url = str(url or "").strip()
        if not url:
            return
        key = url.rstrip("/").lower()
        if key in seen:
            return
        seen.add(key)
        out.append({
            "title": (str(title).strip() if title else "") or "Referenz",
            "url": url,
            "type": typ if typ in ("html", "pdf") else _url_type(url),
        })

    cu = str(p.get("canonical_url") or "").strip()
    if cu:
        add(cu, name or "Programmseite", _url_type(cu))
    for s in (p.get("sources") or []):
        if isinstance(s, dict):
            add(s.get("url"), s.get("title"), s.get("type"))
    for c in (p.get("canonical_urls") or []):
        if isinstance(c, dict):
            add(c.get("url"), c.get("role"))
    return out


def load_rows_from_scraped(jsonl_path: Path) -> List[Dict[str, Any]]:
    """Load rows from a ScrapedProgram JSONL (output of db_seed/scrape_to_jsonl.py).

    Drops `gave-up*` entries (nothing usable was produced). Keeps `ok` + `partial` visible and
    `needs_human` **hidden** (`row["hidden"]`): content WAS found, it just couldn't be attributed
    safely, so the record is worth storing and monitoring — a curator sees it in the admin panel
    and un-hides it once resolved — but it must not reach search.

    Maps to the funding_programs
    schema: `url` = the main source (sources[0]); provenance lives in `source_meta`
    with the single ranked `sources` list (canonical_url/canonical_urls merged in via
    `_unify_sources`, matching the DB migration). `code` is left empty — the codegen
    worker fills it on insert.
    """
    rows: List[Dict[str, Any]] = []
    with open(jsonl_path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            p = json.loads(line)
            status = str(p.get("status") or "")
            if status.startswith("gave-up"):
                continue
            name = str(p.get("name") or "").strip()
            org = str(p.get("organization") or "").strip()
            sources = _unify_sources(p)
            url = sources[0]["url"] if sources else str(p.get("canonical_url") or "").strip()
            desc = str(p.get("description") or "").strip()
            if not name or not org or not url:
                continue  # name/organization/url are NOT NULL
            # Fold the old split-uncertain flag into notes (as the migration does).
            notes = str(p.get("notes") or "")
            if p.get("split_uncertain") and "Aufteilung unsicher" not in notes:
                notes = (notes + " Aufteilung unsicher — bitte prüfen.").strip()
            source_meta = {
                "provided_urls": p.get("provided_urls"),
                "sources": sources,
                "confidence": p.get("confidence"),
                "status": status,
                "notes": notes,
                # provenance: the directory entry this program came from
                "source_url": p.get("source_url"),
            }
            rows.append({
                "name": name.replace("'", "''"),
                "organization": org.replace("'", "''"),
                "url": url.replace("'", "''"),
                "description": desc.replace("'", "''"),
                "code": "",
                "group_id": p.get("group_id"),
                "language": "de",
                "source_meta": source_meta,
                # Kept + monitored, but out of search until a curator resolves it.
                "hidden": status == "needs_human",
            })
    return rows


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate Supabase seed data.")
    parser.add_argument(
        "--from-json",
        dest="json_path",
        type=str,
        default=None,
        help="Path to a JSON file (e.g., db_seed/example_programs.json) to generate seed rows from.",
    )
    parser.add_argument(
        "--use-example-data",
        action="store_true",
        help="Use the bundled db_seed/example_programs.json (10 fictional example programs).",
    )
    parser.add_argument(
        "--from-xlsx",
        dest="xlsx_path",
        type=str,
        default=None,
        help="Path to an Excel (.xlsx) file to generate seed rows from.",
    )
    parser.add_argument(
        "--from-scraped",
        dest="scraped_path",
        type=str,
        default=None,
        help="Path to a ScrapedProgram JSONL (db_seed/scrape_to_jsonl.py output) to seed from.",
    )
    parser.add_argument(
        "--dataset",
        dest="dataset",
        type=str,
        default=None,
        help=(
            "Dataset tag stored in the 'dataset' column (e.g. 'default', 'scraped'). "
            "Defaults to 'default' for JSON and xlsx, "
            "and 'scraped' for scraped input."
        ),
    )
    args = parser.parse_args()

    xlsx_path: Path | None = None
    if args.xlsx_path:
        xlsx_path = Path(args.xlsx_path)

    json_path: Path | None = None
    if args.json_path:
        json_path = Path(args.json_path)
    elif args.use_example_data:
        json_path = Path(__file__).resolve().parent / "example_programs.json"

    if args.scraped_path is not None:
        dataset = args.dataset or "scraped"
        rows = load_rows_from_scraped(Path(args.scraped_path))
    elif xlsx_path is not None:
        dataset = args.dataset or "default"
        rows = load_rows_from_xlsx(xlsx_path)
    elif json_path is not None:
        dataset = args.dataset or "default"
        rows = load_rows_from_json(json_path)
    else:
        parser.error(
            "No input source given. Use one of: --from-scraped, "
            "--from-xlsx, or --from-json/--use-example-data."
        )

    # Stamp every row with the dataset tag. The optional provenance columns
    # (group_id/language/source_meta) are read with .get() below — non-scraped
    # datasets simply don't set them and get NULL.
    for r in rows:
        r["dataset"] = dataset

    # funding_programs.id is uuidv5(url|name), so two rows sharing BOTH would collide and the
    # trailing ON CONFLICT DO NOTHING would silently drop one. Drop them here instead, loudly,
    # so the emitted count is the count that can actually land (see the verification block below).
    seen: Dict[str, int] = {}
    deduped: List[Dict[str, Any]] = []
    for r in rows:
        key = f"{r['url']}|{r['name']}"
        if key in seen:
            seen[key] += 1
            continue
        seen[key] = 1
        deduped.append(r)
    if len(deduped) != len(rows):
        dropped = len(rows) - len(deduped)
        print(f"WARNING: dropped {dropped} duplicate row(s) sharing url|name (would collide on the "
              f"uuidv5 primary key):")
        for key, n in sorted(seen.items(), key=lambda kv: -kv[1]):
            if n > 1:
                print(f"  {n}x  {key}")
        rows = deduped

    OUT_SQL.parent.mkdir(parents=True, exist_ok=True)
    with OUT_SQL.open("w", encoding="utf-8") as f:
        f.write("-- Auto-generated seed file. Deterministic and re-runnable.\n")
        f.write("BEGIN;\n")
        f.write(f"DELETE FROM public.funding_programs WHERE dataset = '{dataset}';\n")
        f.write(
            "INSERT INTO public.funding_programs (name, organization, url, description, code, dataset, group_id, language, source_meta, hidden)\nVALUES\n"
        )
        total = len(rows)
        for idx, r in enumerate(rows, start=1):
            code_blob = r["code"]
            line = (
                "  ("
                f"'{r['name']}', "
                f"'{r['organization']}', "
                f"'{r['url']}', "
                f"'{r['description']}', "
                f"$py${code_blob}$py$, "
                f"'{r['dataset']}', "
                f"{_sql_text(r.get('group_id'))}, "
                f"{_sql_text(r.get('language'))}, "
                f"{_sql_json(r.get('source_meta'))}, "
                f"{'true' if r.get('hidden') else 'false'}"
                ")"
            )
            if idx < total:
                line += ","
            f.write(line + "\n")
        f.write("ON CONFLICT DO NOTHING;\n")

        # Floor for the „Änderungsverlauf": revisions are diffed against the PREVIOUS stored
        # one, so a seeded program with an empty history renders its first agent change as
        # plain text (no green/red) and cannot revert it. The id comes from the
        # uuidv5(url|name) trigger, so select it back rather than recomputing it here.
        # Idempotent (NOT EXISTS), and in the same transaction as the inserts.
        f.write(
            "INSERT INTO public.funding_program_revisions "
            "(program_id, description, origin, notes, created_by)\n"
            "SELECT p.id, p.description, 'baseline', "
            "'Ausgangsversion — Stand beim Seeding.', 'seed'\n"
            "FROM public.funding_programs p\n"
            f"WHERE p.dataset = '{dataset}' AND p.description IS NOT NULL\n"
            "  AND NOT EXISTS (SELECT 1 FROM public.funding_program_revisions r "
            "WHERE r.program_id = p.id);\n"
        )

        # Verify inside the transaction: without this a single bad row aborts the tx, psql
        # still exits 0 (unless ON_ERROR_STOP) and the dataset ends up silently EMPTY. A
        # mismatch here rolls the whole seed back with a message naming both numbers.
        f.write(
            "DO $verify$\nDECLARE n int;\nBEGIN\n"
            f"  SELECT count(*) INTO n FROM public.funding_programs WHERE dataset = '{dataset}';\n"
            f"  IF n <> {len(rows)} THEN\n"
            f"    RAISE EXCEPTION 'seed verification failed for dataset {dataset}: "
            f"expected {len(rows)} row(s), found %', n;\n"
            "  END IF;\n"
            f"  RAISE NOTICE 'seed verified: % row(s) in dataset {dataset}', n;\n"
            "END\n$verify$;\n"
        )
        f.write("COMMIT;\n")
    print(f"Wrote {len(rows)} rows to {OUT_SQL} (dataset={dataset!r})")


if __name__ == "__main__":
    main()
