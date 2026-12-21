# OpsPilot AI & Orchestration Architecture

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

### A. Ingestion & Chunking (`app/ai/rag/`)
1. **Repository Files**:
   - Filter out binaries, lockfiles/vendor directories, and secrets.
   - Use structure-aware chunking (respecting functions, classes, and module boundaries where supported) and store file path, language, symbol hints, start/end line numbers, and commit SHA in chunk metadata.
2. **Uploaded Documentation**:
   - Parse Markdown, plain text, and PDF files.
   - Chunk by headings/sections with overlap while preserving document title, section path, and page/offset metadata.
3. **Embeddings**:
   - Generate dense vector embeddings via the `EmbeddingProvider` contract (`OllamaEmbeddingProvider`, `FastEmbedOnnxProvider`, `DeterministicTestEmbeddingProvider`) targeting **`nomic-embed-text:v1.5`** (`768` dimensions, Apache 2.0) and store in `document_chunks.embedding` (`pgvector` `VECTOR(768)`).
   - Always apply asymmetric task prefixes (`search_document:` with optional `context_prefix` + `content`, and `search_query:` for queries), and track `embedding_model`, `embedding_model_revision`, `chunker_version`, and `embedding_input_hash` per chunk so model/chunker upgrades remain non-destructive and idempotent per `DocumentVersion`.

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
