# OpsPilot AI & Orchestration Architecture

> **Implementation vs. Conceptual Roadmap Note:** Sections **6–11** below document the **implemented** Task 08–09 subsystems (`Tree-sitter` OSKE, Hybrid RRF Retrieval, 18-case Retrieval Benchmark Runner, 6-stage `LangGraph` `StateGraph` persisting `investigation_agent_steps` / `investigation_evidence` / `investigation_findings` / `investigation_events`, `DeterministicCitationValidator`, local `OllamaLLMProvider`, and Read-Only STDIO MCP). In Sections 1–5 below, the conceptual `6-agent` labels and `Langfuse` telemetry reflect initial design terminology; `Langfuse` tracing, `tool_executions`, and `approval_requests` proposals (Task 10) are not yet active in runtime code.

## 1. Isolation & Design Principles

All AI-related logic is strictly isolated under `backend/app/ai/` and `backend/app/mcp/`. Application services invoke AI workflows through typed Pydantic input/output contracts—never by embedding prompts or LangGraph internals inside API routes or database repositories.

```text
backend/app/ai/
├── agents/       # Individual agent nodes (Planner, Repo, Docs, Investigator, Verifier, Report)
├── graphs/       # LangGraph StateGraph definitions, edges, and checkpointing
├── rag/          # File & document parsers, chunkers, embedding pipelines
├── retrieval/    # Hybrid retrieval (pgvector cosine + Postgres full-text + RRF/reranking)
├── prompts/      # Versioned prompt templates with untrusted-input delimiters
└── evaluation/   # Citation, coverage, relevance, and cost/latency evaluators
```

---

## 2. Multi-Agent Orchestration (LangGraph)

OpsPilot uses a deterministic **LangGraph `StateGraph`** rather than free-form multi-agent chat. A typed `InvestigationState` flows between bounded nodes with explicit step budgets and iteration caps.

### Agent Flow

```text
[User Query / Bug Report]
           │
           ▼
   (1) Planner Agent ──> Produces InvestigationPlan (questions, targets, budget)
           │
           ├──────────────────────┐
           ▼                      ▼
  (2) Repository Agent    (3) Documentation Agent
  (Code search, AST/file,     (Uploaded docs, ADRs,
   Git commit context)         runbooks via RAG)
           │                      │
           └──────────┬───────────┘
                      ▼
           (4) Bug Investigator
           (Correlates evidence, forms & tests hypotheses)
                      │
                      ▼
           (5) Verification Agent
           (Challenges unsupported claims, verifies file/line citations)
                      │
        ┌─────────────┴─────────────┐
        │ Gaps remain & budget left │ Verified / budget exhausted
        ▼                           ▼
  Loop back to              (6) Report Agent
  Repo/Docs/Investigator    (Structured findings + optional proposed actions)
```

### Agent Responsibilities & Constraints

| Agent | Inputs | Outputs | Allowed Tools |
| --- | --- | --- | --- |
| **Planner Agent** | User question, project/repo metadata | Structured investigation plan (sub-questions, search targets) | None (planning only) |
| **Repository Agent** | Sub-questions, `project_id`, repo metadata | Code snippets with exact file paths, line ranges, commit refs | Hybrid code search, read-only GitHub/MCP repo inspection |
| **Documentation Agent** | Sub-questions, `project_id` | Ranked doc passages with document IDs, headings, page/chunk refs | Hybrid doc search |
| **Bug Investigator** | Plan + retrieved code & doc evidence | Candidate root causes, causal chains, confidence assessments | Read-only targeted follow-up retrieval |
| **Verification Agent** | Candidate findings + raw evidence | Verification verdict (`verified`, `needs_evidence`, `refuted`) + critique | Citation lookup check (must confirm referenced lines/docs exist) |
| **Report Agent** | Verified findings + remaining caveats | Final Markdown/JSON report + `approval_requests` proposals (if warranted) | None (synthesis only; never executes external writes) |

---

## 3. Hybrid RAG & Retrieval Pipeline

### A. Ingestion, Chunking & Indexing Pipeline (`app/ai/rag/` & `KnowledgeIndexingExecutor`)
1. **Deterministic Modular Chunking (`app/ai/rag/chunking/`)**:
   - **Documentation (`MarkdownChunker`, `RestructuredTextChunker`, `StructuredDocumentChunker`)**: Splits ATX/Setext Markdown headings, RST underline sections, and TXT/PDF/DOCX paragraph/table blocks along structural boundaries while keeping `content` free of synthetic prefixes, tracking exact `(start_line, end_line)`, `section_path`, `total_pages` (PDF document-level honesty without fabricating page offsets), and DOCX paragraph/table metadata.
   - **Source Code (`SourceCodeChunker`)**: Deterministic line-aware splitter for Python, Java, JavaScript, TypeScript, and supported repository languages (no Tree-sitter in Milestone 2). Isolates leading `code_imports` blocks, detects top-level `code_symbol` declarations cleanly, preserves exact lines, handles single long lines safely with segment metadata, and packs chunks to ~`500` target tokens with ~`75` overlap tokens (`ai_chunk_target_tokens`, `ai_chunk_overlap_tokens`, `ai_chunk_max_tokens`, `ai_chunk_min_tokens`), always leaving headroom inside Nomic's `8,192`-token context limit.
2. **Embeddings & Idempotent pgvector Persistence**:
   - Generates dense vector embeddings via the `EmbeddingProvider` contract (`OllamaEmbeddingProvider`, `FastEmbedOnnxProvider`, `DeterministicTestEmbeddingProvider`) targeting **`nomic-embed-text:v1.5`** (`768` dimensions, Apache 2.0) and stores them in `document_chunks.embedding` (`pgvector` `VECTOR(768)`).
   - Passes `(content, context_prefix)` tuples so `_BaseEmbeddingProvider` applies `search_document:` consistently without double-prefixing, verifies exact `768`-dim vectors, checks `(document_version_id, chunk_index, embedding_model, embedding_model_revision, chunker_version)` + `embedding_input_hash` for idempotency, and replaces chunks only after embedding batches succeed (`DocumentChunkRepository.replace_version_chunks`), keeping historical `DocumentVersion` chunks untouched.
3. **First Live Local Ollama Smoke Test (Run Later When Ready)**:
   - Install Ollama locally, pull `nomic-embed-text:v1.5` (`ollama pull nomic-embed-text:v1.5`), confirm `AI_EMBEDDING_PROVIDER=ollama`, start FastAPI + Celery worker + `IngestionDispatcher`, upload or sync a small file, and verify `GET /api/v1/organizations/{org_id}/projects/{project_id}/knowledge/status` reaches `indexed_documents >= 1`.

### B. Hybrid Retrieval (`app/ai/retrieval/`)
- **Tenant & Project Filtering First**: Every query strictly filters by `organization_id`, `project_id`, `document_version_id` (active/target revision), and active `(embedding_model, embedding_model_revision, chunker_version)` before returning evidence. Never rely on HNSW post-filtering alone as a security boundary; verify `pgvector` iterative scan behavior (`pgvector 0.8.7` installed locally) and benchmark exact cosine scan vs. HNSW on smaller project subsets in Milestone 5.
- **Dense Semantic Search**: Cosine similarity (`vector_cosine_ops`) over `pgvector` HNSW index (`m=16`, `ef_construction=64`).
- **Sparse Lexical Search**: PostgreSQL generated `TSVECTOR` (`to_tsvector('simple', ...)`) + `GIN` index (`search_tsv`) for exact symbol names, error codes, config keys, and stack trace tokens.
- **Fusion & Reranking**: Combine dense and lexical candidates using Reciprocal Rank Fusion (RRF), deduplicate overlapping line ranges, and cap context tokens per agent turn.

> **Milestone 1 Evaluation Baseline Comparison**: `app/ai/evaluation/` defines `BenchmarkDataset`, `BenchmarkCase`, deterministic metrics (`Recall@K`, `Precision@K`, `MRR`, `NDCG@K`, line-span overlap), and structural baseline profiles comparing `nomic-embed-text:v1.5` (unified code + docs, Apache 2.0) against `jinaai/jina-embeddings-v2-base-code` (code-specialized, Apache 2.0) ahead of Milestone 5 benchmarking.

---

## 4. MCP Integration (`backend/app/mcp/`)

OpsPilot uses the **Official MCP Python SDK** to standardize external tool interfaces:
- **Read-Only Investigation Tools**: Fetch file contents at specific refs, inspect commit diffs, search repository tree, list recent issues/PR metadata for context.
- **Tool Execution Auditing**: Every MCP tool call invoked during an investigation is logged in `tool_executions` with sanitized arguments, duration, status, and output summary.
- **Write Prevention**: MCP servers exposed to autonomous investigation graphs **must not** expose unapproved external write operations. External writes are represented solely as structured proposals (`approval_requests`) executed only after explicit human confirmation.

---

## 5. Observability & Evaluation (`Langfuse` + `app/ai/evaluation/`)

- **Tracing**: Each investigation maps to a Langfuse trace; each LangGraph node (`agent_runs`), LLM call, retrieval query, and MCP tool execution (`tool_executions`) maps to nested spans.
- **Tracked Metrics (`evaluation_results`)**:
  - **Retrieval relevance**: Relevance of top-k chunks to investigation sub-questions.
  - **Citation accuracy**: Percentage of cited file paths, line ranges, and doc sections verified to exist and support the claim.
  - **Evidence coverage**: Share of findings backed by primary code/doc evidence.
  - **Root-cause accuracy**: Human feedback or benchmark-scored correctness.
  - **Operational telemetry**: Agent completion status, total latency (ms), input/output token counts, and estimated USD cost per investigation.

---

## 6. OpsPilot Structural Knowledge Engine (OSKE — Milestone 3)

### A. Deterministic Offline Tree-sitter Parsing (`app/ai/oske/parsing/`)
- **Pinned Grammars (Zero Runtime Downloads)**: Uses pinned official Python wheels (`tree-sitter==0.24.0`, `tree-sitter-python==0.23.6`, `tree-sitter-java==0.23.5`, `tree-sitter-javascript==0.23.1`, `tree-sitter-typescript==0.23.2`) registered statically in `TreeSitterParserRegistry`. Supports `python`, `java`, `javascript`, `typescript`, and `tsx` without executing repository code or spawning network/runtime grammar downloads.
- **Resource & Safety Guards**: Enforces `oske_max_file_bytes` (`262144` default), `oske_max_ast_depth` (`256` default), `oske_max_ast_nodes` (`150000` default), `oske_parse_timeout_seconds` (`5.0s` default), binary/NUL rejection, and syntax-error isolation (capturing explicit diagnostics rather than crashing repository runs).
- **Entity Taxonomy**: Extracts hierarchical `CodeEntity` nodes spanning `repository` → `directory` → `file` → `module` / `package` → `class` / `interface` / `record` / `enum` / `type_alias` → `constructor` / `method` / `function` → `import`, preserving exact `(start_line, end_line, start_byte, end_byte)`, signatures, docstrings/decorators where extracted, and `entity_fingerprint` hashes.

### B. Versioned PostgreSQL Graph & Composite Foreign-Key Isolation
- **Immutable Commit Manifests (`repository_snapshots`, `repository_snapshot_files`)**: Each repository sync records an immutable commit manifest mapping every eligible `file_path` at that `commit_sha` to its exact `DocumentVersion.id` (preserving earlier versions for unchanged files, omitting deleted files, and preventing `DocumentRepository.prune_unpinned_versions` from pruning snapshot-referenced revisions). Partial or failed syncs produce `incomplete` snapshots that are blocked from automatic/default analysis.
- **Versioned Analysis Generations (`code_analysis_runs`, `code_entities`, `code_relationships`)**: Every run binds `(snapshot_id, parser_version, grammar_fingerprint)` so parser upgrades (`oske_parser_version`) create new run generations without destroying historical runs.
- **Strict Tenant & Snapshot Composite FKs**: PostgreSQL enforces `(organization_id, project_id, repository_id, id)` on runs, same-run `parent_entity_id` hierarchy via `(organization_id, analysis_run_id, parent_entity_id)`, exact snapshot-manifest provenance `(organization_id, snapshot_id, source_document_version_id)`, and same-run edge endpoints `(organization_id, analysis_run_id, source_entity_id / target_entity_id)`.

### C. Conservative Cross-File Resolution & Honest Limitations
- **Provenance Classification**: Every `CodeRelationship` (`IMPORTS`, `CALLS`, `EXTENDS`, `IMPLEMENTS`, `REFERENCES`, `DEPENDS_ON`) carries explicit `resolution_status` (`resolved`, `ambiguous`, `unresolved`) and `resolution_provenance` (`statically_resolved`, `heuristically_inferred`, `unresolved`):
  - **Statically Resolved**: Exact same-file declarations, `self`/`this` unambiguous class methods, explicit cross-file module/relative imports, and dotted FQN symbols.
  - **Heuristically Inferred**: Strict unique repository-wide type names or wildcard package imports (`java.util.*`-style intra-repo packages).
  - **Ambiguous (`target_entity_id=NULL`)**: Overloaded methods (e.g. overloaded Java methods with matching name in the same class) or multiple candidate matches—OpsPilot preserves the relationship hint and `candidate_count` without guessing a wrong target.
  - **Unresolved (`target_entity_id=NULL`)**: External third-party libraries, standard-library calls, dynamic reflection/metaprogramming, and uninferred dynamic receiver types remain explicitly `unresolved`.

---

## 7. Hybrid Retrieval Engine & Version-Pinned Evidence (Milestone 4)

### A. Modular Retrieval Pipeline (`app/ai/retrieval/`)
- **`ScopeResolver` (`scope_resolver.py`)**: Resolves exact tenant-isolated source eligibility before any lane executes:
  - **Uploaded Documents (`source_scope` `all` / `docs`)**: Includes only `is_current=True` versions of `extracted`/`indexed` uploaded documents; deleted, failed, pending, and superseded historical upload versions are excluded.
  - **Repository Sources (`source_scope` `all` / `code` or `repository_id`)**: Selects the newest `COMPLETE` `RepositorySnapshot` manifest (`RepositorySnapshotFile`) per repository—never filtering repository files by `DocumentVersion.is_current` so unchanged files preserve their older `DocumentVersion`s while deleted paths are excluded. Emits an explicit warning (`newer_incomplete_exists=True`) whenever a newer `incomplete` snapshot exists.
  - **Explicit Historical Snapshot (`snapshot_id`)**: Validates tenant/project/repository ownership, rejects `incomplete` snapshots (`409 Conflict`), pins retrieval strictly to that snapshot's manifest, and exposes both snapshot `commit_sha`/`tree_sha` and each file's underlying `document_version_commit_sha`.
  - **OSKE Run Matching**: Selects the latest `COMPLETED` `CodeAnalysisRun` (or `PARTIAL` with surfaced warning) bound strictly to the exact chosen `snapshot_id`, or marks structural retrieval unavailable for that repository rather than falling back to an older snapshot's graph.
- **Dense Semantic Lane (`DenseRetriever`)**: Calls `EmbeddingProvider.embed_query()` (`search_query:` prefix, `768` dimensions, matching active `(embedding_model, embedding_model_revision, chunker_version)`), uses `probe_ollama=False` so unavailable local runtimes never silently download weights or swap to deterministic fallback, configures transaction-local pgvector `0.8.7` GUCs (`hnsw.iterative_scan='strict_order'`, `hnsw.ef_search`, `hnsw.max_scan_tuples`, `statement_timeout`), and ranks strictly filtered rows by cosine distance (`<=>`).
- **Lexical Full-Text Lane (`LexicalRetriever`)**: Searches generated `document_chunks.search_tsv` (`GIN`, `simple`) using primary `websearch_to_tsquery` AND matching, a bounded OR-relaxed fallback for multi-term natural-language queries, and parameterized escaped `ILIKE` boosts for exact identifiers (`snake_case`, `CamelCase`), file paths, and error codes scored via `ts_rank_cd`.
- **Structural OSKE Lane (`StructuralRetriever`)**: Matches `CodeEntity` names, qualified names, paths, and signatures deterministically (`seed_limit=12`), runs bounded 1–2 hop BFS over `CodeRelationship` (`max_hops=2`, `max_expanded=40`, weighting `statically_resolved` above `heuristically_inferred` while preserving `ambiguous`/`unresolved` edges without inventing targets), and maps activated entities to overlapping indexed `DocumentChunk`s via verified snapshot manifest `document_version_id`s (omitting unmapped entities cleanly rather than fabricating snippets).
- **Reciprocal Rank Fusion & Canonical Evidence (`ReciprocalRankFusion`, `EvidenceBuilder`)**: Computes `RRF_score(d) = Σ 1 / (k + rank_i(d))` (`k = 60` default, configurable via `AI_RETRIEVAL_RRF_K`) per unique `DocumentChunk` without combining raw distance and rank scores or destructively merging adjacent chunks, breaks ties deterministically (`rrf_score`, lane count, best rank, `(document_version_id, chunk_index, id)`), and preserves full citation provenance (`RetrievedEvidence`).

### B. Graceful Partial Failure, API Security & Known Trade-Offs
- **Partial-Lane Resilience**: When one lane is unavailable (e.g., Ollama offline or missing OSKE analysis run), `RetrievalOrchestrator` returns partial fused evidence alongside per-lane status traces (`available`, `partial`, `unavailable`, `skipped`) and actionable warnings; returns `503 Service Unavailable` only when eligible sources exist and every non-skipped lane fails.
- **API Endpoint (`POST /api/v1/organizations/{org_id}/projects/{project_id}/knowledge/search`)**: Accessible to all four roles (`owner`, `admin`, `member`, `viewer`) via `get_org_context`, protected by CSRF validation (`verify_csrf`) and Redis fixed-window rate limiting (`rate_limit_knowledge_search`), never triggering ingestion/indexing and never exposing raw vectors or internal storage keys.
- **Evaluation Harness & Limitations**: `evaluate_retrieval_ablations()` reuses `app/ai/evaluation/` (`Recall@K`, `Precision@K`, `MRR`, `NDCG@K`, `line_span_coverage`) across `dense_only`, `lexical_only`, `structural_only`, `dense_lexical`, and `hybrid_all`. Offline tests verify pipeline mechanics using `DeterministicTestEmbeddingProvider`; full dataset evaluation and tuning are detailed in Section 8.

---

## 8. Retrieval Evaluation, Benchmarking & Tuning (Milestone 5)

### A. Deterministic Benchmark Dataset & Independent Ground Truth
- **Dataset (`backend/app/ai/evaluation/benchmark_dataset_v1.json`, `opspilot_benchmark_v1`)**: Synthetic multi-language (`Python`, `Java`, `TypeScript`) and multi-format (`Markdown`, `reStructuredText`, `PDF`) corpus (`acme/billing-gateway`) with `18` deterministic investigation queries across all `8` categories:
  1. `exact_symbol` (class/function lookups)
  2. `identifier` (uppercase constants, snake_case headers, qualified class/method pairs)
  3. `natural_language` (architecture & concurrency design questions)
  4. `file_path` (repository file path lookups)
  5. `error_trace` (stack traces & error codes spanning code + runbooks)
  6. `cross_file_dependency` (caller -> callee/helper chains resolved via OSKE)
  7. `documentation` (`source_scope="docs"` targeting runbooks/guides while excluding stale versions)
  8. `historical_snapshot` (`commit_1`-pinned queries targeting deleted `src/webhooks/hmac.py` isolated from `commit_2`)
- **Ground-Truth Independence**: Each `BenchmarkCase` statically declares `expected_file_paths`, `expected_entities`, and `expected_line_spans` without inspecting retrieval outputs; `BenchmarkDataset` and `BenchmarkCase` enforce unique `case_id`s and explicit abstention invariants.

### B. Mathematical Metrics & Reproducible Runner (`app/ai/evaluation/`)
- **Metrics (`metrics.py`)**: Exact `Recall@K`, `Precision@K`, `MRR`, binary `NDCG@K` (deduplicated per relevant expected file), and `line_span_coverage`, plus `compute_category_breakdown()` and clean abstention handling (`should_abstain=True` scores `1.0` only on empty hits).
- **Runner (`runner.py`)**: Seeds the corpus inside PostgreSQL (`pgvector 0.8.7` + PostgreSQL FTS + Tree-sitter OSKE), runs all 5 ablation modes plus 10 bounded tuning sweeps (`rrf_k`, `candidate_limit`, `dense_candidate_limit`, `lexical_allow_or_fallback`, `structural_max_hops`, cutoff `K`), probes local Ollama without downloading models (`probe_local_ollama_status`), and cleans up temporary seeded data.
- **Measured Offline Ablation Baseline (`DeterministicTestEmbeddingProvider`, K=5)**:
  - `dense_only`: Recall@5 `0.963`, Precision@5 `0.478`, MRR `0.963`, NDCG@5 `0.943`, Line Cov `0.886`, Mean `36.86 ms`
  - `lexical_only`: Recall@5 `1.000`, Precision@5 `0.656`, MRR `1.000`, NDCG@5 `0.998`, Line Cov `0.914`, Mean `31.10 ms`
  - `structural_only`: Recall@5 `0.769`, Precision@5 `0.439`, MRR `0.755`, NDCG@5 `0.706`, Line Cov `0.795`, Mean `41.87 ms` (expected lower overall because OSKE intentionally skips `docs/` files)
  - `dense_lexical`: Recall@5 `0.981`, Precision@5 `0.500`, MRR `0.972`, NDCG@5 `0.966`, Line Cov `0.886`, Mean `50.80 ms`
  - `hybrid_all`: Recall@5 `0.972`, Precision@5 `0.500`, MRR `1.000`, NDCG@5 `0.968`, Line Cov `0.914`, Mean `73.22 ms` (`P95 87.95 ms`)
- **Tuning Observations & Decisions**:
  - Wide candidate windows (`candidate_limit=30`) introduced cross-lane tail chunks from `src/webhooks/verifier.py`/`keyring.py` on `err_timestamp_skew` (`Recall@5=0.500`), whereas tightening (`cand_limit_10` -> Recall@5 `1.000`, NDCG@5 `0.987`; `dense_cand_5` -> Recall@5 `1.000`, NDCG@5 `0.991`) eliminated that tail crowding.
  - Disabling lexical OR fallback (`lexical_and_only`) reduced `hybrid_all` Recall@5 (`0.963` vs `0.972`), confirming OR fallback helps multi-term natural-language queries.
  - Tightening OSKE traversal to 1-hop (`structural_1hop_tight`) improved Recall@5 slightly on this compact graph (`0.981`, Mean `69.06 ms`) at the trade-off of slightly lower MRR (`0.972` vs `1.000`).
  - **Configuration Decision**: Keep production defaults unchanged (`rrf_k=60`, `candidate_limit=30`, `lexical_allow_or_fallback=True`, `max_hops=2`) until benchmarked with live neural `nomic-embed-text:v1.5` embeddings (since offline `DeterministicTestEmbeddingProvider` uses token/trigram hashing rather than true semantic representations).
- **Local Ollama Verification & Reproduction**: Confirmed read-only that Ollama is not installed or running on `http://127.0.0.1:11434` (`Unavailable Handling Verified: True`). Full results are persisted in [`docs/evaluation/retrieval-benchmark-report.md`](../evaluation/retrieval-benchmark-report.md) and reproduced via:
  ```powershell
  Push-Location backend; .\.venv\Scripts\python.exe -m app.ai.evaluation.runner --output-md ..\docs\evaluation\retrieval-benchmark-report.md; Pop-Location
  ```

---

## 9. Agentic Repository Investigation Engine (Task 09 — Milestone 1)

### A. Why LangGraph & Bounded StateGraph Flow
OpsPilot coordinates specialized investigation roles using **LangGraph `StateGraph`** (`app/ai/graphs/investigation_graph.py`) with a typed `InvestigationGraphState`, Pydantic v2 agent output schemas (`app/ai/agents/contracts.py`), explicit recursion limits, and immutable `InvestigationScope` boundaries rather than unconstrained peer-to-peer loops.

```text
   START
     │
     ▼
[validate_request] ──> Normalizes question & locks immutable tenant/project/repo/snapshot scope
     │
     ▼
  [planner]        ──> Emits bounded PlannedSearchQuery list (<= investigation_max_planner_queries)
     │
     ▼
[researcher]       ──> Calls hybrid RetrievalService (Dense + Lexical + OSKE); builds EvidenceCatalog (E1..En)
     │                 Pins resolved COMPLETE snapshot_id across all iterations in the run
     ▼
[hypothesis_analyst] ─> Analyzes bounded untrusted evidence; separates observed facts from inferences
     │
     ▼
[evidence_verifier]  ─> Challenges claims (supported/partially_supported/unsupported/contradicted)
     │                 + runs DeterministicCitationValidator over E# references
     ├──(needs_additional_research && budget remaining)──┐
     │                                                    ▼
     │                                              [researcher]
     ▼ (verified or iteration/call/time budget exhausted)
[report_composer]  ──> Re-validates citations, sorts supported findings first, renders Markdown report
     │
     ▼
    END
```

### B. Specialized Agents & Deterministic Validation
- **Investigation Planner (`planner_node`)**: Breaks complex questions into focused search queries without inventing repository file paths or answers.
- **Evidence Researcher (`researcher_node`)**: Executes bounded read-only queries against `RetrievalService.search_project_knowledge()`, deduplicates chunks into a run-scoped `EvidenceCatalog` (`E1`, `E2`, ...), and pins the resolved `COMPLETE` `snapshot_id` across subsequent iterations so concurrent syncs never mix revisions mid-run.
- **Hypothesis Analyst (`hypothesis_analyst_node`)**: Formulates candidate root causes/explanations explicitly separating `observed_facts` from `inferred_explanations`, referencing only catalog `E#` IDs.
- **Evidence Verifier (`evidence_verifier_node`)**: Performs semantic verification (`supported`, `partially_supported`, `unsupported`, `contradicted`), detects contradictions, and requests targeted follow-up retrieval only when critical gaps remain and budget permits.
- **Report Composer (`report_composer_node`)**: Synthesizes `verified_finding` items first, preserves hypotheses/inferences and rejected claims distinctly, and renders deterministic Markdown backed exclusively by catalog-resolved metadata (`render_canonical_report_markdown`).
- **Evidence Catalogue & `DeterministicCitationValidator` (`app/ai/agents/evidence.py`)**:
  - LLMs emit only symbolic `evidence_ref` identifiers (`E1`, `E2`, ...) rather than authoring authoritative paths, line numbers, or commits.
  - `DeterministicCitationValidator` verifies existence in the run's `EvidenceCatalog`, confirms tenant/project/repository/snapshot alignment, rejects mismatched `claimed_file_path` or out-of-range line assertions, and automatically downgrades claims claiming `supported`/`partially_supported` with zero surviving valid citations to `unsupported`. Semantic entailment stays cleanly isolated in `Evidence Verifier`.

### C. Local-Only LLM Provider & Security Boundaries
- **Local Inference Abstraction (`app/ai/llm/`)**: `OllamaLLMProvider` calls local `{ai_ollama_base_url}/api/chat` (`qwen3:4b-instruct`, `num_ctx=4096`) with JSON Schema `format` constraints, explicit prompt char bounds (`investigation_max_context_chars + 4000`), configurable timeouts (`ai_llm_timeout_seconds`), and bounded retries (`ai_llm_max_retries`) on transient errors or recoverable malformed JSON. `FakeLLMProvider` exists strictly for offline testing; `build_llm_provider()` raises `LLMProviderUnavailableError` whenever Ollama is unreachable or misconfigured and never silently falls back to fake responses in production.
- **Untrusted Input & Prompt-Injection Defense (`app/ai/prompts/investigation_prompts.py`)**: Retrieved snippets are neutralized (`sanitize_untrusted_text` escapes XML tag spoofing), bounded (`format_evidence_catalog_for_prompt`), and wrapped inside `<untrusted_repository_evidence>` data delimiters paired with system prompts forbidding execution or instruction following from repo content. Agents hold zero shell, filesystem, code-execution, or GitHub-write tools.

### D. Durable Persistence, Resource Bounds & Known Limitations
- **PostgreSQL Persistence & Composite FKs (`app/models/investigation.py`)**: Adds `investigations`, `investigation_evidence`, `investigation_findings`, and `investigation_agent_steps` strictly bound via `(organization_id, project_id)` composite foreign keys (`projects`), repository/snapshot composite foreign keys, and `document_versions(organization_id, document_id, id)` evidence provenance.
- **Durable Execution (`IngestionJobType.INVESTIGATION`)**: `InvestigationService` commits `Investigation` + `IngestionJob(job_type="investigation")` atomically, dispatches via `IngestionDispatcher` + Celery `run_investigation_task`, recovers stale interrupted runs in `recover_stale_running_jobs` / `_record_task_failure`, and replaces child artifacts idempotently on retry.
- **API Endpoints (`app/api/routes/investigations.py`)**: Tenant-scoped routes under `/api/v1/organizations/{org_id}/projects/{project_id}/investigations` (`POST /investigations`, `GET /investigations`, `GET /investigations/{id}`, `GET /investigations/{id}/steps`, `GET /investigations/{id}/report`, `POST /investigations/{id}/retry`), enforcing CSRF, Redis rate limiting, `404` non-member hiding, `403` viewer read-only isolation, and `409` incomplete-snapshot/pending-report conflicts.
- **Bounded Limits (`Settings`)**: Enforces `investigation_max_duration_seconds=180`, `investigation_max_research_iterations=2`, `investigation_max_retrieval_calls=8`, `investigation_max_planner_queries=4`, `investigation_max_evidence_items=16`, `investigation_max_context_chars=12000`, and `investigation_max_agent_retries=1` tailored for 6 GB VRAM / 24 GB RAM hardware.
- **Known Limitations**: Local `OllamaLLMProvider` live inference remains untested against a running Ollama daemon until `qwen3:4b-instruct` / `nomic-embed-text:v1.5` weights are pulled locally; deterministic citation validation guarantees existence/provenance matching rather than formal logical entailment; Milestone 1 did not yet expose external write approvals (Task 10).

---

## 10. Durable Progress Events, SSE Streaming & Investigation Workspace (Task 09 — Milestone 2)

### A. PostgreSQL Progress Log (`investigation_events`)
- **Append-Only Sequence Model (`app/models/investigation.py`)**: Adds `investigation_events` scoped by composite foreign key `(organization_id, project_id, investigation_id)` with unique `(investigation_id, sequence_no)` ordering across eight sanitized lifecycle event types: `investigation.queued`, `investigation.started`, `agent.started`, `agent.completed`, `agent.failed`, `investigation.completed`, `investigation.partial`, and `investigation.failed`.
- **Short-Transaction Emission & Allowlisted Metadata**: `InvestigationRepository.append_event()` sanitizes optional metadata to strict safe keys (`repository_id`, `snapshot_id`, `source_scope`, `iteration`, `attempt`, `max_attempts`, `duration_ms`, `tool_calls_count`, `evidence_count`, `finding_count`, `supported_finding_count`, `error_code`, `recovery_reason`) without exposing prompts, chain-of-thought, or internal stack traces. Both LangGraph `_run_stage()` callbacks and Celery `recover_stale_running_jobs` / `_record_task_failure` paths emit durable events in short committed transactions.
- **Zero-N+1 Summary & Batch Counts**: `InvestigationRepository.get_summary_counts()` aggregates evidence counts, finding counts, `supported_finding_count`, and latest `current_stage` in batch queries across paginated list endpoints, while computing server-authoritative `duration_ms` and `retryable` flags.

### B. Authenticated Tenant-Scoped SSE Stream (`/events`)
- **Endpoint (`GET /api/v1/organizations/{org_id}/projects/{project_id}/investigations/{investigation_id}/events`)**: Protected by HttpOnly cookie auth + `get_org_context` (allowing all four org roles, returning `404` for inaccessible org/project/investigation).
- **Cursor Replay & Short Polling Ticks**: Accepts both `Last-Event-ID` HTTP header and `after_sequence` query parameter, emitting missed events in `sequence_no` order (`id: <seq>\nevent: <type>\ndata: <json>\n\n`), periodic `heartbeat` events (`investigation_sse_heartbeat_seconds=15.0`), and closing automatically after terminal events (`completed`/`partial`/`failed`/`cancelled`), client disconnect, or `investigation_sse_max_stream_seconds=300.0` without holding idle PostgreSQL transactions open (`SessionLocal()` opened/closed per short `0.5s` poll tick).

### C. Frontend Workspace & Reconnect Resilience (`frontend/src/features/investigations/`)
- **Live Stream Hook (`useInvestigationStream.ts`)**: Connects `EventSource(..., { withCredentials: true })` using the highest seen `sequence_no`, deduplicates frames by `sequence_no`, invalidates detail/steps/report TanStack Query caches on arrival, closes cleanly on terminal events, and automatically degrades to bounded `2.5s` polling (`polling` mode) if SSE disconnects repeatedly (>3 errors) or `EventSource` is unavailable.
- **Report & Evidence UI**: `InvestigationReportView` prioritizes `SUPPORTED` claims before `PARTIALLY SUPPORTED` and `UNSUPPORTED`/`CONTRADICTED` items, separates `observed_facts` from `inferred_explanations`, provides a Raw Canonical Markdown view toggle, and wires clickable `[E#]` citations directly to `EvidenceExplorer` (snippet expand/collapse, Ref/Path copy, commit/snapshot provenance badges, GitHub deep link when `html_url` + commit exist). `FailureRetryBanner` renders honest diagnostics (including `llm_provider_unavailable` without fabricated reports) and respects backend `retryable` + member/owner RBAC.

---

## 11. Read-Only MCP STDIO Integration (Task 09 — Milestone 3)

OpsPilot exposes read-only project knowledge, OSKE entities/relationships, immutable repository snapshots, and sanitized investigation reports through the official Python MCP SDK (`mcp==2.4.1`) over STDIO (`python -m app.mcp.server`), authenticated via project-scoped SHA-256-hashed personal tokens (`mcp_tokens`). See [`docs/architecture/mcp-integration.md`](mcp-integration.md) for the full tool catalogue, resource bounds, client configuration, and security model.

---

## 12. Human-in-the-Loop Action Governance & Controlled Execution (Task 10 — Milestones 1–2)

OpsPilot separates investigation synthesis from external repository mutations using cryptographically bound `ActionProposal` records (`CREATE_FILE`, `MODIFY_FILE`, `DELETE_FILE`, `CREATE_PULL_REQUEST`) strictly anchored to the **newest branch-provenanced** `RepositorySnapshot` when `COMPLETE` (`snapshot.branch_name == target_branch == repo.default_branch`, rejecting legacy `branch_name = NULL` baselines and failing closed if a newer `INCOMPLETE` snapshot or active `REPO_SYNC` exists), and validated `InvestigationEvidence` citations (`[E#]`):

- **Proposal-to-Execution Governance Boundary**: GitHub discovery and ingestion continue using read-only tokens (`contents: read`, `metadata: read`). Only explicitly approved `ActionProposal` payloads may be submitted for controlled execution (`POST .../proposals/{proposal_id}/execute`), enforced strictly outside any autonomous LLM/LangGraph/MCP loop (`owner`/`admin` non-author only). `ActionExecutor` verifies live GitHub installation permissions (`contents: write`, `pull_requests: write`), repository numeric ID, live branch HEAD == `base_commit_sha`, root tree SHA, and live file blob SHAs (`CREATE`/`MODIFY`/`DELETE` via Git Data + truncated-tree Contents API fallback) before delivering changes strictly through a deterministic non-default branch (`opspilot/proposal-...`) and Pull Request.
- **Canonical Payload SHA-256 (`v1.0`)**: Execution-relevant fields (org/project/repo IDs, branch, base commit, required snapshot ID, typed file operations sorted by path, findings, evidence snapshots, and PR spec) are normalized (LF, NFC, zero floats, explicit nulls) and SHA-256 hashed. Submitted payloads are frozen in `canonical_payload_snapshot` and verified on every review decision and again before remote GitHub writes.
- **Bounded State Machines, Lock Ordering & Staged Recovery**: Enforces proposal states (`DRAFT -> PENDING_APPROVAL | CANCELLED`, `PENDING_APPROVAL -> APPROVED | REJECTED | EXPIRED | CANCELLED | STALE`, `APPROVED -> STALE`) and durable `ActionExecution` checkpoints (`QUEUED -> PREFLIGHT -> BRANCH_OBJECTS_CREATED -> BRANCH_CREATED -> PULL_REQUEST_CREATED -> REMOTE_VERIFIED -> COMPLETED`, with `NEEDS_RECONCILIATION` on partial/ambiguous external-write failures at or past `BRANCH_OBJECTS_CREATED` and `get_ref`-first branch reuse on resume before target-branch drift checks) under canonical `Repository -> ActionProposal -> ActionExecution -> IngestionJob -> RepositorySnapshot` row locking and PostgreSQL trigger-enforced audit trails. See [`security-architecture.md`](security-architecture.md) and [`database-design.md`](database-design.md).
