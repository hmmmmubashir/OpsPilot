# ADR-0008: Ingestion Schema, Storage Abstraction, Versioning, and File Security

- **Status**: Accepted
- **Date**: 2026-12-20
- **Task**: Task 07 — Repository and Documentation Ingestion (Milestone 1)
- **Supersedes / Extends**: Extends ADR-0003 (Hybrid RAG & Celery) and ADR-0007 (GitHub App Integrations & Repository Retention)

---

## Context

OpsPilot ingests two distinct categories of project evidence:
1. **Repository source files** synchronized from GitHub installations connected to OpsPilot projects.
2. **Uploaded technical documentation** (`.pdf`, `.docx`, `.md`, `.markdown`, `.mdx`, `.txt`, `.rst`) submitted by organization members.

Subsequent milestones (Task 07 Milestones 2–3, Task 08 RAG/chunking/embeddings, and Task 09+ AI Investigations) require:
- Replaying or inspecting the exact repository revision (`commit_sha`, `git_blob_sha`) referenced by a historical investigation without silently overwriting source versions.
- Avoiding unbounded database growth while protecting evidence versions cited by investigations.
- Deduplicating concurrent identical file uploads per project without conflating raw binary digests with normalized text hashes.
- Supporting both native Windows development (`fastapi` + `celery --pool=solo`) and Docker Compose deployments on a strict zero-spend stack.
- Enforcing strict multi-tenant composite foreign-key isolation (`(organization_id, project_id)` and `(organization_id, repository_id)`) and preventing secret or malformed binary ingestion.

---

## Decisions

### 1. Normalized `Document` + Immutable `DocumentVersion` Schema

We split logical asset identity from immutable content snapshots:

- **`documents`**: One row per logical `(repository_id, file_path)` (for `source_type = 'repo_file'`) or uploaded file (`source_type = 'uploaded_doc'`). Enforces tenant isolation via composite foreign keys to `projects(organization_id, id)` and `repositories(organization_id, id)` (`ON DELETE CASCADE`), and exposes `UNIQUE (organization_id, id)` for downstream tables (`document_versions`, `ingestion_jobs`, and future chunks/embeddings).
- **`document_versions`**: Immutable extracted UTF-8 snapshots (`version_number`, `content_hash`, `git_blob_sha`, `commit_sha`, `last_seen_commit_sha`, `content_text`, `is_current`, `is_pinned`).

#### Avoiding Circular Foreign Keys
Rather than adding a `current_version_id` foreign key on `documents` (which creates a circular reference between `documents` and `document_versions`), PostgreSQL enforces at most one active version per document via a partial unique index:

```sql
CREATE UNIQUE INDEX uq_document_versions_single_current
ON document_versions (document_id)
WHERE is_current IS TRUE;
```

#### Avoiding Duplicate Storage for Unchanged Files
When a subsequent repository sync sees an unchanged file (`content_hash` matches the current version), `DocumentRepository.mark_version_seen_at_commit()` updates `last_seen_commit_sha` instead of duplicating `content_text` into a new row.

#### Bounded Historical Retention & Investigation Pinning
Unbounded version history risks runaway storage on active repositories. `Settings.ingestion_version_retention_limit` (default `5`) bounds unpinned non-current versions per document via `DocumentRepository.prune_unpinned_versions()`. Once investigation evidence links to a version, `is_pinned = True` protects that row from automatic pruning so historical investigation replay remains intact.

**Alternatives Rejected**:
- *Single mutable `documents` table overwriting `content_text` in place*: Loses commit-level replayability and breaks historical evidence citations.
- *Full `repository_snapshots` join table copying all unchanged file rows on every commit*: Multiplies database storage by commit count unnecessarily when `commit_sha` + `last_seen_commit_sha` on content-deduplicated versions captures revision provenance concisely.

---

### 2. Distinct Binary Upload vs Extracted Text vs Git Blob Hashes

We keep three separate hash concepts and never overload a column:
1. `Document.raw_file_sha256`: SHA-256 of the uploaded raw binary (`.pdf`, `.docx`, etc.). Used solely for uploaded documents (`source_type = 'uploaded_doc'`) and protected by a project-scoped partial unique index (`uq_documents_project_raw_upload_sha256`) on `(organization_id, project_id, raw_file_sha256)` so concurrent duplicate uploads fail atomically at the database layer.
2. `DocumentVersion.content_hash`: SHA-256 of normalized extracted UTF-8 text (`\r\n` / `\r` normalized to `\n`, leading BOM stripped). Used for both repository files and uploaded documents to detect content changes and drive future incremental re-indexing in Task 08.
3. `DocumentVersion.git_blob_sha`: Git object SHA returned by GitHub's Trees/Blobs API.

---

### 3. Storage Abstraction & Single Shared Root Across API and Worker

Uploaded raw binaries are written via a `BlobStorageBackend` protocol (`app/storage/base.py`) currently implemented by `LocalBlobStorage` (`app/storage/local.py`), while extracted UTF-8 text lives in `document_versions.content_text` for full-text/chunking queries without filesystem I/O.

- **Opaque tenant keys**: Keys always follow `org/{org_id}/projects/{project_id}/uploads/{document_id}.bin`, never containing user-supplied filenames or raw server paths.
- **Path traversal & atomic writes**: `LocalBlobStorage` rejects `..`, backslashes, drive prefixes, NUL bytes, and symlink escapes outside `root_dir`, and writes atomically via a temporary file + `os.replace()`.
- **Native Windows & Docker compatibility**: `Settings.resolved_storage_root` resolves relative `STORAGE_LOCAL_ROOT=".local_storage"` against `backend/` (`backend/.local_storage`) rather than process CWD, ensuring native Windows FastAPI and Celery `--pool=solo` access the same root, while Docker mounts a single shared volume path override.
- **Orphan recovery**: `cleanup_orphaned_project_uploads()` compares `LocalBlobStorage.list_keys()` under a project prefix against PostgreSQL `raw_storage_key` references (excluding fresh grace-period files) to remove leftover binaries after failed transactions.

**Alternatives Rejected**:
- *Storing raw binaries inside PostgreSQL `BYTEA`*: Bloats PostgreSQL WAL/backups and cannot stream cleanly into object storage later.
- *Paid S3 / managed object storage*: Violates OpsPilot's permanent zero-spend constraint; `BlobStorageBackend` preserves clean migration to MinIO or S3-compatible storage later.

---

### 4. Durable PostgreSQL-Backed `IngestionJob` Dispatch

PostgreSQL `ingestion_jobs` is the authoritative source of truth for job status (`queued`, `running`, `completed`, `partial`, `failed`, `cancelled`). To eliminate race conditions between DB commits and Redis Celery enqueue:
- Jobs are committed first in PostgreSQL with `dispatched_at = NULL`, `attempt_count = 0`, `max_attempts = 3`, and `idempotency_key`.
- Enqueue records `celery_task_id` and `dispatched_at`.
- `IngestionJobRepository.list_undispatched_queued_jobs()` enables a reconciler/dispatcher to recover jobs left `queued` with `dispatched_at IS NULL` after an API crash.
- Partial unique indexes (`uq_ingestion_jobs_active_repo_sync`, `uq_ingestion_jobs_active_doc_extract`) prevent duplicate concurrent jobs for the same repository or document.

---

### 5. Scanned PDFs, Document Preview Contract, and Defense-in-Depth Security

- **Scanned / image-only PDFs**: `pypdf` extracts embedded PDF text within bounded page limits (`ingestion_max_pdf_pages = 500`). If no meaningful text exists, parsing raises `DocumentParseError(code="pdf_no_extractable_text")` explicitly rather than marking the upload extracted or introducing OCR/Tesseract in Task 07.
- **Opt-in bounded preview**: Document metadata responses must omit `content_text` by default and never expose `raw_storage_key`. Opt-in previews (`GET /documents/{document_id}?include_preview=true`) truncate `content_text` to `ingestion_preview_max_chars = 4000`.
- **Upload security**: Filenames are stripped and validated via `sanitize_filename()`. Formats are verified by magic bytes (`%PDF-`, `PK\x03\x04` + `[Content_Types].xml` + `word/`) and ZIP-bomb pre-decompression thresholds (`50 MiB` uncompressed / entry-count / compression-ratio bounds for `.docx`), not browser `Content-Type` headers.
- **Repository filtering & secret scanning**: Security exclusions (`.env`, `*.pem`, `*.key`, `.git`, `node_modules`, `.venv`, etc.) execute **before** `.gitignore` rules so `.gitignore` negation (`!.env`) cannot expose secrets. Content-level regex scanning (`scan_content_for_secrets`) blocks PEM blocks, GitHub/AWS/OpenAI/Anthropic/Google/Slack/Stripe keys, URI credentials, and secret assignments without logging or storing matched secret values.

---

## Consequences

- **Positive**: Clean separation between PostgreSQL metadata/extracted text and blob storage; deterministic commit-level source versioning; strong DB-enforced tenant and deduplication guarantees; zero-cost local toolchain.
- **Trade-offs**:
  - `LocalBlobStorage` assumes a single-host filesystem or shared Docker volume between FastAPI and Celery workers; multi-node worker deployments in the future will implement an S3/MinIO `BlobStorageBackend`.
  - Regex secret scanning cannot catch arbitrary high-entropy secrets without risking high false-positive rates on source code; high-confidence pattern matching + strict filename/directory exclusion is paired with explicit documentation of limitations.
