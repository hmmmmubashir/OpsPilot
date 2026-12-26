# OpsPilot Local AI Model Runtime Validation Report (Task 11)

- **Validated At**: `2026-12-26`
- **Host Hardware**: Windows 11, AMD Ryzen 7 7435HS (8 cores / 16 threads), `23.69 GiB` system RAM, NVIDIA GeForce RTX 4050 Laptop GPU (`6141 MiB` total VRAM, driver `591.66`, CUDA `13.1`)
- **Runtime**: `Ollama 0.40.26` (`Ollama.Ollama` via WinGet, MIT License, Installer SHA-256 `c9863bd8abebee1edc956b10513ee80e553e8a9e23c23b3b2ba342e9d4ffcd66`, endpoint `http://127.0.0.1:11434`)
- **Zero-Spend Compliance**: 100% local execution; no paid APIs, cloud GPUs, or FastEmbed downloads installed.

> This report records real local-model measurements separately from the offline deterministic baseline in [`retrieval-benchmark-report.md`](retrieval-benchmark-report.md).

---

## 1. Installed Models & Verified Registry Metadata

| Role | Tag | Digest (SHA-256) | Params / Quant | Architecture | Size (bytes) | License | Context Metadata |
|---|---|---|---|---|---:|---|---|
| **Embedding** | `nomic-embed-text:v1.5` | `0a109f422b47e3a30ba2b10eca18548e944e8a23073ee3f3e947efcf3c45e59f` | `137M` (`F16`) | `nomic-bert` (`768`-dim) | `274,302,450` (~`274 MB`) | Apache 2.0 | `serving_context_length = 2048` (`ggml` caps at `2048` tokens even when `num_ctx: 8192` is passed) |
| **Generation** | `qwen3:4b-instruct` | `0edcdef34593eac1aa2be9c7d06c432dcf81945adca5eca2f27662c18f168ba0` | `4.0B` (`Q4_K_M`) | `qwen3` (36 layers, 32Q/8KV GQA) | `2,497,293,803` (~`2.5 GB`) | Apache 2.0 | `qwen3.context_length = 262144` (configured `AI_LLM_CONTEXT_WINDOW=4096`); capabilities `tools`, `thinking`, `completion` |

---

## 2. Live Embedding Validation (`nomic-embed-text:v1.5`)

- **Vector Shape & Repeatability**: Verified `768` finite float dimensions; repeated identical `embed_query` calls produced cosine similarity `1.000000`.
- **Asymmetric Task Prefixes**: Verified `search_query:` vs `search_document:` on identical input `"verify webhook signature"` produced distinct embeddings (`cosine = 0.905926`).
- **Semantic Discrimination**: Matching webhook code vs unrelated SQL migration yielded cosine `0.745229` vs `0.435148` (`+0.310` separation).
- **Throughput & Batching (`batch_size=1, 8, 16`)**:
  - Cold Windows CUDA `llama-server` startup observed: `27.16s` on very first daemon launch (exceeded default `30.0s` client timeout under concurrent pull load), `0.76s–1.01s` on subsequent warm starts (`100%` `13/13` layers offloaded to GPU).
  - Measured batch timings: `batch=1`: `84.1 ms`; `batch=8`: `343.4 ms` (steady warm); `batch=16` (via `batch_size=8` chunking): `182.5 ms`; `batch=16` single call: `110.4 ms`.
  - Smoke probe latency inside [`local-nomic-retrieval-benchmark-report.md`](local-nomic-retrieval-benchmark-report.md): `query_latency_ms = 54.74 ms`, `document_latency_ms = 35.03 ms`.
- **Non-Truncation Enforcement (`truncate: False`)**:
  - `2000` words succeeded (`200`, `768` dims); `2200` and `4500` words rejected explicitly with HTTP `400` (`EmbeddingValidationError: Ollama rejected embedding input without truncation: the input length exceeds the context length`).
  - Passing `options: {"num_ctx": 8192}` did not override GGUF `serving_context_length=2048` in Ollama `0.40.26`. Existing chunk limits (`AI_CHUNK_MAX_TOKENS=1000`) fit comfortably below `2048`.

---

## 3. Live Generation Validation (`qwen3:4b-instruct`, `num_ctx=4096`)

All 4 Pydantic investigation schemas validated cleanly against live Ollama `/api/chat` (`37/37` layers offloaded to RTX 4050 CUDA0):

| Stage / Schema | Duration (ms) | Prompt Tokens | Completion Tokens | Tokens / sec | Retries | Validation |
|---|---:|---:|---:|---:|---:|---|
| Cold first-load schema (`PlannerOutput`) | `6562` (`6578` wall) | `41` | `96` | `14.63` | `0` | Passed |
| Warm `AnalystOutput` | `3312` | `108` | `130` | `39.25` | `0` | Passed |
| Warm `VerifierOutput` | `4343` | `227` | `159` | `36.61` | `0` | Passed |
| Warm `InvestigationReportDraft` | `4844` | `213` | `203` | `41.91` | `0` | Passed |

> **Note on Cold Initialization**: Very first cold runner initialization of `qwen3:4b-instruct` immediately after pull required `86.12s` in `llama-server` startup, triggering 1 retry on a `120s` timeout before succeeding; subsequent loads took `2.52s`. Keeping `AI_LLM_TIMEOUT_SECONDS >= 90–120s` for cold starts or pre-warming avoids spurious first-call timeouts.

- **Context Safety**: `OllamaLLMProvider.generate_structured()` rejects prompts exceeding `max_prompt_tokens` before hitting HTTP `/api/chat`, and `InvestigationAgentSuite` deterministically tightens evidence excerpts (and verifier hypothesis summaries) while preserving system instructions and the user question.

---

## 4. Benchmark Comparison: Deterministic vs. Live `nomic-embed-text:v1.5` (`K=5`)

Dataset: `opspilot_benchmark_v1` (`18` queries across `8` categories, `opspilot_test` PostgreSQL + `pgvector` HNSW). Production retrieval defaults (`RRF k=60`, `candidate_limit=30`, `hnsw.ef_search=64`) were preserved unchanged.

| Mode | Metric | Deterministic Baseline | Live `nomic-embed-text:v1.5` | Delta |
|---|---|---:|---:|---:|
| `dense_only` | Recall@5 | `0.963` | **`0.981`** | `+0.018` |
| `dense_only` | Precision@5 | `0.478` | **`0.500`** | `+0.022` |
| `dense_only` | MRR | `0.963` | **`1.000`** | `+0.037` |
| `dense_only` | NDCG@5 | `0.943` | **`0.981`** | `+0.038` |
| `dense_only` | Mean Latency (ms) | `37.45` | `77.62` | `+40.17 ms` |
| `dense_lexical` | NDCG@5 | `0.977` | **`0.994`** | `+0.017` |
| `dense_lexical` | Precision@5 | `0.511` | **`0.522`** | `+0.011` |
| `hybrid_all` | Recall@5 | `0.972` | `0.972` | `0.000` |
| `hybrid_all` | Precision@5 | `0.500` | **`0.511`** | `+0.011` |
| `hybrid_all` | MRR | `1.000` | `1.000` | `0.000` |
| `hybrid_all` | NDCG@5 | `0.970` | `0.970` | `0.000` |
| `hybrid_all` | Mean Latency (ms) | `75.61` | `125.87` | `+50.26 ms` |

Full 5-ablation, per-category, and parameter-tuning breakdown: [`local-nomic-retrieval-benchmark-report.md`](local-nomic-retrieval-benchmark-report.md).

---

## 5. Complete End-to-End LangGraph Investigation Results (`Nomic` + `Qwen3`)

Synthetic repository (`src/webhooks/keyring.py`, `src/webhooks/verifier.py`, `src/billing/retry.py`) + Markdown runbook (`docs/runbook.md`) ingested, chunked, embedded (`768`-dim `DocumentChunk`), OSKE-parsed, retrieved via hybrid search, and investigated end-to-end:

| Run Label | Outcome | Total Latency (ms) | LLM Calls | Prompt / Completion Tokens | Findings (Supported / Unsupported) | Validated Citations | Warnings / Citation Guard |
|---|---|---:|---:|---:|---|---:|---|
| `pos_timestamp_skew` | `completed` (`100%`) | `43,610` | `4` | `3,354` / `1,570` | `2` supported / `0` unsupported | `3` | `0` warnings |
| `pos_backoff_cap` | `completed` (`100%`) | `53,469` | `4` | `3,565` / `2,151` | `3` supported / `0` unsupported | `5` | `0` warnings |
| `neg_unanswerable_kafka` | `completed` (`100%`) | `52,421` | `4` | `3,733` / `2,225` | **`0` supported** / `3` unsupported | `0` | Validator downgraded 3 zero-citation abstention statements to `unsupported` |

Per-agent latency breakdown across the 3 runs:
- `planner`: `5,250 – 9,172 ms`
- `researcher` (hybrid retrieval): `1,375 – 1,438 ms`
- `hypothesis_analyst`: `6,436 – 11,625 ms`
- `evidence_verifier`: `12,827 – 23,703 ms`
- `report_composer`: `10,421 – 19,219 ms`
- **Investigation Completion Rate**: `3 / 3` (`100%`), **False Supported Rate on Unanswerable Query**: `0%`.

---

## 6. Measured GPU VRAM & System RAM Telemetry

| Phase | Total GPU VRAM Used (`nvidia-smi`) | GPU VRAM Free | `ollama` + `llama-server` RAM Working Set |
|---|---:|---:|---:|
| Idle host before model load | `1467 MiB` | `4454 MiB` | `67 MiB` |
| Active `nomic-embed-text:v1.5` (`13/13` GPU layers) | `1889 MiB` (`+422 MiB`) | `4032 MiB` | `669 MiB` |
| After explicit `keep_alive=0` unload | `1467 MiB` | `4454 MiB` | `95 MiB` |
| Active `qwen3:4b-instruct` (`37/37` GPU layers, `num_ctx=4096`) | `4606 MiB` (`+3139 MiB`) | `1315 MiB` | `977 MiB` |
| Peak alternating E2E (`Nomic` + `Qwen3` loaded during retrieval -> synthesis) | **`5035 MiB`** | `1106 MiB` (min headroom) | **`3430 MiB`** |

**Conclusion**: Sequential model unloading keeps peak VRAM at `4606 MiB` (~`1.3 GiB` safety margin on RTX 4050 `6141 MiB`), whereas co-resident Nomic + Qwen reaches `5035 MiB` VRAM and `3430 MiB` RAM. Conservative settings (`AI_EMBEDDING_CONCURRENCY=1`, `AI_EMBEDDING_BATCH_SIZE=8..16`, `AI_LLM_CONTEXT_WINDOW=4096`) are empirically validated for this hardware; `8192` LLM context was not enabled in production defaults due to narrow `~1.1–1.3 GiB` VRAM headroom.

---

## 7. Verified Defects Discovered & Fixed in Task 11 Milestone 2

1. **Loose Model Family Prefix Matching**: Replaced family-prefix (`startswith(f"{base}:")`) checks in [`OllamaLLMProvider.is_available`](file:///c:/projects/OpsPilot/backend/app/ai/llm/ollama.py) and [`probe_local_ollama_status`](file:///c:/projects/OpsPilot/backend/app/ai/evaluation/runner.py), and checked exact `/api/tags` model membership in [`OllamaEmbeddingProvider.is_available`](file:///c:/projects/OpsPilot/backend/app/ai/rag/embeddings.py) via shared `ollama_model_matches()`.
2. **Mutable Timestamp Revision vs Immutable SHA-256 Digest**: Updated [`OllamaEmbeddingProvider.fetch_model_revision`](file:///c:/projects/OpsPilot/backend/app/ai/rag/embeddings.py) to inspect `/api/tags` immutable SHA-256 `digest` (`v1.5@sha256:0a109f422b47e3a3`) when `/api/show` omits `general.quantization_version`.
3. **Silent CPU Fallback Default**: Disabled implicit `ai_embedding_cpu_fallback_enabled` default in [`config.py`](file:///c:/projects/OpsPilot/backend/app/core/config.py) and [`.env.example`](file:///c:/projects/OpsPilot/.env.example) so Ollama remains strict primary and never silently splits `DocumentChunk.embedding_model` identifiers across `nomic-embed-text:v1.5` and `nomic-ai/nomic-embed-text-v1.5`.
4. **Prompt Overflow Safeguards (`num_ctx=4096`)**: Added conservative pre-flight `max_prompt_tokens` enforcement and `prompt_eval_count` saturation logging in [`OllamaLLMProvider`](file:///c:/projects/OpsPilot/backend/app/ai/llm/ollama.py), plus deterministic evidence/hypothesis context trimming (`_fit_prompt_with_evidence`) in [`InvestigationAgentSuite`](file:///c:/projects/OpsPilot/backend/app/ai/agents/nodes.py) without sending undocumented `/api/chat` flags.
5. **Sequential VRAM Lifecycle Control**: Added optional `keep_alive` support to both Ollama providers without altering existing payload shapes when omitted.
6. **Live Evaluation Reporting Accuracy**: Fixed [`runner.py`](file:///c:/projects/OpsPilot/backend/app/ai/evaluation/runner.py) so `--provider ollama` reports live Ollama provenance instead of deterministic placeholder limitation text.

---

## 8. Remaining Limitations & Recommendations

- **Cold CUDA Initialization Margin**: Cold-loading `nomic-embed-text:v1.5` took `27.16s` (close to `AI_EMBEDDING_TIMEOUT_SECONDS=30.0`) and `qwen3:4b-instruct` first JIT load took `86.12s`. Production setups on Windows laptops may raise `AI_EMBEDDING_TIMEOUT_SECONDS=60.0` / `AI_LLM_TIMEOUT_SECONDS=90.0` in local `.env` if cold starts occur regularly.
- **Ollama Embedding Context Cap**: Ollama `0.40.26` caps `nomic-embed-text:v1.5` at `2048` tokens internally even when `options.num_ctx=8192` is passed (`AI_CHUNK_MAX_TOKENS=1000` avoids this during normal indexing, while raw >2048-token inputs fail explicitly as designed).
- **Scale**: Benchmark validation covered `benchmark_dataset_v1` (18 queries) and 3 synthetic multi-file E2E investigations; larger real-world repository throughput profiling remains future operational observation.
