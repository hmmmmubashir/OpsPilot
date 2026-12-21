# OpsPilot Ingestion Workers, Durable Dispatch & Repository Sync Architecture

This guide documents OpsPilot's Task 07 Milestone 2 background worker infrastructure, PostgreSQL-backed durable job dispatcher, GitHub Trees/Blobs synchronization pipeline, local Windows vs. Docker workflows, and Java/Spring Boot architecture parallels.

---

## 1. Celery & Redis Architecture

OpsPilot uses **Celery 5 (`celery[redis]`)** backed by local Redis as a pure message broker, while **PostgreSQL remains the single authoritative source of truth** for ingestion job status (`ingestion_jobs`):

- **Broker Isolation**: Redis DB `0` (`REDIS_DB=0`) holds auth rate limits, OAuth PKCE states, and AES-256-GCM encrypted GitHub installation tokens. Redis DB `1` (`CELERY_BROKER_DB=1`) isolates Celery task queues (`queue="ingestion"`).
- **No Redis Result Backend**: `result_backend=None` and `task_ignore_result=True` eliminate split-brain status between Redis and PostgreSQL.
- **At-Least-Once Durability**:
  - `task_acks_late=True` and `task_reject_on_worker_lost=True`: A message is only acknowledged after execution finishes cleanly, or re-delivered if a worker dies mid-flight.
  - `worker_prefetch_multiplier=1`: Prevents one worker from hoarding multiple long-running repository sync tasks.
  - `task_serializer="json"` & `accept_content=["json"]`: Safe, inspectable wire format without Pickle deserialization risk.
  - Soft (`600s`) and hard (`660s`) time limits prevent runaway tasks from blocking workers permanently.

---

## 2. PostgreSQL-Backed Durable Dispatcher & Job Lifecycle

A common distributed-systems failure is committing a DB row and crashing before Redis receives the message (leaving a job stuck `queued` forever). OpsPilot eliminates this using **PostgreSQL-first commit + `SKIP LOCKED` lease recovery**:

```text
  API Request (POST .../sync)
       │
       ▼  1. Commit IngestionJob (status='queued', dispatched_at=NULL, force_sync=...)
  PostgreSQL (ingestion_jobs) ◄──────────────────────────────────────────┐
       │                                                                 │
       ├──► 2. Best-effort immediate enqueue (dispatch_committed_job_best_effort)
       │                                                                 │
       └──► 3. Durable Dispatcher loop (app.workers.dispatcher)          │
               ├─ Phase 1: recover_stale_running_jobs()                  │
               │     - Requeue stale 'running' jobs (heartbeat expired)  │
               │     - Mark 'failed' ('retry_exhausted') if max reached  │
               ├─ Phase 2: SELECT ... FOR UPDATE SKIP LOCKED             │
               │     - Claims queued jobs lacking dispatched_at OR whose │
               │       claim lease / reconcile timeout expired           │
               │     - Sets dispatch_claimed_by + expires_at, COMMITS!   │
               └─ Phase 3: Enqueue to Celery outside DB locks            │
                     - Success → clears lease, records dispatched_at     │
                     - Failure → releases lease with backoff; stays safe ┘
```

### Idempotent Worker Execution
Because Celery and crash recovery provide **at-least-once delivery**, `RepositorySyncExecutor.execute_sync_job` runs `claim_for_running` (`SELECT ... FOR UPDATE`):
- Terminal jobs (`completed`, `partial`, `failed`, `cancelled`) return `"already_terminal"` cleanly (no-op).
- Freshly heartbeating `running` jobs return `"already_running"`.
- Eligible jobs increment `attempt_count`, record `started_at`/`last_heartbeat_at`, and check repository/job existence before committing every batch (`ingestion_db_batch_size=50`).
- Transient upstream errors (`GitHubRateLimitError`, `GitHubNetworkError`, `GitHubUpstreamServerError`) schedule bounded exponential backoff (`min(5 * 2^(attempt-1), 300)` or GitHub `Retry-After`) when `attempt_count < max_attempts`, and fail cleanly once `max_attempts` is reached.

---

## 3. GitHub Trees & Blobs Synchronization Pipeline

Rather than cloning full repositories with `git clone` or downloading large repository ZIP archives, OpsPilot synchronizes repositories selectively via GitHub's read-only REST APIs using short-lived tokens scoped strictly to `repository_ids=[github_repo_id]`:

1. **Branch HEAD Check**: `GET /repos/{owner}/{repo}/branches/{default_branch}` returns the authoritative `commit_sha` and root `tree_sha`. If `not job.force_sync` and `repository.last_indexed_commit_sha == commit_sha`, the job completes immediately as a no-op.
2. **Tree Discovery & Truncated Fallback**: Calls `GET /repos/{owner}/{repo}/git/trees/{tree_sha}?recursive=1`. If GitHub returns `truncated: true`, OpsPilot falls back to bounded non-recursive breadth-first traversal (`ingestion_tree_max_dirs`, `ingestion_tree_max_entries`), skipping excluded directories (`.git`, `node_modules`, `.venv`, `dist`, `build`, etc.) *before* fetching their subtrees.
3. **Security Precedence & Filtering**: Fetches root `.gitignore` (if present), applies immutable security/directory exclusions *before* `.gitignore` rules (so `!.env` cannot override security), enforces allowlisted extensions and file/repo size ceilings.
4. **Incremental Skip & Bounded Concurrency**: Compares `(file_path, git_blob_sha)` against existing active `Document`/`DocumentVersion` rows in bulk (`get_repo_file_map_with_current_versions`). Unchanged files update `last_seen_commit_sha` without calling the Blobs API. New/modified blobs download concurrently with `ThreadPoolExecutor(max_workers=4)` (`ingestion_blob_concurrency`), verify decoded byte length against tree size, validate strict UTF-8 / NUL-byte absence, normalize line endings, and run `scan_content_for_secrets()` **before** persistence.
5. **Historical Replay & Retention**:
   - New content creates `DocumentVersion(version_number=N+1, is_current=True)` atomically after clearing previous `is_current=True`.
   - Unchanged content (even during `force=True`) updates `last_seen_commit_sha` without duplicating rows.
   - Files removed from the Git tree transition `Document.status = 'deleted'` while preserving historical versions.
   - `prune_unpinned_versions` enforces `ingestion_version_retention_limit=5` without pruning `is_pinned=True` investigation evidence versions.
   - Explicit repository unlinking (`DELETE .../repositories/{repo_id}`) triggers PostgreSQL `ON DELETE CASCADE` to immediately erase private source copies (`documents`, `document_versions`, `ingestion_jobs`) per ADR-0007 and ADR-0008.

---

## 4. Running Locally: Two Supported Modes

### Mode A: Native Windows Development

1. Start PostgreSQL + Redis infrastructure only:
   ```powershell
   docker compose up -d
   ```
2. Run FastAPI (Terminal 1, from `backend\`):
   ```powershell
   .\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
   ```
3. Run Celery Worker with `--pool=solo` (Terminal 2, from `backend\`):
   ```powershell
   .\.venv\Scripts\celery.exe -A app.workers.celery_app worker --pool=solo --loglevel=INFO -Q ingestion
   ```
4. Run Durable PostgreSQL Dispatcher (Terminal 3, from `backend\`):
   ```powershell
   .\.venv\Scripts\python.exe -m app.workers.dispatcher
   ```
5. Run Vite Frontend (Terminal 4, from `frontend\`):
   ```powershell
   npm.cmd run dev
   ```

All backend Python processes resolve `STORAGE_LOCAL_ROOT=.local_storage` to `backend\.local_storage`.

### Mode B: Full Docker Application Mode

Stop any native API/worker/dispatcher running on host port `8000`, then start the full stack with the `app` Compose profile:

```powershell
docker compose --profile app up -d --build
```

All three containers (`opspilot-api`, `opspilot-worker`, `opspilot-dispatcher`) mount the shared named volume `opspilot_storage` at `/app/.local_storage` with `STORAGE_LOCAL_ROOT=/app/.local_storage`, and connect over `opspilot-net` (`POSTGRES_HOST=postgres`, `REDIS_HOST=redis`), while keeping Postgres/Redis bound only to `127.0.0.1`.

---

## 5. Document Upload, Extraction Lifecycle & Retention Cleanup

### Upload & Extraction Flow

1. **Bounded Streaming & Hashing (`POST /api/v1/organizations/{org_id}/projects/{project_id}/documents`)**:
   - Reads FastAPI `UploadFile` in `64 KiB` chunks while computing `raw_file_sha256` incrementally and aborting immediately with `413 Payload Too Large` if size exceeds `INGESTION_MAX_UPLOAD_BYTES` (`10 MiB` default).
   - Runs `validate_upload_preflight()` (never trusting HTTP `Content-Type` headers): sanitizes single-segment filenames, enforces allowed extensions (`.pdf`, `.docx`, `.md`, `.markdown`, `.mdx`, `.txt`, `.rst`), checks magic bytes (`%PDF-`, `PK\x03\x04` + `[Content_Types].xml` + `word/`), rejects ZIP bombs (`INGESTION_MAX_DOCX_UNCOMPRESSED_BYTES`), encrypted/corrupt PDFs (`INGESTION_MAX_PDF_PAGES`), and NUL/non-UTF-8 text without executing full synchronous PDF/DOCX extraction inside FastAPI.
2. **Duplicate Upload Prevention**:
   - Checks `find_uploaded_by_raw_sha256` within `(organization_id, project_id)` and enforces PostgreSQL partial unique index `uq_documents_project_raw_upload_sha256`. Concurrent duplicate uploads commit at most once and compensate any losing blob immediately (`409 Conflict`). Identical files in separate projects remain allowed.
3. **Opaque Storage & Transactional Outbox**:
   - Writes raw bytes atomically via `LocalBlobStorage` under `orgs/{org_id}/projects/{project_id}/uploads/{doc_id}.bin`, commits `Document(status='pending')` + `IngestionJob(job_type='doc_extract', status='queued')`, and calls `dispatch_committed_job_best_effort()`. If DB commit fails, the newly stored blob is deleted immediately; if broker dispatch fails, the blob and queued PostgreSQL job stay intact for `IngestionDispatcher`.
4. **Asynchronous Extraction (`extract_document_task` / `DocumentExtractionExecutor`)**:
   - **Document status transitions**: `pending` → `processing` → `extracted` (or `failed` on permanent errors).
   - **Job status transitions**: `queued` → `running` → `completed` / `failed` (with exponential backoff retries via Celery on transient `StorageError` / `SQLAlchemyError` up to `max_attempts`, and permanent `failed` without retries on `DocumentParseError` such as `pdf_no_extractable_text` for scanned/image-only PDFs or `zip_bomb_detected`).
   - Re-checks `Document` and `IngestionJob` rows (`FOR UPDATE`) before inserting `DocumentVersion` so concurrent document deletion cancels cleanly without recreating deleted rows.

### Document & Project Job APIs

- `POST /api/v1/organizations/{org_id}/projects/{project_id}/documents` (`owner`/`admin`/`member`, CSRF) → `202 Accepted` (`DocumentUploadResponse`).
- `GET /api/v1/organizations/{org_id}/projects/{project_id}/documents` (all 4 roles) → paginated metadata (`search`, `source_type`, `status`, `mime_type`); omits `raw_storage_key` and extracted content.
- `GET /api/v1/organizations/{org_id}/projects/{project_id}/documents/{document_id}?include_preview=false` (all 4 roles) → metadata + opt-in `preview` truncated to `4000` chars (`preview_truncated`).
- `DELETE /api/v1/organizations/{org_id}/projects/{project_id}/documents/{document_id}` (`owner`/`admin`/`member`, CSRF) → deletes uploaded document (`204`); returns `409 Conflict` for `repo_file` documents or any document with `is_pinned=True` historical versions.
- `GET /api/v1/organizations/{org_id}/projects/{project_id}/ingestion-jobs` & `GET .../ingestion-jobs/{job_id}` (all 4 roles) → project-scoped job listing and polling.
- `POST /api/v1/organizations/{org_id}/projects/{project_id}/ingestion-jobs/{job_id}/retry` (`owner`/`admin`/`member`, CSRF) → resets `failed`/`partial` jobs (`202 Accepted`) or rejects `queued`/`running`/`completed` with `409 Conflict`.

### Retention, Cascade & Orphan Storage Recovery

- **Document deletion**: Commits PostgreSQL delete first (capturing `raw_storage_key`), then deletes the blob via `LocalBlobStorage.delete()`. Failed disk unlinks are recoverable idempotently by `cleanup_orphaned_project_uploads()` (using `min_age_seconds` grace windows during background sweeps).
- **Project & Organization deletion**: `ProjectService.delete_project()` and `OrganizationService.delete()` commit PostgreSQL cascades (removing tenant rows while preserving user accounts) and clean up scoped storage prefixes (`build_project_uploads_prefix` / `build_organization_prefix`) through validated `LocalBlobStorage.delete_prefix()` rather than raw recursive directory deletes.

---

## 6. Spring Boot Comparison & Interview Q&A

| Concept | Java / Spring Boot Equivalent | OpsPilot (Python / FastAPI / Celery) |
|---|---|---|
| Async Worker Queue | `@Async` / Spring AMQP (`@RabbitListener`) / Kafka | Celery + Redis (`task_acks_late=True`, JSON serializer) |
| Transactional Outbox / Dispatcher | `@Scheduled` + `SELECT ... FOR UPDATE SKIP LOCKED` outbox poller | `IngestionDispatcher` (`claim_jobs_for_dispatch` + `SKIP LOCKED`) |
| Optimistic/Pessimistic Locking | `@Lock(PESSIMISTIC_WRITE)` / JPA `@Version` | `SELECT ... WITH FOR UPDATE` (`claim_for_running`, `add_new_version`) |
| Multipart Upload & Validation | `MultipartFile` + Tika/PDFBox + `@Transactional` | Bounded `UploadFile.read(64KB)` + `pypdf`/`python-docx` + `LocalBlobStorage` |
| Thread Pool Concurrency | `ExecutorService` / `CompletableFuture` | `concurrent.futures.ThreadPoolExecutor(max_workers=4)` |
| Configuration Management | `@ConfigurationProperties` (`application.yml`) | Pydantic `BaseSettings` (`app.core.config.Settings`) |

### Key Interview Questions & Answers

1. **Why pair Celery with a PostgreSQL-backed dispatcher instead of calling `.delay()` directly inside the HTTP handler alone?**
   - Calling `.delay()` after `db.commit()` creates a dual-write gap: if the API process crashes or Redis restarts between `commit()` and `send_task()`, the job stays `queued` forever. Committing the job in PostgreSQL first and having a `SKIP LOCKED` dispatcher scan `dispatched_at IS NULL` (plus expired claims and stale `running` heartbeats) guarantees eventual execution—identical to the **Transactional Outbox** pattern in Spring Boot microservices.
2. **Why `FOR UPDATE SKIP LOCKED` in `claim_jobs_for_dispatch`, and why commit the lease before talking to Redis?**
   - `SKIP LOCKED` allows multiple dispatcher instances to pull disjoint batches without blocking each other. Committing a short lease (`dispatch_claimed_by`, `dispatch_claim_expires_at`) **before** calling Redis avoids holding PostgreSQL connection-pool row locks across potentially slow network I/O or Redis timeouts.
3. **Why does Celery need `--pool=solo` on native Windows, while Linux Docker uses prefork concurrency?**
   - Celery's default `prefork` pool relies on POSIX `os.fork()`, which Windows does not support. `--pool=solo` executes tasks sequentially inside the single worker process on Windows, while Linux containers in `docker-compose.yml` use `--concurrency=2`.
4. **How do you handle duplicate concurrent uploads and storage-vs-DB consistency without distributed two-phase commit (2PC)?**
   - Upload writes the binary under an opaque UUID key first, then relies on PostgreSQL's partial unique index `uq_documents_project_raw_upload_sha256` inside the DB transaction. If the transaction fails (e.g., concurrent `UniqueViolation`), compensating cleanup immediately deletes the losing blob, and any crash before deletion is swept idempotently by `cleanup_orphaned_project_uploads()` comparing disk keys against PostgreSQL.
5. **How do you guarantee idempotency when Celery delivers the same extraction or sync task twice?**
   - Every task runs `claim_for_running` (`FOR UPDATE` row lock): terminal jobs immediately short-circuit, `upsert_repo_file` reuses `(repository_id, file_path)`, and `DocumentVersion` deduplicates by `content_hash` + partial unique index `uq_document_versions_single_current`.

---

## 7. Frontend Ingestion & Documentation Architecture (Milestone 4)

1. **Tenant-Scoped TanStack Query Polling & Cache Invalidation**:
   - All hooks (`useDocuments`, `useIngestionJobs`, `useRepositorySync`) key queries strictly under `["organizations", orgId, "projects", projectId, ...]` (plus repository ID, pagination, and filter parameters), preventing stale cross-tenant leakage during organization switches.
   - Active job queries (`queued` or `running`) poll PostgreSQL indirectly via FastAPI every `2.5s` (`refetchInterval`), pause when the tab is backgrounded (`refetchIntervalInBackground: false`), and stop automatically once jobs reach a terminal state (`completed`, `partial`, `failed`, `cancelled`).
   - Transition detection triggers automatic cache invalidation of project documents, connected repositories, synced source file metadata, and organization repository lists when background jobs finish.
2. **Multipart `FormData` Uploads & Honest Progress**:
   - `apiClient.ts` detects `FormData` bodies, omits `Content-Type: application/json` so the browser generates the multipart boundary automatically, preserves `credentials: "include"` + `X-CSRF-Token` + `401` refresh retry, and surfaces an honest indeterminate upload indicator (no fabricated percentages).
   - Client-side extension/size checks mirror backend defaults (`10 MiB`, PDF/DOCX/Markdown/TXT/RST) for immediate feedback, while FastAPI remains authoritative (`413`, `415`, `422`, `409` duplicate SHA-256).
3. **Safe Previews & Honest Indexing Boundaries**:
   - `DocumentPreviewDialog` fetches `GET .../documents/{document_id}?include_preview=true` and renders extracted text safely inside `<pre>` without `dangerouslySetInnerHTML`, respecting the `4,000`-character truncation notice and never exposing `raw_storage_key` or filesystem paths.
   - UI labels reflect **ingested source files** and **extracted** documents accurately without claiming vector indexing or RAG search before Task 08.
4. **UI RBAC vs. Backend Authority**:
   - Viewers receive read-only browsing (sync history, ingested file metadata, document list/preview, activity feed); Owners, Admins, and Members see Sync Now, confirmed Force Sync, Upload Document, Delete Document, and job Retry actions, while FastAPI remains the actual security boundary enforcing `403`/`404`/`409`.

---

## 8. Knowledge Chunking & Embedding Indexing Pipeline (Task 08 Milestone 2)

- **Celery Task & Durable Queueing**: `app.workers.ingestion_tasks.index_knowledge_task` executes `IngestionJob(job_type='knowledge_index')` via `IngestionDispatcher` on queue `ingestion`, supporting project-wide (`repository_id=NULL, document_id=NULL`), repository-scoped (`repository_id`), and document-scoped (`document_id`) indexing.
- **Automatic Non-Blocking Pipeline Trigger & Durable Follow-Up**: When `AI_AUTO_INDEX_ON_INGESTION=true`, successful `extract_document_task` and `sync_repository_task` runs call `enqueue_auto_knowledge_index_best_effort()` under a `Project` `FOR UPDATE` row lock:
  - **Hierarchy Exclusion**: Project-wide, repository-scoped, and document-scoped `knowledge_index` triggers all serialize on `projects(organization_id, id)` and call `find_overlapping_knowledge_index_jobs()` so conflicting overlapping scopes fail fast (`409 Conflict` on manual triggers/retries) without duplicate inference load.
  - **Crash-Safe Rescan Coalescing**: When a new `DocumentVersion` arrives while an overlapping `knowledge_index` job is running (or narrower in scope, e.g., single document inside a synced repository), `enqueue_auto_knowledge_index_best_effort()` sets `rescan_requested=true` (and `rescan_repository_id` when widening scope) on the active PostgreSQL row rather than losing the work or chaining N duplicate jobs. Upon completion under `Project` `FOR UPDATE`, `KnowledgeIndexingExecutor` atomically clears the flag and commits at most one follow-up queued job (`dispatched_at=NULL` recovery-safe via `IngestionDispatcher`).
- **Replace-Only-After-Success & Failure Isolation**:
  - Embeddings are computed in bounded batches (`AI_EMBEDDING_BATCH_SIZE=16`, concurrency `1`) *before* mutating `document_chunks`; existing valid chunks survive if embedding fails mid-job.
  - Transient runtime/database outages (`EmbeddingTimeoutError`, `EmbeddingProviderUnavailableError`, `SQLAlchemyError`) trigger bounded exponential retries via `schedule_retry()` + `RetryableIndexingTaskError`, while previously `extracted` documents remain `extracted` (never marked `failed`) if `max_attempts` is exhausted.
  - Mixed project batches record individual permanent content/dimension errors cleanly and finish `partial` without aborting healthy documents.
- **Knowledge Indexing APIs (`/api/v1/organizations/{org_id}/projects/{project_id}`)**:
  - `POST .../knowledge/index`, `POST .../repositories/{repo_id}/index`, `POST .../documents/{document_id}/index` (`owner`/`admin`/`member`, CSRF, `202 Accepted` / `409 Conflict` on active job).
  - `GET .../knowledge/status` (all 4 roles; returns aggregate counts + active model/revision/chunker signature without exposing vectors or storage paths).
  - `GET .../knowledge/jobs`, `GET .../knowledge/jobs/{job_id}`, and `POST .../knowledge/jobs/{job_id}/retry` (tenant-scoped listing, polling, and failed/partial retry).

---

## 9. Snapshot Manifests & Tree-sitter Code Analysis Pipeline (Task 08 Milestone 3)

- **Snapshot Manifest Lifecycle (`RepositorySyncExecutor`)**: Repository synchronization resolves unchanged files to their existing `DocumentVersion` rows, inserts new versions only when content changes, omits deleted files, stores a canonical `repository_snapshots` row (`complete` or `incomplete`) plus `repository_snapshot_files` manifest entries, and blocks automatic OSKE triggers whenever a sync finishes `partial`/`failed` with an `incomplete` snapshot.
- **Celery Task & Transactional Dispatch (`analyze_code_structure_task`)**: Runs `IngestionJob(job_type='code_analysis')` on the `ingestion` queue via `IngestionDispatcher` (`FOR UPDATE SKIP LOCKED`) and `CodeAnalysisExecutor`:
  - **Complete-Sync Auto Hook**: When `oske_auto_analyze_on_sync=True`, `sync_repository_task` calls `enqueue_auto_code_analysis_best_effort()` **only** when the sync ends `completed` and `snapshot_status == 'complete'`.
  - **Deduplication & Idempotency**: Non-forced runs reuse an existing `completed` `CodeAnalysisRun` matching `(snapshot_id, parser_version)` rather than duplicating entity/edge rows, while `oske_parser_version` upgrades or `force=True` record distinct versioned runs. Active `code_analysis` jobs serialize per `Repository` row lock (`FOR UPDATE`) and reject duplicate triggers with `409 Conflict`.
  - **Transient vs. Permanent Handling**: Database outages (`SQLAlchemyError`) trigger bounded exponential retries via `schedule_retry()` + `RetryableAnalysisTaskError`, whereas per-file syntax/size/AST-depth/node limits isolate diagnostics on the run without crashing healthy files in the snapshot.
- **Code Structure APIs (`/api/v1/organizations/{org_id}/projects/{project_id}/repositories/{repo_id}/code-structure`)**:
  - `POST .../analyze` & `POST .../jobs/{job_id}/retry` (`owner`/`admin`/`member`, CSRF) → `202 Accepted` / `409 Conflict` (`incomplete` snapshot or active job) / `404` cross-tenant.
  - `GET .../status`, `GET .../snapshots`, `GET .../runs`, `GET .../summary`, `GET .../entities`, `GET .../entities/{entity_id}`, and `GET .../entities/{entity_id}/relationships` (all 4 roles; strictly scoped by `(organization_id, project_id, repository_id)`).
