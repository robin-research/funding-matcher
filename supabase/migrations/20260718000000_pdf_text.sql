-- PDF freshness by extracted TEXT (see docs/freshness-detection.md).
--
-- A readable PDF's `last_content` is now its extracted text, so it diffs exactly like an HTML
-- source (hunks, ignore rules, change-triage). What we cannot read as text (scans, encrypted,
-- corrupt, broken font encodings) keeps the byte snapshot and is marked method='pdf_bytes'.
--
-- pdf_byte_sha: the file's byte hash, kept as an INFORMATIONAL marker only — deliberately NOT part
-- of the change signature. Folding it in would resurrect the false positive this change removes: a
-- cosmetic re-export (new /ModDate, identical content) changes the bytes but not the text.
--
-- pdf_reissued_at: set when the bytes moved while the extracted text stayed identical — i.e. the
-- file was re-issued with unchanged content. Surfaced on the card („Datei neu ausgegeben — Text
-- unverändert") but never flags the source as Veraltet.
alter table public.program_source_freshness
  add column if not exists pdf_byte_sha text,
  add column if not exists pdf_reissued_at timestamptz;
