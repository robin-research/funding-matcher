"""Data access for scrape-job enqueue, staging review, and promotion.

Sync Supabase calls (mirrors ``src/search/programs_repo.py``); the async router awaits
nothing here — it just calls these. Promotion is the ONLY writer to ``funding_programs``
in this flow; it inserts a new row or updates a curator-chosen existing one. Code & tags are
generated at **review time** (``generate_staging``); ``promote`` copies those reviewed artifacts
and stamps ``code_generated_at`` / ``tags_extracted_at`` so the codegen/tagging triggers **skip**
(what the curator approved is final). Writing ``description`` still fires the vectorstore outbox
(no skip-marker) → re-embed. A later ``update_program`` description edit re-fires all three.
See docs/ingestion.md.
"""

from __future__ import annotations

import logging
import re
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Union
from uuid import UUID

logger = logging.getLogger(__name__)


# --- errors the router maps to HTTP status codes -------------------------------
class IngestError(Exception):
    pass


class StagingNotFound(IngestError):
    pass


class StagingConflict(IngestError):
    """Staging row already reviewed (approved/rejected)."""


class PromotionTargetNotFound(IngestError):
    pass


class DuplicateProgram(IngestError):
    """A new insert collided with an existing program (same url|name)."""


class ProgramNotFound(IngestError):
    """No funding_programs row with the given id."""


class SourceDiffConflict(IngestError):
    """A batch of per-hunk decisions was submitted against a diff that has since changed (the
    source was re-checked, or its rules changed). The curator must re-review — → HTTP 409."""


def _client():
    from src.config import get_settings
    from supabase import create_client

    settings = get_settings()
    return create_client(settings.supabase_url, settings.supabase_service_role_key)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _expected_program_id(url: str, name: str) -> str:
    """Mirror the funding_programs_set_id trigger: uuidv5(url|name)."""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"{url}|{name}"))


def _norm_url(u: Optional[str]) -> str:
    """Normalize a URL for duplicate comparison: drop scheme, leading www,
    query/fragment, and trailing slash; lowercase."""
    s = (u or "").strip().lower()
    if not s:
        return ""
    s = re.sub(r"^https?://", "", s)
    s = re.sub(r"^www\.", "", s)
    s = s.split("#", 1)[0].split("?", 1)[0]
    return s.rstrip("/")


def _program_url_set(row: Dict[str, Any]) -> set:
    """Every normalized reference URL of a program/staging row: the canonical ``url``
    plus everything in source_meta (canonical_urls, provided_urls, sources)."""
    urls: set = set()
    n = _norm_url(row.get("url"))
    if n:
        urls.add(n)
    sm = row.get("source_meta") or {}
    if isinstance(sm, dict):
        for key in ("canonical_urls", "provided_urls", "sources"):
            for item in (sm.get(key) or []):
                val = item.get("url") if isinstance(item, dict) else (item if isinstance(item, str) else None)
                nn = _norm_url(val)
                if nn:
                    urls.add(nn)
    return urls


def find_duplicate_programs(
    staging_id: UUID, exclude_id: Optional[str] = None, limit: int = 20
) -> List[Dict[str, Any]]:
    """Existing programs that share ANY reference URL with the staged program — the
    suspected-duplicate signal shown at review time.

    Overlap is computed across every reference on both sides (the canonical ``url`` plus
    source_meta's canonical_urls / provided_urls / sources), so a shared subpage or PDF
    counts as a match, not just the main URL. Any overlap → suspected duplicate.

    Scans the dataset's programs in Python (fine at the current scale; a normalized
    ``program_urls`` index table is the scale-up path if this ever gets hot)."""
    staged = get_staging(staging_id)
    if staged is None:
        return []
    staged_set = _program_url_set(staged)
    if not staged_set:
        return []
    dataset = staged.get("dataset")

    sb = _client()
    out: List[Dict[str, Any]] = []
    page_size = 1000
    start = 0
    while True:
        q = sb.table("funding_programs").select("id,name,organization,url,source_meta")
        if dataset:
            q = q.eq("dataset", dataset)
        rows = q.range(start, start + page_size - 1).execute().data or []
        for r in rows:
            rid = str(r.get("id"))
            if exclude_id and rid == str(exclude_id):
                continue
            if _program_url_set(r) & staged_set:
                out.append({
                    "id": rid, "name": r.get("name", ""),
                    "organization": r.get("organization", ""), "url": r.get("url", ""),
                })
                if len(out) >= limit:
                    return out
        if len(rows) < page_size:
            break
        start += page_size
    return out


# --- enqueue -------------------------------------------------------------------
def enqueue_job(
    provided_urls: List[Dict[str, str]],
    dataset: str,
    requested_by: Optional[str] = None,
    tier: str = "standard",
) -> Dict[str, Any]:
    sb = _client()
    payload = {
        "provided_urls": provided_urls,
        "dataset": dataset,
        "requested_by": requested_by,
        "tier": tier,
        "status": "queued",
    }
    resp = sb.table("scrape_jobs").insert(payload).execute()
    row = (resp.data or [{}])[0]
    logger.info(
        "enqueued scrape_job=%s (%d url(s), tier=%s)", row.get("id"), len(provided_urls), tier
    )
    return row


_JOB_FIELDS = (
    "id,provided_urls,dataset,status,tier,requested_by,attempts,error,result_count,"
    "created_at,claimed_at,processed_at"
)


def list_jobs(status: Optional[str] = None, limit: int = 20) -> List[Dict[str, Any]]:
    """Recent scrape jobs (most recent first), for the admin 'Aufträge' list."""
    sb = _client()
    q = sb.table("scrape_jobs").select(_JOB_FIELDS)
    if status:
        q = q.eq("status", status)
    resp = q.order("created_at", desc=True).limit(limit).execute()
    return resp.data or []


# --- staging review ------------------------------------------------------------
_LIST_FIELDS = (
    "id,job_id,name,organization,url,dataset,group_id,scrape_status,confidence,"
    "review_status,promotion_target,promoted_program_id,reviewer,reviewed_at,"
    "promoted_at,created_at,code_status,tags_status"
)


def list_staging(
    review_status: Optional[str] = None,
    dataset: Optional[str] = None,
    limit: int = 50,
) -> List[Dict[str, Any]]:
    sb = _client()
    q = sb.table("scraped_programs").select(_LIST_FIELDS)
    if review_status:
        q = q.eq("review_status", review_status)
    if dataset:
        q = q.eq("dataset", dataset)
    resp = q.order("created_at", desc=True).limit(limit).execute()
    return resp.data or []


def get_staging(staging_id: UUID) -> Optional[Dict[str, Any]]:
    sb = _client()
    resp = (
        sb.table("scraped_programs")
        .select("*")
        .eq("id", str(staging_id))
        .limit(1)
        .execute()
    )
    rows = resp.data or []
    return rows[0] if rows else None


def reject(staging_id: UUID, reviewer: Optional[str] = None, reason: Optional[str] = None) -> Dict[str, Any]:
    row = get_staging(staging_id)
    if row is None:
        raise StagingNotFound(str(staging_id))
    if row["review_status"] != "pending":
        raise StagingConflict(f"already {row['review_status']}")
    sb = _client()
    patch: Dict[str, Any] = {"review_status": "rejected", "reviewer": reviewer, "reviewed_at": _now()}
    if reason:
        logger.info("rejecting staging=%s comment=%s", staging_id, reason[:200])
        sm = dict(row.get("source_meta") or {})
        sm["review_comment"] = reason
        patch["source_meta"] = sm
    resp = (
        sb.table("scraped_programs").update(patch).eq("id", str(staging_id)).execute()
    )
    return (resp.data or [{}])[0]


def generate_staging(staging_id: UUID) -> Dict[str, Any]:
    """Kick off review-time code + tag generation for a staged program.

    Marks the row 'running' and enqueues a codegen + a tagging outbox event with
    ``payload.target='scraped_program'`` so the SAME workers process it and write
    the artifacts back to the staging row (no API/model coupling).
    """
    row = get_staging(staging_id)
    if row is None:
        raise StagingNotFound(str(staging_id))
    if row["review_status"] != "pending":
        raise StagingConflict(f"already {row['review_status']}")

    sb = _client()
    sid = str(staging_id)
    desc = row.get("description") or ""
    sb.table("scraped_programs").update(
        {
            "code_status": "running", "code_error": None,
            "tags_status": "running", "tags_error": None,
            "generated_at": _now(),
        }
    ).eq("id", sid).execute()

    # event_type is constrained to insert|update; the worker ignores it and routes
    # on payload.target, so 'insert' is just a label here.
    sb.table("program_codegen_outbox").insert(
        {
            "aggregate_id": sid,
            "event_type": "insert",
            "payload": {
                "id": sid, "description": desc, "target": "scraped_program",
                "tier": row.get("tier") or "sparsam",
            },
        }
    ).execute()
    sb.table("program_tagging_outbox").insert(
        {
            "aggregate_id": sid,
            "event_type": "insert",
            "payload": {
                "id": sid, "name": row["name"], "url": row["url"],
                "description": desc, "dataset": row["dataset"], "target": "scraped_program",
            },
        }
    ).execute()
    logger.info("enqueued review-time generation for staging=%s", staging_id)
    return get_staging(staging_id)  # type: ignore[return-value]


def promote(
    staging_id: UUID,
    promotion_target: Optional[UUID] = None,
    reviewer: Optional[str] = None,
    overrides: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Approve a staging row and write it into funding_programs.

    ``promotion_target=None`` creates a new program; a UUID updates that existing
    program (curator's deliberate choice). Returns ``{program_id, action}``.
    """
    row = get_staging(staging_id)
    if row is None:
        raise StagingNotFound(str(staging_id))
    if row["review_status"] != "pending":
        raise StagingConflict(f"already {row['review_status']}")

    overrides = overrides or {}
    # Promotion is a pure copy: carry the reviewed code/tags and STAMP the markers
    # (code_generated_at / tags_extracted_at) so the INSERT/UPDATE triggers skip
    # (re)generation — whatever was reviewed is final, even if empty.
    now = _now()
    payload = {
        "name": overrides.get("name", row["name"]),
        "organization": overrides.get("organization", row["organization"]),
        "url": overrides.get("url", row["url"]),
        "description": overrides.get("description", row.get("description")),
        "dataset": row["dataset"],
        "group_id": row.get("group_id"),
        "language": row.get("language"),
        "source_meta": overrides.get("source_meta", row.get("source_meta")),
        "code": row.get("generated_code") or "",
        "code_generated_at": now,
        "tags": overrides.get("tags", row.get("generated_tags")) or {},
        "themes": overrides.get("themes", row.get("generated_themes")) or [],
        "tags_extracted_at": now,
        # Remember the pipeline tier so a later description edit re-generates code
        # at the same tier (seed/legacy rows default to 'sparsam').
        "tier": row.get("tier") or "sparsam",
    }

    # Visibility: a record the scraper could not attribute safely (`needs_human`) or gave up on
    # is worth keeping — sources, process log and freshness history all have value — but must not
    # reach search. Auto-hiding is ONE-WAY: promoting a now-`ok` program never un-hides one a
    # curator hid deliberately, so the update branch below only ever sets the flag, never clears it.
    _scraped_status = str(((payload.get("source_meta") or {}).get("status")) or "")
    _hide = _scraped_status == "needs_human" or _scraped_status.startswith("gave-up")

    sb = _client()
    if promotion_target is None:
        try:
            resp = sb.table("funding_programs").insert({**payload, "hidden": _hide}).execute()
        except Exception as e:  # PK collision => same url|name already exists
            msg = str(e).lower()
            if "duplicate" in msg or "unique" in msg or "primary key" in msg or "23505" in msg:
                raise DuplicateProgram(
                    "A program with this URL and name already exists — promote as an "
                    "update to it instead (set promotion_target)."
                ) from e
            raise
        data = resp.data or []
        program_id = (
            data[0].get("id") if data else _expected_program_id(payload["url"], payload["name"])
        )
        action = "created"
        # Floor for the „Änderungsverlauf": every revision is diffed against the PREVIOUS
        # stored one, so without this first row the program's first change renders as plain
        # text (no green/red) and cannot be reverted. See _ensure_program_baseline.
        _ensure_program_baseline(
            program_id, payload.get("description"),
            _sources_from_meta(payload.get("source_meta")),
            created_by=reviewer or "curator", note="Ausgangsversion bei der Übernahme.",
        )
    else:
        target = str(promotion_target)
        existing = (
            sb.table("funding_programs").select("id,description,source_meta")
            .eq("id", target).limit(1).execute()
        )
        rows = existing.data or []
        if not rows:
            raise PromotionTargetNotFound(target)
        # Capture the PRE-promote text as the floor (if this program has no history yet), so
        # the promote itself shows up as a real diff instead of an unexplained first version.
        _ensure_program_baseline(
            target, rows[0].get("description"), _sources_from_meta(rows[0].get("source_meta")),
            created_by="system", note="Ausgangsversion — Stand vor der Übernahme.",
        )
        # A promote-into-existing is a curator edit → bump the modified marker, and
        # re-anchor freshness (the content was just refreshed).
        sb.table("funding_programs").update({
            **payload, "updated_at": now, **_freshness_reset(),
            # one-way: hide when the new scrape warrants it, otherwise leave the flag alone
            **({"hidden": True} if _hide else {}),
        }).eq("id", target).execute()
        _delete_source_freshness(target)  # re-baseline each Referenz
        program_id = target
        action = "updated"
        # The promote replaced the served text → record it as a revertible curator revision.
        _record_revision(
            program_id, payload.get("description"), "curator", None,
            "Aktualisiert durch Übernahme aus der Staging-Prüfung.", None,
            reviewer or "curator",
            sources_snapshot=_sources_from_meta(payload.get("source_meta")),
        )

    sb.table("scraped_programs").update(
        {
            "review_status": "approved",
            "reviewer": reviewer,
            "reviewed_at": _now(),
            "promoted_at": _now(),
            "promoted_program_id": program_id,
            "promotion_target": str(promotion_target) if promotion_target else None,
        }
    ).eq("id", str(staging_id)).execute()

    logger.info("promoted staging=%s -> funding_programs=%s (%s)", staging_id, program_id, action)
    return {"program_id": program_id, "action": action}


def promote_all(dataset: Optional[str] = None, reviewer: Optional[str] = None) -> Dict[str, Any]:
    """Bulk-promote every pending staged program as a NEW program.

    Per-row failures (e.g. a duplicate url|name) are collected, not fatal — the
    rest still promote. Returns ``{promoted, failed, errors:[{id,name,error}]}``.
    """
    pending = list_staging(review_status="pending", dataset=dataset, limit=10000)
    promoted = failed = 0
    errors: List[Dict[str, str]] = []
    for r in pending:
        try:
            promote(UUID(r["id"]), promotion_target=None, reviewer=reviewer)
            promoted += 1
        except Exception as e:  # noqa: BLE001 - keep going; report per-row
            failed += 1
            errors.append({"id": r["id"], "name": r.get("name", ""), "error": str(e)})
    logger.info("promote_all dataset=%s promoted=%d failed=%d", dataset, promoted, failed)
    return {"promoted": promoted, "failed": failed, "errors": errors[:50]}


# --- live funding_programs CRUD (admin browse / edit / delete) -----------------
# Editing description re-fires the outbox triggers (re-embed + re-tag + re-codegen),
# all loop-safe; hard delete fires the delete trigger that removes the Milvus vector.
_PROGRAM_LIST_FIELDS = (
    "id,name,organization,url,dataset,group_id,created_at,updated_at,hidden,"
    "is_obsolete,source_check_status,source_changed_at,source_checked_at"
)

# Only these columns are curator-editable. `dataset` is intentionally NOT editable
# here (it would move the program between Milvus collections); id is trigger-derived.
# `themes` is the flat list of taxonomy labels (text[]) shown as chips; editing it
# alone does NOT re-fire the tagger (which keys on description), so manual theme
# choices persist until the description itself is edited.
_EDITABLE_PROGRAM_FIELDS = {
    "name", "organization", "url", "description", "group_id", "language", "themes",
    # source_meta holds the references (sources); tags holds the NER entities incl.
    # target_region (location tags). Editing either alone does NOT re-fire the
    # tagger (keyed on description), so manual edits persist.
    "source_meta", "tags",
    # Visibility: a hidden program stays in the DB, the admin panel and the monitoring
    # chain, but is excluded from every search path. Curator-owned — the agents never
    # set it (the rescraper escalates via needs_human instead).
    "hidden",
}


# Curator-selectable sort for the browse list → (column, descending). Dates default newest-first;
# name A–Z. Unknown/None falls back to name.
_PROGRAM_SORTS = {
    "name": ("name", False),
    "checked": ("source_checked_at", True),   # zuletzt geprüft
    "updated": ("updated_at", True),           # zuletzt bearbeitet
    "created": ("created_at", True),           # erstellt
}


def list_programs(
    dataset: Optional[str] = None,
    q: Optional[str] = None,
    limit: int = 50,
    offset: int = 0,
    obsolete: Optional[bool] = None,
    unverifiable: Optional[bool] = None,
    unreachable: Optional[bool] = None,
    needs_review: Optional[bool] = None,
    needs_approval: Optional[bool] = None,
    hidden: Optional[bool] = None,
    sort: Optional[str] = None,
) -> Dict[str, Any]:
    """Live funding programs for the admin browse list (name search + paging + sort).

    Returns ``{items: [...], total: N}`` (total ignores paging, for the pager). Filters:
    ``obsolete`` = content changed; ``unreachable`` = source down/blocked; ``unverifiable``
    = the "Nicht prüfbar" bucket (JS-thin — can't be verified by free hashing); ``hidden`` =
    excluded from search but kept and monitored (None = both). ``sort`` ∈
    {name, checked, updated, created} (see ``_PROGRAM_SORTS``); default name A–Z.
    """
    sb = _client()
    query = sb.table("funding_programs").select(_PROGRAM_LIST_FIELDS, count="exact")
    if dataset:
        query = query.eq("dataset", dataset)
    # The admin list shows hidden programs by DEFAULT (they are exactly the ones needing
    # attention); `hidden=True/False` narrows to one bucket.
    if hidden is not None:
        query = query.eq("hidden", hidden)
    if obsolete is not None:
        query = query.eq("is_obsolete", obsolete)
    if unreachable:
        query = query.eq("source_check_status", "unreachable")
    if unverifiable:
        # "Nicht prüfbar" bucket: JS-thin content that free hashing can't verify
        # (SGAI-escalation candidate).
        query = query.eq("source_check_status", "unverifiable")
    if needs_review:
        ids = _program_ids_needing_review()
        if not ids:
            return {"items": [], "total": 0}
        query = query.in_("id", ids)
    if needs_approval:
        ids = _program_ids_needing_approval()
        if not ids:
            return {"items": [], "total": 0}
        query = query.in_("id", ids)
    q = (q or "").strip()
    if q:
        query = query.ilike("name", f"%{q}%")
    col, desc = _PROGRAM_SORTS.get(sort or "name", _PROGRAM_SORTS["name"])
    # A stable secondary key (name) so ties (e.g. a shared timestamp) don't reorder between pages.
    query = query.order(col, desc=desc)
    if col != "name":
        query = query.order("name")
    resp = query.range(offset, offset + limit - 1).execute()
    return {"items": resp.data or [], "total": getattr(resp, "count", None) or 0}


def get_program(program_id: UUID) -> Optional[Dict[str, Any]]:
    """Full funding_programs row (incl. code + source_meta) for the edit form."""
    sb = _client()
    resp = (
        sb.table("funding_programs")
        .select("*")
        .eq("id", str(program_id))
        .limit(1)
        .execute()
    )
    rows = resp.data or []
    return rows[0] if rows else None


def _freshness_reset() -> Dict[str, Any]:
    """Fields that reset a program's freshness state so the worker re-baselines the
    current source (the permanent anchor is dropped — this IS a re-curation)."""
    return {
        "is_obsolete": False, "source_check_status": None,
        "source_changed_at": None, "source_checked_at": None,
    }


def _delete_source_freshness(program_id: str) -> None:
    """Drop ALL per-source freshness rows so the worker re-baselines each Referenz
    (used on promote-as-update, where the whole program was re-scraped)."""
    _client().table("program_source_freshness").delete().eq("program_id", program_id).execute()


def _reconcile_source_freshness(program_id: str, new_urls: set) -> None:
    """Reconcile per-source freshness after a reference edit:

    * a Referenz whose URL was **removed or changed** → its per-source row (and history)
      is deleted; the worker baselines the new URL fresh.
    * a **surviving** Referenz → keep its history but **re-anchor to its last-seen content**
      (the curator has reviewed → accept the current state), which clears any drift.

    So editing one link only resets that link's history; the others keep theirs (and may
    legitimately end up with different-length histories).
    """
    sb = _client()
    rows = (
        sb.table("program_source_freshness")
        .select("id,url,last_sig,last_content")
        .eq("program_id", program_id)
        .is_("deleted_at", "null")
        .execute()
        .data
        or []
    )
    now = _now()
    for r in rows:
        if r.get("url") not in new_urls:
            # SOFT-delete (kept + revertible) rather than destroy the reference's monitoring history.
            sb.table("program_source_freshness").update({"deleted_at": now, "updated_at": now}) \
                .eq("id", r["id"]).execute()
        else:
            sb.table("program_source_freshness").update({
                "anchor_sig": r.get("last_sig"), "anchor_content": r.get("last_content"),
                "anchor_at": now, "status": None, "updated_at": now,
            }).eq("id", r["id"]).execute()


def list_source_freshness(program_id: UUID) -> List[Dict[str, Any]]:
    """Per-Referenz freshness for the expanded card: status + rolling history + the change
    verdict/summary and (for a changed source) a git-style diff — see src/freshness/diff."""
    from src.freshness.diff import diff_sig, hunk_key, interpret, split_hunks
    from src.freshness.suppress import rule_matches, rule_slice

    sb = _client()
    # select("*") (not an explicit column list) so a not-yet-migrated column — e.g. method /
    # check_mode / sgai_* — can't error the whole query and blank every card's freshness.
    rows = (
        sb.table("program_source_freshness")
        .select("*")
        .eq("program_id", str(program_id))
        .is_("deleted_at", "null")
        .order("url")
        .execute()
        .data
        or []
    )
    out: List[Dict[str, Any]] = []
    for r in rows:
        rules = r.get("ignore_rules") or []
        info = interpret(r.get("source_type") or "html", r.get("anchor_content"), r.get("last_content"), rules)
        # annotate each rule with whether it currently catches anything + the lines it drops
        # now, so the audit view can show the actual suppressed content (not just a gap count)
        last_lines = (r.get("last_content") or "").split("\n")
        rules = [{**rule, "active": rule_matches(last_lines, rule),
                  "suppressed": rule_slice(last_lines, rule)} for rule in rules]
        # Agent per-hunk annotations: one entry per shown diff hunk, matched by hunk content
        # (survives index shifts from other hunks being suppressed). None where the agent said
        # nothing / for rows judged before titles existed.
        keep_notes = r.get("triage_keep_notes") or {}
        keep_titles = r.get("triage_keep_titles") or {}
        shown = split_hunks(info["diff"])
        hunk_notes = [keep_notes.get(hunk_key(h)) for h in shown]
        hunk_titles = [keep_titles.get(hunk_key(h)) for h in shown]
        out.append({
            "url": r["url"],
            "source_type": r.get("source_type"),
            "status": r.get("status"),
            "method": r.get("method"),
            "check_mode": r.get("check_mode"),
            "history": r.get("history") or [],
            "anchor_sig": r.get("anchor_sig"),
            "anchor_at": r.get("anchor_at"),
            "last_success_at": r.get("last_success_at"),
            "unreachable_since": r.get("unreachable_since"),  # „offline seit" (source badge hover)
            "verdict": info["verdict"],
            "summary": info["summary"],
            # a MAJOR change (redesign/hijack — most of the anchor gone) is frozen for human approval,
            # not auto-triaged; the card shows a „Handlungsbedarf" banner + Genehmigen/Verwerfen.
            "major": bool(r.get("major_change_at")),
            "diff": info["diff"],
            "diff_sig": diff_sig(info["diff"]),  # optimistic-concurrency base for a decisions batch
            "hunk_notes": hunk_notes,            # agent note per shown hunk (aligned to diff)
            "hunk_titles": hunk_titles,          # agent title per shown hunk (aligned to diff)
            "ignore_rules": rules,
            "triage_sig": r.get("triage_sig"),   # last diff the change-triage agent judged
            "content_snapshots": r.get("content_snapshots") or [],  # recurrence trail (agent input)
            "adopted_log": r.get("adopted_log") or [],              # „Übernommene Änderungen" (audit)
            "rescrape_log": r.get("rescrape_log") or [],            # „Bearbeitete Änderungen" (rescraper, links revisions)
            # PDF: informational byte marker — set when the file was re-issued with identical text
            # (never flags the source; see docs/freshness-detection.md).
            "pdf_reissued_at": r.get("pdf_reissued_at"),
        })
    return out


def _reanchor_source(sb, row: Dict[str, Any], rules: List[Dict[str, Any]]) -> None:
    """Re-baseline one source after its ignore_rules changed: accept the current content as
    the new (suppressed) anchor, reset history, clear the flag. Keeps the card's diff clean."""
    from src.freshness.worker import _content_sig, _now

    content = row.get("last_content") or row.get("anchor_content")
    now = _now()
    if content is None:  # never fetched yet — just store the rules; the sweep will anchor
        sb.table("program_source_freshness").update({"ignore_rules": rules, "updated_at": now}) \
            .eq("id", row["id"]).execute()
        return
    sig = _content_sig(content, rules)
    sb.table("program_source_freshness").update({
        "ignore_rules": rules,
        "anchor_sig": sig, "anchor_at": now, "anchor_content": content,
        "last_sig": sig, "last_content": content, "last_success_at": now,
        "history": [{"at": now, "sig": sig}], "status": None, "updated_at": now,
    }).eq("id", row["id"]).execute()


def _get_source_row(sb, program_id: UUID, url: str) -> Optional[Dict[str, Any]]:
    rows = (
        sb.table("program_source_freshness").select("*")
        .eq("program_id", str(program_id)).eq("url", url).is_("deleted_at", "null").limit(1).execute().data or []
    )
    return rows[0] if rows else None


def _recompute_source(sb, row: Dict[str, Any], rules: List[Dict[str, Any]]) -> None:
    """Re-evaluate one source against its EXISTING anchor after ``ignore_rules`` changed —
    WITHOUT re-baselining. Keeps ``anchor_content``/``last_content`` and the history;
    recomputes the suppressed sigs, re-greens the latest grid box when it now matches the
    anchor, and sets the status decisively from anchor↔last (a harmless-only change reads
    Aktuell; a real change that remains stays Veraltet). Then re-aggregates the program
    badge. Used by mark-harmless and delete-rule (neither moves the anchor)."""
    from src.freshness.suppress import apply as _suppress
    from src.freshness.worker import _STATUS_COL, _content_sig, _now, recompute_program

    now = _now()
    pid = str(row["program_id"])
    anchor_content = row.get("anchor_content")
    last_content = row.get("last_content")

    # Never fetched yet → just store the rules; the sweep will anchor later.
    if anchor_content is None or last_content is None:
        sb.table("program_source_freshness").update(
            {"ignore_rules": rules, "updated_at": now}
        ).eq("id", row["id"]).execute()
        recompute_program(sb, pid, now)
        return

    old_anchor = row.get("anchor_sig")
    a_sig = _content_sig(anchor_content, rules)
    b_sig = _content_sig(last_content, rules)
    unchanged = _suppress(anchor_content.split("\n"), rules) == _suppress(last_content.split("\n"), rules)
    status = _STATUS_COL["ok"] if unchanged else _STATUS_COL["obsolete"]  # None | 'changed'

    # Keep the grid stable across the rule change. The anchor sig moves to its SUPPRESSED form,
    # so the boxes that matched the OLD anchor (the baseline) would otherwise relabel — re-stamp
    # those to the NEW anchor so the anchor box stays 'A'. Changed boxes keep their sig (a distinct
    # letter, coloured green at display time as „geändert, aber ignoriert"); their raw sigs heal
    # forward as new suppressed checks land. Without this, ABBB would shift to BCCC.
    history = [{**e, "sig": a_sig} if e.get("sig") == old_anchor else e for e in (row.get("history") or [])]

    sb.table("program_source_freshness").update({
        "ignore_rules": rules,
        "anchor_sig": a_sig, "last_sig": b_sig,
        "history": history, "status": status, "updated_at": now,
    }).eq("id", row["id"]).execute()
    recompute_program(sb, pid, now)


def mark_source_harmless(program_id: UUID, url: str, hunk_lines: List[str]) -> Dict[str, Any]:
    """Add a context-anchored ignore rule from a marked diff hunk. Keeps the anchor and
    recomputes (does NOT re-baseline): a harmless-only change clears, a co-occurring real
    change stays flagged. Returns {ok, rule} or raises ValueError if the hunk can't be
    anchored on both sides."""
    from src.freshness.suppress import rule_from_hunk
    from src.freshness.worker import _now

    rule = rule_from_hunk(hunk_lines)
    if rule is None:
        raise ValueError("Diese Änderung kann nicht als harmlos markiert werden (kein stabiler Kontext).")
    sb = _client()
    row = _get_source_row(sb, program_id, url)
    if row is None:
        raise ProgramNotFound(f"source {url}")
    rules = list(row.get("ignore_rules") or [])
    if not any(r.get("id") == rule["id"] for r in rules):  # dedupe by anchored region
        rule.update({"created_at": _now()})
        rules.append(rule)
    _recompute_source(sb, row, rules)
    return {"ok": True, "rule": rule}


def unignore_source(program_id: UUID, url: str, rule_id: str) -> Dict[str, Any]:
    """Remove one ignore rule and recompute (the region diffs again). Keeps the anchor. If the
    removed rule was made by the change-triage agent, remember its id in ``triage_dismissed`` so a
    later agent run cannot re-add the rule the curator just deleted."""
    sb = _client()
    row = _get_source_row(sb, program_id, url)
    if row is None:
        raise ProgramNotFound(f"source {url}")
    all_rules = row.get("ignore_rules") or []
    removed = next((r for r in all_rules if r.get("id") == rule_id), None)
    rules = [r for r in all_rules if r.get("id") != rule_id]
    _recompute_source(sb, row, rules)
    if removed is not None and removed.get("created_by") == "agent":
        dismissed = list(row.get("triage_dismissed") or [])
        if rule_id not in dismissed:
            dismissed.append(rule_id)
            sb.table("program_source_freshness").update(
                {"triage_dismissed": dismissed}
            ).eq("id", row["id"]).execute()
    return {"ok": True}


def resolve_source(program_id: UUID, url: str) -> Dict[str, Any]:
    """Accept the current content as the new baseline (re-anchor), keeping the suppression
    rules. The one curator-driven re-anchor — use after reviewing a real change and updating
    the description. Works for HTML and PDF."""
    from src.freshness.worker import _now, recompute_program

    sb = _client()
    row = _get_source_row(sb, program_id, url)
    if row is None:
        raise ProgramNotFound(f"source {url}")
    _reanchor_source(sb, row, list(row.get("ignore_rules") or []))
    recompute_program(sb, str(program_id), _now())
    return {"ok": True}


def _adopt_log_entry(hunk_body: List[str], by: str, at: str, title: Optional[str] = None,
                     note: Optional[str] = None, category: Optional[str] = None) -> Dict[str, Any]:
    """One „Übernommene Änderung" audit entry from a hunk body — for the card's adopt history.
    Stores the FULL hunk ``body`` (context + „-"/„+" lines) so the UI can render it like a real
    diff hunk (with surrounding context), plus the bare before/after and a region key. Display
    only; does NOT drive recurrence (that's content_snapshots)."""
    from src.freshness.diff import region_key

    return {
        "at": at, "by": by, "region_key": region_key(hunk_body),
        "body": list(hunk_body),
        "before": [ln[1:] for ln in hunk_body if ln[:1] == "-"],
        "after": [ln[1:] for ln in hunk_body if ln[:1] == "+"],
        "title": title, "note": note, "category": category,
    }


def apply_source_decisions(
    program_id: UUID, url: str, base_sig: str, decisions: List[Dict[str, Any]]
) -> Dict[str, Any]:
    """Apply a batch of per-hunk decisions to one source, atomically.

    Each decision = ``{"index": int, "action": "ignore" | "adopt"}`` against the diff the curator
    reviewed (identified by ``base_sig`` from list_source_freshness). Unlisted hunks are LEFT.
      * ``ignore`` → a context-anchored rule (suppresses that recurring change forever), and
      * ``adopt`` → the hunk's current lines are spliced into the anchor (accept this change, no rule).
    The anchor becomes a per-hunk composite; the source clears only if nothing (after rules) still
    differs. Re-baselines + resets the grid in ONE write, then re-aggregates the program.

    Robust by construction: hunks are a disjoint difflib partition, so identity is a position (index),
    never a text match; the adopt ranges are RAW and disjoint. Raises ``SourceDiffConflict`` (→ 409)
    if the reviewed diff has since changed (worker re-fetch / rule edit) — optimistic concurrency."""
    from src.freshness.diff import diff_sig, interpret, structured_hunks
    from src.freshness.suppress import rule_from_hunk
    from src.freshness.worker import _SETTLE_K, _STATUS_COL, _content_sig, _now, classify, recompute_program

    sb = _client()
    row = _get_source_row(sb, program_id, url)
    if row is None:
        raise ProgramNotFound(f"source {url}")
    anchor_content = row.get("anchor_content")
    last_content = row.get("last_content")
    if anchor_content is None or last_content is None:
        raise SourceDiffConflict("Für diese Quelle liegt noch kein Vergleich vor.")
    rules = list(row.get("ignore_rules") or [])

    # Optimistic lock: recompute the SAME diff the curator saw; reject if it drifted.
    info = interpret(row.get("source_type") or "html", anchor_content, last_content, rules)
    if diff_sig(info["diff"]) != base_sig:
        raise SourceDiffConflict("Der Inhalt hat sich seit der Prüfung geändert.")
    hunks = structured_hunks(anchor_content, last_content, rules)
    if not hunks:
        raise SourceDiffConflict("Für diese Quelle gibt es keine Unterschiede mehr.")

    adopt_idx = {int(d["index"]) for d in decisions if d.get("action") == "adopt"}
    ignore_idx = {int(d["index"]) for d in decisions if d.get("action") == "ignore"}
    if not adopt_idx and not ignore_idx:
        return {"ok": True, "adopted": 0, "ignored": 0, "changed": info["verdict"] != "unchanged"}

    now = _now()
    # ignore → context-anchored rule (deduped) that suppresses the FUTURE recurrence.
    seen = {r.get("id") for r in rules}
    ignored = 0
    for i in sorted(ignore_idx):
        if not (0 <= i < len(hunks)):
            continue
        rule = rule_from_hunk(hunks[i]["body"])
        if rule is None or rule["id"] in seen:
            continue
        rule["created_at"] = now
        rules.append(rule)
        seen.add(rule["id"])
        ignored += 1

    # Splice the CURRENT lines into the anchor for every adopted hunk — AND for every ignored hunk,
    # so an ignore ALWAYS clears the hunk now, even when its rule is one-sided / un-anchorable / a
    # no-op (the rule still guards the recurrence going forward). Only true adopts are recorded in
    # adopted_log; ignores surface as rules. Hunks are ordered + disjoint by a-range → splice is
    # position-exact and order-independent.
    splice_idx = adopt_idx | {i for i in ignore_idx if 0 <= i < len(hunks)}
    raw_a = anchor_content.splitlines()
    raw_b = last_content.splitlines()
    out: List[str] = []
    cursor = 0
    adopted = 0
    log_add: List[Dict[str, Any]] = []
    for i, h in enumerate(hunks):
        if i not in splice_idx:
            continue
        a0, a1 = h["a"]
        b0, b1 = h["b"]
        out.extend(raw_a[cursor:a0])
        out.extend(raw_b[b0:b1])
        cursor = a1
        if i in adopt_idx:
            adopted += 1
            log_add.append(_adopt_log_entry(h["body"], "user", now))
    out.extend(raw_a[cursor:])
    new_anchor = "\n".join(out)
    adopted_log = list(row.get("adopted_log") or []) + log_add
    a_sig = _content_sig(new_anchor, rules)
    b_sig = _content_sig(last_content, rules)
    changed = a_sig != b_sig  # something (a left hunk) still differs after rules
    # Reset the grid to the new baseline. When a change remains, seed it as ALREADY-SETTLED — anchor
    # + K copies of the current sig (grid „ABBB") — so that once the (now re-checked) obsolete
    # program is swept again, classify keeps it „geändert" instead of flickering through the settle
    # window. Status is derived from that seeded history, so it agrees with the worker.
    history = [{"at": now, "sig": a_sig}]
    if changed:
        history += [{"at": now, "sig": b_sig} for _ in range(_SETTLE_K)]
    sb.table("program_source_freshness").update({
        "ignore_rules": rules,
        "anchor_sig": a_sig, "anchor_at": now, "anchor_content": new_anchor,
        "last_sig": b_sig,
        "history": history,
        "status": _STATUS_COL[classify(a_sig, history)],
        "adopted_log": adopted_log,
        "updated_at": now,
    }).eq("id", row["id"]).execute()
    recompute_program(sb, str(program_id), now)
    return {"ok": True, "adopted": adopted, "ignored": ignored, "changed": changed}


def _dataset_program_ids(sb, dataset: str) -> List[str]:
    out: List[str] = []
    start, page = 0, 1000
    while True:
        rows = (
            sb.table("funding_programs").select("id").eq("dataset", dataset)
            .range(start, start + page - 1).execute().data or []
        )
        out += [r["id"] for r in rows]
        if len(rows) < page:
            break
        start += page
    return out


def clear_suppression_rules(
    dataset: str, dry_run: bool = False, clear_revisions: bool = False,
) -> Dict[str, int]:
    """DEV/eval: delete ALL suppression rules (agent + curator) AND the agents' state/audit trails
    for a dataset, resurfacing every suppressed diff so the change-triage AND rescraper agents can be
    re-evaluated from scratch. Per source, clears ``ignore_rules``, the triage state
    (``triage_dismissed`` / ``triage_sig`` / ``triage_keep_notes`` / ``triage_keep_titles`` /
    ``adopted_log``) and the rescraper's ``rescrape_log`` („Bearbeitete Änderungen"); per program,
    deletes the ``funding_program_revisions`` (the „Änderungsverlauf"). Keeps
    ``anchor_content``/``last_content`` (diffs recompute — nothing is lost) and ``content_snapshots``
    (the recurrence trail). Does NOT undo already-applied edits — adopts are baked into the anchor,
    and the rescraper's description/reference changes stay applied (like adopts).

    ``clear_revisions`` (default **False**) additionally wipes the „Änderungsverlauf". That history
    is an AUDIT trail, not agent state, so it survives an ordinary re-evaluation; opt in only when
    you want the timeline itself reset. When it IS wiped, every program is immediately re-based on
    its CURRENT description — a history without a baseline renders the next change as plain text
    (no green/red diff) and unrevertible.

    ``dry_run`` counts without writing. Returns ``{programs, sources, rules, revisions, baselines}``.
    """
    sb = _client()
    pids = _dataset_program_ids(sb, dataset)
    programs: set = set()
    sources = 0
    rules = 0
    revisions = 0
    baselines = 0
    for i in range(0, len(pids), 100):
        chunk = pids[i:i + 100]
        rows = (
            sb.table("program_source_freshness").select("*")
            .in_("program_id", chunk).execute().data or []
        )
        for row in rows:
            n = len(row.get("ignore_rules") or [])
            has_state = (n or (row.get("triage_dismissed") or []) or row.get("triage_sig")
                         or (row.get("triage_keep_notes") or {}) or (row.get("triage_keep_titles") or {})
                         or (row.get("adopted_log") or []) or (row.get("rescrape_log") or []))
            if not has_state:
                continue
            rules += n
            sources += 1
            programs.add(row["program_id"])
            if dry_run:
                continue
            _recompute_source(sb, row, [])  # drop rules → resurface diff, recompute status/history/aggregate
            sb.table("program_source_freshness").update({
                "triage_dismissed": [], "triage_sig": None, "triage_keep_notes": {},
                "triage_keep_titles": {}, "adopted_log": [], "rescrape_log": [],
            }).eq("id", row["id"]).execute()
        # The „Änderungsverlauf" is an audit trail, not agent state — keep it unless asked.
        if not clear_revisions:
            continue
        rev_ids = (
            sb.table("funding_program_revisions").select("id").in_("program_id", chunk).execute().data or []
        )
        revisions += len(rev_ids)
        if dry_run:
            continue
        if rev_ids:
            sb.table("funding_program_revisions").delete().in_("program_id", chunk).execute()
        # Re-lay the floor straight away: after a wipe the CURRENT description is the new
        # ground version, and without it the next change shows no diff and can't be reverted.
        for p in (
            sb.table("funding_programs").select("id,description,source_meta")
            .in_("id", chunk).execute().data or []
        ):
            if p.get("description") is None:
                continue
            _record_revision(
                p["id"], p["description"], _BASELINE_ORIGIN, None,
                "Ausgangsversion — Verlauf zurückgesetzt (Agenten-Neubewertung).", None,
                "system", sources_snapshot=_sources_from_meta(p.get("source_meta")),
            )
            baselines += 1
    return {"programs": len(programs), "sources": sources, "rules": rules,
            "revisions": revisions, "baselines": baselines}


def list_triage_candidates(limit: int = 100, dataset: Optional[str] = None) -> List[Dict[str, Any]]:
    """Obsolete (Veraltet) programs for the change-triage agent — id/name/organization/description,
    least-recently-checked first. These are exactly the programs the freshness sweep skips (it
    only re-checks non-obsolete ones), so the agent needs its own selection pass."""
    sb = _client()
    q = (
        sb.table("funding_programs")
        .select("id,name,organization,description")
        .eq("is_obsolete", True)
    )
    if dataset:
        q = q.eq("dataset", dataset)
    return q.order("source_checked_at", desc=False).limit(limit).execute().data or []


def apply_triage(
    program_id: UUID,
    url: str,
    ignores: List[Dict[str, Any]],
    adopts: List[Dict[str, Any]],
    keep_notes: Dict[str, str],
    keep_titles: Dict[str, str],
    triage_sig: str,
) -> Dict[str, Any]:
    """Apply the change-triage agent's three-way decisions for ONE source (see
    docs/change-triage-agent.md). Every ``ignore`` and ``adopt`` actually CLEARS its hunk.

    ``ignores`` = harmless **recurring** hunks, each ``{hunk, title, category, note}``. For each we
    add a durable context-anchored rule (``rule_from_hunk``, carrying title/category/note +
    ``created_by='agent'``, deduped, never a curator-dismissed one) to suppress the FUTURE
    recurrence, AND splice the hunk's current lines into the anchor so it clears now even when the
    rule is one-sided / un-anchorable / a no-op. Ignores are audited as rules (not in adopted_log).

    ``adopts`` = harmless **one-time** hunks, each ``{hunk, title, category, note}`` — spliced into
    the anchor and recorded in ``adopted_log`` (``by:'agent'``) for the „Übernommene Änderungen" audit.

    ``keep_notes`` / ``keep_titles`` = ``{hunk_content_key: …}`` for every verdict (shown on the
    matching diff hunk). Stored wholesale. ``triage_sig`` is stamped regardless.
    Returns ``{added, adopted}``."""
    from src.freshness.diff import hunk_key, structured_hunks
    from src.freshness.suppress import rule_from_hunk
    from src.freshness.worker import _SETTLE_K, _STATUS_COL, _content_sig, _now, classify, recompute_program

    sb = _client()
    row = _get_source_row(sb, program_id, url)
    if row is None:
        raise ProgramNotFound(f"source {url}")
    anchor_content = row.get("anchor_content")
    last_content = row.get("last_content")
    existing_rules = list(row.get("ignore_rules") or [])  # the rules the agent's diff was judged with
    rules = list(existing_rules)
    dismissed = set(row.get("triage_dismissed") or [])
    seen = {r.get("id") for r in rules}
    now = _now()

    # ignore → rule (future recurrence) + splice (clear now). adopt → splice + adopted_log entry.
    added = 0
    splice_keys: set = set()
    adopt_meta: Dict[str, Dict[str, Any]] = {}  # hunk_key → item, for the ones that go to adopted_log
    for item in ignores:
        hunk = item.get("hunk") or []
        rule = rule_from_hunk(hunk)
        if rule is not None and rule["id"] in dismissed:
            continue  # curator removed this agent rule → respect it (no rule, no splice)
        k = hunk_key(hunk)
        splice_keys.add(k)  # clear now regardless — the rule may be one-sided/None
        if rule is None:
            # un-anchorable → no rule can audit it; record as an agent adopt so it isn't silent.
            adopt_meta.setdefault(k, item)
            continue
        if rule["id"] not in seen:
            rule.update({
                "created_at": now, "created_by": "agent",
                "title": item.get("title"), "category": item.get("category"), "note": item.get("note"),
            })
            rules.append(rule)
            seen.add(rule["id"])
            added += 1
    for item in adopts:
        hunk = item.get("hunk") or []
        k = hunk_key(hunk)
        splice_keys.add(k)
        adopt_meta[k] = item

    # Splice each cleared hunk's current lines into the anchor, matched by content (hunk_key) against
    # the JUDGE-TIME diff (existing rules only — the same hunks the agent saw). Only true adopts go
    # to adopted_log; ignore-splices are covered by their rule.
    new_anchor = anchor_content
    adopted = 0
    log_add: List[Dict[str, Any]] = []
    if splice_keys and anchor_content is not None and last_content is not None:
        raw_a = anchor_content.splitlines()
        raw_b = last_content.splitlines()
        out: List[str] = []
        cursor = 0
        for sh in structured_hunks(anchor_content, last_content, existing_rules):
            k = hunk_key(sh["body"])
            if k not in splice_keys:
                continue
            a0, a1 = sh["a"]
            b0, b1 = sh["b"]
            out.extend(raw_a[cursor:a0])
            out.extend(raw_b[b0:b1])
            cursor = a1
            if k in adopt_meta:
                adopted += 1
                m = adopt_meta[k]
                log_add.append(_adopt_log_entry(sh["body"], "agent", now, title=m.get("title"),
                                                note=m.get("note"), category=m.get("category")))
        out.extend(raw_a[cursor:])
        new_anchor = "\n".join(out)

    spliced = new_anchor != anchor_content
    adopted_log = list(row.get("adopted_log") or []) + log_add
    triage_fields = {"triage_sig": triage_sig, "triage_keep_notes": keep_notes or {},
                     "triage_keep_titles": keep_titles or {},
                     "adopted_log": adopted_log, "updated_at": now}
    if spliced and anchor_content is not None and last_content is not None:
        # anchor moved → re-baseline with a seeded-settled grid (like apply_source_decisions)
        a_sig = _content_sig(new_anchor, rules)
        b_sig = _content_sig(last_content, rules)
        changed = a_sig != b_sig
        history = [{"at": now, "sig": a_sig}]
        if changed:
            history += [{"at": now, "sig": b_sig} for _ in range(_SETTLE_K)]
        sb.table("program_source_freshness").update({
            "ignore_rules": rules,
            "anchor_sig": a_sig, "anchor_at": now, "anchor_content": new_anchor,
            "last_sig": b_sig, "history": history,
            "status": _STATUS_COL[classify(a_sig, history)],
            **triage_fields,
        }).eq("id", row["id"]).execute()
        recompute_program(sb, str(program_id), now)
    elif added:
        _recompute_source(sb, row, rules)  # rules only → anchor kept
        sb.table("program_source_freshness").update(triage_fields).eq("id", row["id"]).execute()
    else:
        sb.table("program_source_freshness").update(triage_fields).eq("id", row["id"]).execute()
    return {"added": added, "adopted": adopted}


class RescrapeConflict(IngestError):
    """The program's changed sources moved since the rescraper judged them (optimistic-concurrency
    guard) — the worker should retry so the agent re-judges the fresh diff."""


def enqueue_rescrape(program_id: UUID) -> None:
    """Enqueue a rescrape event for a program (no-op if one is already pending). Called by the
    change-triage runner when it keeps a hunk as meaningful."""
    _client().rpc("enqueue_program_rescrape", {"p_program_id": str(program_id)}).execute()


def _rescrape_base_sig(sources: List[Dict[str, Any]]) -> str:
    """Stable signature over the changed sources' diffs — the base for the concurrency check."""
    import hashlib

    key = "\n".join(sorted(f"{s['url']}:{s.get('diff_sig')}" for s in sources))
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]


def gather_rescrape_context(program_id: UUID) -> Dict[str, Any]:
    """Everything the rescraper agent needs for one program: the program row + its CHANGED sources
    (diff in visible text, triage keep-notes/titles aligned per shown hunk, the new source text,
    and the current anchor snapshot for a later revert), plus a base signature over the changed
    diffs for optimistic concurrency. Only sources whose verdict is ``changed`` are included."""
    from src.freshness.diff import diff_sig, hunk_key, interpret, split_hunks

    prog = get_program(program_id)
    if prog is None:
        raise ProgramNotFound(str(program_id))
    sb = _client()
    rows = (
        sb.table("program_source_freshness").select("*")
        .eq("program_id", str(program_id)).is_("deleted_at", "null").order("url").execute().data or []
    )
    sources: List[Dict[str, Any]] = []       # sources with a content change (drive re-anchor + log)
    all_sources: List[Dict[str, Any]] = []    # every active source + reachability (agent + floor/threshold)
    for r in rows:
        status = r.get("status")
        all_sources.append({
            "url": r["url"],
            "source_type": r.get("source_type") or "html",
            "status": status,
            "reachable": status != "unreachable",
            "unreachable_since": r.get("unreachable_since"),
        })
        rules = r.get("ignore_rules") or []
        info = interpret(r.get("source_type") or "html", r.get("anchor_content"), r.get("last_content"), rules)
        if info["verdict"] != "changed":
            continue
        shown = split_hunks(info["diff"])
        keep_notes = r.get("triage_keep_notes") or {}
        keep_titles = r.get("triage_keep_titles") or {}
        sources.append({
            "url": r["url"],
            "source_type": r.get("source_type") or "html",
            "diff": info["diff"],
            "diff_sig": diff_sig(info["diff"]),
            "keep_titles": [keep_titles.get(hunk_key(h)) for h in shown],
            "keep_notes": [keep_notes.get(hunk_key(h)) for h in shown],
            "last_content": r.get("last_content"),
            # captured pre-re-anchor so a revert can restore the change for a human
            "prev_anchor_sig": r.get("anchor_sig"),
            "prev_anchor_content": r.get("anchor_content"),
        })
    return {
        "program": {
            "id": str(program_id), "name": prog.get("name"),
            "organization": prog.get("organization"), "description": prog.get("description"),
            "dataset": prog.get("dataset"), "source_meta": prog.get("source_meta"),
        },
        "sources": sources,
        "all_sources": all_sources,
        "base_sig": _rescrape_base_sig(sources),
    }


def _record_revision(
    program_id: Union[UUID, str], description: Optional[str], origin: str, outcome: Optional[str],
    notes: Optional[str], triage_refs: Optional[Dict[str, Any]], created_by: str,
    reverts_revision_id: Optional[str] = None, title: Optional[str] = None,
    sources_snapshot: Optional[List[Dict[str, Any]]] = None,
    source_changes: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Append one row to funding_program_revisions. ``description`` is NULL for a reference-only or
    no-op audit row; ``sources_snapshot`` is the full reference list AFTER this revision (so a revert
    restores it wholesale); ``source_changes`` summarises added/removed/replaced refs for the
    „Änderungsverlauf". An agent revision starts unreviewed (``reviewed_at`` NULL → « Bestätigen »)."""
    sb = _client()
    resp = sb.table("funding_program_revisions").insert({
        "program_id": str(program_id), "description": description, "origin": origin,
        "outcome": outcome, "title": title, "notes": notes, "triage_refs": triage_refs,
        "reverts_revision_id": str(reverts_revision_id) if reverts_revision_id else None,
        "created_by": created_by, "sources_snapshot": sources_snapshot, "source_changes": source_changes,
    }).execute()
    return (resp.data or [{}])[0]


# The floor of a program's „Änderungsverlauf" — its text as first stored. `list_revisions`
# diffs each revision against the PREVIOUS stored one, so a program with an empty history
# renders its first change as plain text (no green/red) and offers no „zurücksetzen".
# EVERY path that creates a program — or empties its history — must leave this row behind.
_BASELINE_ORIGIN = "baseline"


def _has_revisions(program_id: Union[UUID, str]) -> bool:
    """True if this program already has at least one revision row."""
    rows = (
        _client().table("funding_program_revisions").select("id")
        .eq("program_id", str(program_id)).limit(1).execute().data or []
    )
    return bool(rows)


def _ensure_program_baseline(
    program_id, description: Optional[str], sources_snapshot: Optional[List[Dict[str, Any]]] = None,
    created_by: str = "system", note: str = "Ausgangsversion.",
) -> bool:
    """Write the baseline revision for ONE program if its history is empty. Idempotent.

    Returns True if a row was written. A program without a description has no floor to
    record (nothing to diff against later), so it is skipped.
    """
    if description is None or _has_revisions(program_id):
        return False
    _record_revision(program_id, description, _BASELINE_ORIGIN, None, note, None, created_by,
                     sources_snapshot=sources_snapshot)
    return True


def ensure_baseline_revisions(dataset: str, dry_run: bool = False) -> Dict[str, int]:
    """Give every program in ``dataset`` a baseline revision if its history is empty.

    Idempotent backstop for the destructive dev jobs (reseed / full-reset / clear-rules):
    run it last and the „Änderungsverlauf" can never be left without a floor, whatever the
    job did. Returns ``{programs, written}``.
    """
    sb = _client()
    pids = _dataset_program_ids(sb, dataset)
    written = 0
    for i in range(0, len(pids), 100):
        chunk = pids[i:i + 100]
        rows = (
            sb.table("funding_programs").select("id,description,source_meta")
            .in_("id", chunk).execute().data or []
        )
        have = {
            r.get("program_id") for r in (
                sb.table("funding_program_revisions").select("program_id")
                .in_("program_id", chunk).execute().data or []
            )
        }
        for r in rows:
            if r.get("id") in have or r.get("description") is None:
                continue
            written += 1
            if dry_run:
                continue
            _record_revision(
                r["id"], r["description"], _BASELINE_ORIGIN, None,
                "Ausgangsversion — automatisch ergänzt (fehlende Verlaufs-Basis).", None,
                "system", sources_snapshot=_sources_from_meta(r.get("source_meta")),
            )
    logger.info("ensure_baseline_revisions dataset=%s programs=%d written=%d%s",
                dataset, len(pids), written, " (dry-run)" if dry_run else "")
    return {"programs": len(pids), "written": written}


def _description_diff_segments(old: Optional[str], new: str) -> List[Dict[str, Any]]:
    """Line-level diff between two descriptions → segments ``[{op: equal|insert|delete, text}]`` for
    the „Beschreibungs-Verlauf" (the UI renders each segment as Markdown in a green/red container).
    Line granularity keeps every segment valid Markdown; a changed value shows as its old line
    (deleted) then its new line (inserted)."""
    import difflib

    a = (old or "").splitlines()
    b = (new or "").splitlines()
    segs: List[Dict[str, Any]] = []
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if tag in ("equal", "insert"):
            segs.append({"op": "insert" if tag == "insert" else "equal", "text": "\n".join(b[j1:j2])})
        elif tag == "delete":
            segs.append({"op": "delete", "text": "\n".join(a[i1:i2])})
        else:  # replace → show the old lines removed, then the new lines added
            segs.append({"op": "delete", "text": "\n".join(a[i1:i2])})
            segs.append({"op": "insert", "text": "\n".join(b[j1:j2])})
    return segs


def _append_rescrape_log(
    program_id: UUID, sources: List[Dict[str, Any]], outcome: str, title: Optional[str],
    note: Optional[str], revision_id: Optional[str], at: str,
) -> None:
    """Append per-source „keep"/rescrape entries — symmetric to ``adopted_log`` — recording the hunks
    this rescrape consumed + how it resolved them + a link to the description revision. Only
    ``updated``/``no_change_needed`` are logged (they re-anchor and hide the source diff); a
    ``needs_human`` leaves the diff visible, so it needs no entry."""
    from src.freshness.diff import split_hunks

    sb = _client()
    for s in sources:
        row = _get_source_row(sb, program_id, s["url"])
        if row is None:
            continue
        entries = []
        for hunk in split_hunks(s.get("diff") or []):
            entry = _adopt_log_entry(hunk, "rescraper", at, title=title, note=note)
            entry["outcome"] = outcome
            entry["revision_id"] = str(revision_id) if revision_id else None
            entries.append(entry)
        if entries:
            log = list(row.get("rescrape_log") or []) + entries
            sb.table("program_source_freshness").update({"rescrape_log": log}).eq("id", row["id"]).execute()


def _triage_refs_from_sources(sources: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Per-source refs stored on an updated/no_change revision — carries the pre-update anchor so a
    revert can re-flag exactly the sources this update consumed."""
    return {"sources": [
        {"url": s["url"], "diff_sig": s.get("diff_sig"),
         "prev_anchor_sig": s.get("prev_anchor_sig"), "prev_anchor_content": s.get("prev_anchor_content")}
        for s in sources
    ]}


def _sources_from_meta(source_meta: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return list((source_meta or {}).get("sources") or [])


def _source_changes_diff(old: List[Dict[str, Any]], new: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """{added, removed, refs} between two reference lists (for the „Änderungsverlauf" of a manual
    reference edit). ``refs`` maps every touched URL → {title, type} so the UI can name it and a
    per-item revert can reconstruct a removed ref. None when the reference list is unchanged."""
    from src.assistants.scraper.url_validation import _norm_url

    old_norm = {_norm_url(s.get("url", "")) for s in old}
    new_norm = {_norm_url(s.get("url", "")) for s in new}
    added = [s.get("url") for s in new if _norm_url(s.get("url", "")) not in old_norm]
    removed = [s.get("url") for s in old if _norm_url(s.get("url", "")) not in new_norm]
    if not (added or removed):
        return None
    touched = set(added) | set(removed)
    refs = {s.get("url"): {"title": s.get("title"), "type": s.get("type")}
            for s in [*old, *new] if s.get("url") in touched}
    return {"added": added, "removed": removed, "replaced": [], "refs": refs}


def _restore_sources_snapshot(program_id: UUID, snap: List[Dict[str, Any]], now: str) -> None:
    """Restore ``source_meta.sources`` to a revision's snapshot and reconcile the freshness rows:
    reactivate any soft-deleted source that's back in the snapshot (with its history), soft-delete
    any that isn't. Used by a revert to bring reference changes back."""
    from src.assistants.scraper.url_validation import _norm_url
    from src.freshness.worker import recompute_program

    sb = _client()
    prog = get_program(program_id) or {}
    sm = dict(prog.get("source_meta") or {})
    sm["sources"] = snap
    sb.table("funding_programs").update({
        "source_meta": sm, "url": (snap[0].get("url") if snap else None), "updated_at": now,
    }).eq("id", str(program_id)).execute()
    snap_norm = {_norm_url(s.get("url", "")) for s in snap}
    rows = (
        sb.table("program_source_freshness").select("id,url,deleted_at")
        .eq("program_id", str(program_id)).execute().data or []
    )
    for r in rows:
        n = _norm_url(r.get("url", ""))
        if n in snap_norm and r.get("deleted_at"):
            sb.table("program_source_freshness").update({"deleted_at": None, "updated_at": now}).eq("id", r["id"]).execute()
        elif n not in snap_norm and not r.get("deleted_at"):
            sb.table("program_source_freshness").update({"deleted_at": now, "updated_at": now}).eq("id", r["id"]).execute()
    recompute_program(sb, str(program_id), now)


def _stamp_rescrape_checked(program_id: UUID, now: str) -> None:
    """Offline-repair cooldown marker — the trigger won't re-enqueue this program until it expires."""
    _client().table("funding_programs").update({"rescrape_checked_at": now}).eq("id", str(program_id)).execute()


def _apply_source_deltas(
    program_id: UUID, prog: Dict[str, Any], all_sources: List[Dict[str, Any]],
    add: Optional[List[Dict[str, Any]]], replace: Optional[List[Dict[str, Any]]],
    remove: Optional[List[str]], now: str,
) -> "tuple[Optional[Dict[str, Any]], List[Dict[str, Any]]]":
    """Apply the rescraper's reference deltas to ``source_meta.sources`` with the one hard invariant a
    mis-judgment can't violate: at least ONE reachable source must remain (the floor — never orphan a
    program). The unreachable-age gate lives upstream now — the rescraper only ever runs against
    sources already ``offline`` (unreachable ≥ ``OFFLINE_THRESHOLD_DAYS``), so a remove here is
    eligible by construction. A removed/replaced source is **soft-deleted** (kept, so a revert can
    reactivate it). Returns ``(applied_or_None, rejected)`` — ``applied`` is the
    ``{added, removed, replaced}`` summary (None if nothing changed), ``rejected`` lists the
    ``{url, reason}`` deltas the floor blocked (so the caller can explain them to the curator instead
    of silently doing nothing)."""
    from src.assistants.scraper.url_validation import _norm_url

    sb = _client()
    reach = {_norm_url(s["url"]): s for s in all_sources}

    def _has_reachable(lst: List[Dict[str, Any]]) -> bool:
        for s in lst:
            st = reach.get(_norm_url(s.get("url", "")))
            if st is None or st.get("reachable"):  # a fresh add (not in reach) is validated-reachable
                return True
        return False

    def _soft_delete(url: str) -> None:
        row = _get_source_row(sb, program_id, url)
        if row is not None:
            sb.table("program_source_freshness").update({"deleted_at": now, "updated_at": now}) \
                .eq("id", row["id"]).execute()

    sources = _sources_from_meta(prog.get("source_meta"))
    by_norm = {_norm_url(s.get("url", "")): s for s in sources}
    added, removed, replaced, rejected = [], [], [], []
    # {url: {title, type}} for every ref this delta touches — so the „Änderungsverlauf" can show a
    # name for each URL (even a removed one) and a per-item revert can reconstruct it.
    refs: Dict[str, Dict[str, Any]] = {}

    def _remember(u: Optional[str], entry: Dict[str, Any]) -> None:
        if u:
            refs[u] = {"title": entry.get("title"), "type": entry.get("type")}

    for rep in (replace or []):
        old = (rep.get("old_url") if isinstance(rep, dict) else None) or ""
        new = (rep.get("new") if isinstance(rep, dict) else None) or {}
        n = _norm_url(old)
        if n not in by_norm or not new.get("url"):
            continue
        entry = by_norm[n]
        old_url = entry.get("url")
        _remember(old_url, entry)
        _soft_delete(old_url)
        entry.update({"url": new["url"], "title": new.get("title") or entry.get("title"),
                      "type": new.get("type") or entry.get("type") or "html"})
        by_norm.pop(n, None)
        by_norm[_norm_url(new["url"])] = entry
        _remember(new["url"], entry)
        replaced.append({"old_url": old_url, "new_url": new["url"]})

    for url in (remove or []):
        n = _norm_url(url)
        entry = by_norm.get(n)
        if entry is None:
            continue
        remaining = [s for s in sources if s is not entry]
        if not _has_reachable(remaining):
            rejected.append({"url": entry.get("url"),
                             "reason": "letzte erreichbare Quelle — kann nicht entfernt werden"})
            continue  # floor: never leave the program without a reachable source
        sources = remaining
        by_norm.pop(n, None)
        _remember(entry.get("url"), entry)
        _soft_delete(entry.get("url"))
        removed.append(entry.get("url"))

    for s in (add or []):
        u = s.get("url") if isinstance(s, dict) else None
        if not u or _norm_url(u) in by_norm:
            continue
        entry = {"title": s.get("title") or "Referenz", "url": u, "type": s.get("type") or "html"}
        sources.append(entry)
        by_norm[_norm_url(u)] = entry
        _remember(u, entry)
        added.append(u)

    if not (added or removed or replaced):
        return None, rejected  # nothing applied (e.g. all removals blocked by floor/threshold)
    sm = dict(prog.get("source_meta") or {})
    sm["sources"] = sources
    sb.table("funding_programs").update({
        "source_meta": sm, "url": (sources[0].get("url") if sources else None), "updated_at": now,
    }).eq("id", str(program_id)).execute()
    from src.freshness.worker import recompute_program

    recompute_program(sb, str(program_id), now)
    return {"added": added, "removed": removed, "replaced": replaced, "refs": refs}, rejected


def apply_rescrape(
    program_id: UUID, outcome: str, description: Optional[str], notes: str,
    title: Optional[str] = None, add_sources: Optional[List[Dict[str, Any]]] = None,
    replace_sources: Optional[List[Dict[str, Any]]] = None, remove_sources: Optional[List[str]] = None,
    base_sig: Optional[str] = None,
) -> Dict[str, Any]:
    """Apply the rescraper agent's program-level decision (see docs/rescraper.md).

    * ``updated`` — apply the reference deltas (add/replace/remove, floor + threshold enforced) and,
      if given, write the new description via ``update_program`` (re-fires codegen/tag/embed +
      re-anchors changed sources + clears Veraltet). Snapshots a revision with the new description
      and/or ``source_changes`` + the full ``sources_snapshot`` (for revert).
    * ``no_change_needed`` — accept the changed sources' new state; snapshot a null-description
      audit revision.
    * ``needs_human`` — leave the program flagged; snapshot a null-description audit revision.

    Optimistic concurrency: if the changed sources moved since ``base_sig`` was taken, raise
    ``RescrapeConflict`` (the worker retries so the agent re-judges the fresh diff)."""
    from src.freshness.worker import _now

    ctx = gather_rescrape_context(program_id)
    if base_sig is not None and ctx["base_sig"] != base_sig:
        raise RescrapeConflict(f"sources for {program_id} changed since judged")
    changed = ctx["sources"]
    triage_refs = _triage_refs_from_sources(changed)
    now = _now()

    if outcome == "needs_human":
        _record_revision(program_id, None, "rescraper", "needs_human", notes, None, "rescraper", title=title)
        _stamp_rescrape_checked(program_id, now)
        return {"outcome": outcome}
    if outcome not in ("updated", "no_change_needed"):
        raise IngestError(f"apply_rescrape: unknown outcome {outcome!r}")

    # reference deltas first (floor + threshold + soft-delete enforced inside)
    source_changes, rejected = _apply_source_deltas(
        program_id, ctx["program"], ctx["all_sources"], add_sources, replace_sources, remove_sources, now
    ) if (add_sources or replace_sources or remove_sources) else (None, [])
    reject_note = (
        " Vom System nicht angewendet: " + "; ".join(f"„{r['url']}“ ({r['reason']})" for r in rejected) + "."
        if rejected else ""
    )

    # an „updated" that applied nothing (its deltas were all blocked + no text) is really a defer —
    # record it as an explicit „needs_human" flagged for review, NOT a misleading „…entfernt" title.
    if outcome == "updated" and not description and not source_changes:
        _record_revision(program_id, None, "rescraper", "needs_human",
                         f"{notes}{reject_note}".strip(), None, "rescraper",
                         title="Referenz-Vorschlag — Prüfung nötig")
        _stamp_rescrape_checked(program_id, now)
        return {"outcome": "needs_human", "source_changes": None, "rejected": rejected}

    if outcome == "updated" and description:
        update_program(program_id, {"description": description}, _record_revision_origin=None)
    else:
        for s in changed:  # no text change → accept the changed sources' new baseline
            resolve_source(program_id, s["url"])

    snapshot = _sources_from_meta((get_program(program_id) or {}).get("source_meta"))
    rev = _record_revision(program_id, description if outcome == "updated" else None, "rescraper",
                           outcome, f"{notes}{reject_note}".strip(), triage_refs, "rescraper", title=title,
                           sources_snapshot=snapshot, source_changes=source_changes)
    _append_rescrape_log(program_id, changed, outcome, title, notes, rev.get("id"), now)
    _stamp_rescrape_checked(program_id, now)
    logger.info("rescrape applied program=%s outcome=%s source_changes=%s", program_id, outcome, source_changes)
    return {"outcome": outcome, "source_changes": source_changes}


def list_revisions(program_id: UUID) -> List[Dict[str, Any]]:
    """Description revision history (newest first) for the „Beschreibungs-Verlauf" / revert UI. Each
    description-bearing row is annotated with ``description_diff`` — the line-level diff vs the
    PREVIOUS stored description (None for the first / for null-description audit rows)."""
    sb = _client()
    rows = (
        sb.table("funding_program_revisions").select("*")
        .eq("program_id", str(program_id)).order("created_at", desc=True).execute().data or []
    )
    prev: Optional[str] = None
    for r in reversed(rows):  # oldest → newest, so each diff is against the prior description
        if r.get("description") is not None:
            r["description_diff"] = _description_diff_segments(prev, r["description"]) if prev is not None else None
            prev = r["description"]
        else:
            r["description_diff"] = None
    return rows


def confirm_revision(program_id: UUID, revision_id: str) -> Dict[str, Any]:
    """Mark one agent revision reviewed (the curator's „Bestätigen"). Clears it from the
    „ungeprüfte Agenten-Änderungen" queue."""
    from src.freshness.worker import _now

    sb = _client()
    resp = (
        sb.table("funding_program_revisions").update({"reviewed_at": _now()})
        .eq("id", str(revision_id)).eq("program_id", str(program_id)).execute()
    )
    return {"ok": bool(resp.data)}


def _program_ids_needing_review() -> List[str]:
    """Program ids in the ACKNOWLEDGE queue („Ungeprüft"): an unconfirmed agent revision that
    APPLIED a change (updated / no_change_needed). Deferrals (needs_human) belong to the ACTION
    queue instead — see ``_program_ids_needing_approval`` — so they don't clutter the light review."""
    sb = _client()
    rows = (
        sb.table("funding_program_revisions").select("program_id")
        .eq("origin", "rescraper").is_("reviewed_at", "null")
        .in_("outcome", ["updated", "no_change_needed"]).execute().data or []
    )
    return list({r["program_id"] for r in rows})


def _program_ids_needing_approval() -> List[str]:
    """Program ids in the ACTION-REQUIRED queue („Handlungsbedarf" — the human gate): the system did
    NOT apply the change and needs an explicit decision. Two sources: (a) a source frozen on a MAJOR
    change (redesign/hijack), and (b) an unconfirmed agent DEFERRAL (outcome=needs_human — undiscover-
    able repair, all-sources-dead, ambiguous/off-topic content)."""
    sb = _client()
    ids = set()
    major = (
        sb.table("program_source_freshness").select("program_id")
        .is_("deleted_at", "null").not_.is_("major_change_at", "null").execute().data or []
    )
    ids.update(r["program_id"] for r in major)
    deferred = (
        sb.table("funding_program_revisions").select("program_id")
        .eq("origin", "rescraper").eq("outcome", "needs_human").is_("reviewed_at", "null").execute().data or []
    )
    ids.update(r["program_id"] for r in deferred)
    return list(ids)


def approve_major_change(program_id: UUID) -> Dict[str, Any]:
    """Human „Genehmigen" of a frozen major change: clear the gate on every affected source and
    enqueue a rescrape so the agent updates the description from the (now-approved) current content.
    The sources stay obsolete until the rescrape applies + re-anchors them."""
    from src.freshness.worker import _now

    sb = _client()
    sb.table("program_source_freshness").update({"major_change_at": None, "updated_at": _now()}) \
        .eq("program_id", str(program_id)).is_("deleted_at", "null") \
        .not_.is_("major_change_at", "null").execute()
    enqueue_rescrape(program_id)
    return {"ok": True}


def dismiss_major_change(program_id: UUID) -> Dict[str, Any]:
    """Human „Verwerfen" of a frozen major change: accept the new content as the baseline (re-anchor
    each affected source) WITHOUT rewriting the description, and clear the gate. (For a genuine
    hijack the curator instead removes/replaces the reference, which also clears the gate.)"""
    from src.freshness.worker import _now

    sb = _client()
    urls = [r["url"] for r in (
        sb.table("program_source_freshness").select("url")
        .eq("program_id", str(program_id)).is_("deleted_at", "null")
        .not_.is_("major_change_at", "null").execute().data or []
    )]
    for u in urls:
        resolve_source(program_id, u)  # re-anchor to current content
    sb.table("program_source_freshness").update({"major_change_at": None, "updated_at": _now()}) \
        .eq("program_id", str(program_id)).not_.is_("major_change_at", "null").execute()
    return {"ok": True, "dismissed": urls}


def _restore_source_anchor(sb, program_id: UUID, url: str, prev_anchor_sig, prev_anchor_content) -> None:
    """Put a source's anchor back to its pre-update value so the change resurfaces (status=changed)."""
    from src.freshness.worker import _now

    row = _get_source_row(sb, program_id, url)
    if row is None or prev_anchor_content is None:
        return
    now = _now()
    sb.table("program_source_freshness").update({
        "anchor_sig": prev_anchor_sig, "anchor_content": prev_anchor_content,
        "anchor_at": now, "status": "changed", "updated_at": now,
    }).eq("id", row["id"]).execute()


def revert_description(program_id: UUID, revision_id: str, reflag_sources: bool = False) -> Dict[str, Any]:
    """Restore a prior version — description AND/OR references — as a new ``revert`` revision.
    Restores the ``sources_snapshot`` (reactivating soft-deleted references) and, if the version had
    a description, writes it via ``update_program`` (so codegen/tag/embed re-fire). If
    ``reflag_sources``, the sources the reverted revision had anchored are re-flagged so the change
    returns to the curator/freshness path."""
    from src.freshness.worker import _now, recompute_program

    sb = _client()
    rows = (
        sb.table("funding_program_revisions").select("*")
        .eq("id", str(revision_id)).eq("program_id", str(program_id)).limit(1).execute().data or []
    )
    if not rows:
        raise ProgramNotFound(f"revision {revision_id}")
    rev = rows[0]
    snap = rev.get("sources_snapshot")
    if rev.get("description") is None and snap is None:
        raise IngestError("Diese Version hat nichts zum Wiederherstellen.")
    now = _now()
    if snap is not None:  # restore the reference list (reactivating soft-deleted sources)
        _restore_sources_snapshot(program_id, snap, now)
    if rev.get("description") is not None:  # restore the served text
        update_program(program_id, {"description": rev["description"]}, _record_revision_origin=None)
    _record_revision(program_id, rev.get("description"), "revert", None,
                     f"Wiederhergestellt auf Version {revision_id}.", rev.get("triage_refs"),
                     "curator", reverts_revision_id=revision_id, sources_snapshot=snap)
    if reflag_sources:
        for s in ((rev.get("triage_refs") or {}).get("sources") or []):
            _restore_source_anchor(sb, program_id, s.get("url"), s.get("prev_anchor_sig"),
                                   s.get("prev_anchor_content"))
        recompute_program(sb, str(program_id), now)
    return {"ok": True, "reflagged": bool(reflag_sources)}


def _prior_description(program_id: UUID, before_created_at: str) -> Optional[str]:
    """The description the program served immediately BEFORE the revision created at
    ``before_created_at`` — i.e. the most recent description-bearing revision older than it. None if
    there was none (the change introduced the first description)."""
    sb = _client()
    rows = (
        sb.table("funding_program_revisions").select("description,created_at")
        .eq("program_id", str(program_id)).not_.is_("description", "null")
        .lt("created_at", before_created_at).order("created_at", desc=True).limit(1).execute().data or []
    )
    return rows[0]["description"] if rows else None


def _invert_source_item(
    current: List[Dict[str, Any]], sc: Dict[str, Any], url: str,
) -> "tuple[List[Dict[str, Any]], str]":
    """Given the CURRENT reference list and the ``source_changes`` of the revision being partially
    reverted, undo just what that revision did to ``url`` → return ``(new_sources, label)``. Undo an
    add → drop it; undo a remove → put it back (title/type from ``source_changes.refs``); undo a
    replace (matched by either side) → drop the new URL and restore the old one."""
    from src.assistants.scraper.url_validation import _norm_url

    refs = sc.get("refs") or {}
    n = _norm_url(url)

    def _without(lst: List[Dict[str, Any]], drop_url: str) -> List[Dict[str, Any]]:
        dn = _norm_url(drop_url)
        return [s for s in lst if _norm_url(s.get("url", "")) != dn]

    def _entry(u: str) -> Dict[str, Any]:
        r = refs.get(u) or {}
        return {"title": r.get("title") or "Referenz", "url": u, "type": r.get("type") or "html"}

    for rep in (sc.get("replaced") or []):
        old_url, new_url = rep.get("old_url"), rep.get("new_url")
        if n in (_norm_url(old_url or ""), _norm_url(new_url or "")):
            out = _without(current, new_url or "")
            if old_url and _norm_url(old_url) not in {_norm_url(s.get("url", "")) for s in out}:
                out = out + [_entry(old_url)]
            return out, "Ersetzung rückgängig gemacht"

    added = {_norm_url(u or "") for u in (sc.get("added") or [])}
    removed = {_norm_url(u or "") for u in (sc.get("removed") or [])}
    if n in added:
        return _without(current, url), "Hinzufügen rückgängig gemacht"
    if n in removed:
        src_url = next((u for u in (sc.get("removed") or []) if _norm_url(u or "") == n), url)
        if n in {_norm_url(s.get("url", "")) for s in current}:
            return current, "Referenz bereits vorhanden"
        return current + [_entry(src_url)], "Referenz wiederhergestellt"
    raise IngestError("Diese Referenz gehört nicht zu dieser Änderung.")


def revert_revision_item(program_id: UUID, revision_id: str, kind: str, url: Optional[str] = None) -> Dict[str, Any]:
    """Partially revert ONE part of a revision — a single reference change or the description — rather
    than restoring the whole version. Each partial revert is itself recorded as a new ``revert``
    revision, so it is re-revertible. ``kind`` = ``description`` | ``source`` (``url`` required for
    ``source``)."""
    from src.freshness.worker import _now

    sb = _client()
    rows = (
        sb.table("funding_program_revisions").select("*")
        .eq("id", str(revision_id)).eq("program_id", str(program_id)).limit(1).execute().data or []
    )
    if not rows:
        raise ProgramNotFound(f"revision {revision_id}")
    rev = rows[0]
    now = _now()

    if kind == "description":
        if rev.get("description") is None:
            raise IngestError("Diese Version hat keine Beschreibungsänderung.")
        prior = _prior_description(program_id, rev["created_at"]) or ""
        update_program(program_id, {"description": prior}, _record_revision_origin=None)
        _record_revision(program_id, prior, "revert", None,
                         "Beschreibungsänderung zurückgesetzt.", None, "curator",
                         reverts_revision_id=revision_id)
        return {"ok": True, "kind": "description"}

    if kind == "source":
        if not url:
            raise IngestError("URL fehlt.")
        sc = rev.get("source_changes") or {}
        current = _sources_from_meta((get_program(program_id) or {}).get("source_meta"))
        new_sources, label = _invert_source_item(current, sc, url)
        if not new_sources:
            raise IngestError("Mindestens eine Referenz muss bleiben.")
        _restore_sources_snapshot(program_id, new_sources, now)
        snap = _sources_from_meta((get_program(program_id) or {}).get("source_meta"))
        _record_revision(program_id, None, "revert", None, f"{label}: {url}", None, "curator",
                         reverts_revision_id=revision_id, sources_snapshot=snap,
                         source_changes=_source_changes_diff(current, new_sources))
        return {"ok": True, "kind": "source", "url": url, "label": label}

    raise IngestError(f"Unbekannte Revert-Art: {kind!r}")


def update_program(
    program_id: UUID, fields: Dict[str, Any], _record_revision_origin: Optional[str] = "curator",
) -> Dict[str, Any]:
    """Patch curator-editable columns. Editing ``description`` re-fires re-embed /
    re-tag / re-codegen via the existing triggers (loop-safe).

    A **description change** is recorded as a ``funding_program_revisions`` row so it appears in the
    „Beschreibungs-Verlauf" and is revertible — by default as an ``origin='curator'`` edit. The
    rescraper and revert paths call this with ``_record_revision_origin=None`` because they record
    their own richer revision (with title / triage_refs / revert link); this keeps it exactly one
    revision per description change."""
    existing = get_program(program_id)
    if existing is None:
        raise ProgramNotFound(str(program_id))
    update = {k: v for k, v in (fields or {}).items() if k in _EDITABLE_PROGRAM_FIELDS}
    if not update:
        return existing
    update["updated_at"] = _now()  # curator edit → bump the modified marker
    # Addressing an obsolete flag, or changing the source (url / references), re-anchors
    # freshness so the worker re-baselines the current source on its next sweep.
    if existing.get("is_obsolete") or "url" in update or "source_meta" in update:
        update.update(_freshness_reset())
        sm = update.get("source_meta") if "source_meta" in update else existing.get("source_meta")
        new_urls = {(s or {}).get("url") for s in ((sm or {}).get("sources") or []) if (s or {}).get("url")}
        _reconcile_source_freshness(str(program_id), new_urls)
    sb = _client()
    resp = (
        sb.table("funding_programs").update(update).eq("id", str(program_id)).execute()
    )
    if _record_revision_origin:
        desc_changed = "description" in update and update["description"] != existing.get("description")
        old_sources = _sources_from_meta(existing.get("source_meta"))
        new_sources = _sources_from_meta(update["source_meta"] if "source_meta" in update else existing.get("source_meta"))
        source_changes = _source_changes_diff(old_sources, new_sources) if "source_meta" in update else None
        if desc_changed or source_changes:
            _record_revision(
                program_id, update["description"] if desc_changed else None, _record_revision_origin,
                None, None, None, _record_revision_origin,
                sources_snapshot=new_sources, source_changes=source_changes,
            )
    logger.info("updated funding_program=%s fields=%s", program_id, sorted(update))
    return (resp.data or [existing])[0]


def delete_program(program_id: UUID) -> Dict[str, Any]:
    """Hard-delete a program. The delete trigger emits an outbox event that removes
    the vector from Milvus."""
    existing = get_program(program_id)
    if existing is None:
        raise ProgramNotFound(str(program_id))
    sb = _client()
    sb.table("funding_programs").delete().eq("id", str(program_id)).execute()
    logger.info("hard-deleted funding_program=%s", program_id)
    return {"id": str(program_id), "deleted": True}


__all__ = [
    "enqueue_job",
    "list_jobs",
    "list_staging",
    "get_staging",
    "reject",
    "generate_staging",
    "promote",
    "promote_all",
    "find_duplicate_programs",
    "list_programs",
    "get_program",
    "update_program",
    "delete_program",
    "gather_rescrape_context",
    "apply_rescrape",
    "list_revisions",
    "revert_description",
    "revert_revision_item",
    "confirm_revision",
    "approve_major_change",
    "dismiss_major_change",
    "enqueue_rescrape",
    "RescrapeConflict",
    "IngestError",
    "StagingNotFound",
    "StagingConflict",
    "PromotionTargetNotFound",
    "DuplicateProgram",
    "ProgramNotFound",
]
