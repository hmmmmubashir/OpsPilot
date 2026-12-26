# OpsPilot Hybrid Retrieval Benchmark & Tuning Report

- **Generated At**: `2026-12-26T09:07:47.642107+00:00`
- **Dataset**: `opspilot_benchmark_v1` (v`1.0`, `18` queries across `8` categories)
- **Embedding Provider**: `ollama` (`nomic-embed-text:v1.5`, revision `v1.5`)
- **Local Ollama Reachable**: `True` (smoke executed: `True`)

## 1. Ablation Comparison (K=5)

| Mode | Strategy | Recall@5 | Precision@5 | MRR | NDCG@5 | Line Cov | Mean ms | P95 ms |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| `dense_only` | `vector` | 0.981 | 0.500 | 1.000 | 0.981 | 0.886 | 77.62 | 129.13 |
| `lexical_only` | `keyword` | 1.000 | 0.656 | 1.000 | 0.998 | 0.914 | 35.77 | 54.11 |
| `structural_only` | `structural` | 0.769 | 0.439 | 0.755 | 0.706 | 0.795 | 55.44 | 141.06 |
| `dense_lexical` | `hybrid` | 1.000 | 0.522 | 1.000 | 0.994 | 0.914 | 81.95 | 95.24 |
| `hybrid_all` | `hybrid_oske` | 0.972 | 0.511 | 1.000 | 0.970 | 0.914 | 125.87 | 154.51 |

## 2. Per-Category Breakdown (`hybrid_all`, K=5)

| Category | Cases | Recall@5 | Precision@5 | MRR | NDCG@5 | Line Cov | Mean ms |
|---|---:|---:|---:|---:|---:|---:|---:|
| `cross_file_dependency` | 2 | 1.000 | 0.800 | 1.000 | 1.000 | 1.000 | 137.16 |
| `documentation` | 2 | 1.000 | 0.400 | 1.000 | 1.000 | 0.833 | 78.31 |
| `error_trace` | 3 | 0.833 | 0.533 | 1.000 | 0.844 | 0.750 | 138.91 |
| `exact_symbol` | 2 | 1.000 | 0.300 | 1.000 | 1.000 | 1.000 | 112.09 |
| `file_path` | 2 | 1.000 | 0.500 | 1.000 | 1.000 | 0.889 | 142.83 |
| `historical_snapshot` | 1 | 1.000 | 0.600 | 1.000 | 1.000 | 1.000 | 125.83 |
| `identifier` | 3 | 1.000 | 0.400 | 1.000 | 1.000 | 0.939 | 119.22 |
| `natural_language` | 3 | 1.000 | 0.600 | 1.000 | 0.973 | 0.979 | 141.56 |

## 3. Bounded Parameter Tuning Experiments

| Experiment | K | RRF k | Cand | Dense Cand | OR Fallback | Max Hops | Recall@K | MRR | NDCG@K | Mean ms |
|---|---:|---:|---:|---:|---|---:|---:|---:|---:|---:|
| `rrf_k_20` | 5 | 20 | 30 | same | `True` | 2 | 0.972 | 1.000 | 0.970 | 157.45 |
| `rrf_k_60_default` | 5 | 60 | 30 | same | `True` | 2 | 0.972 | 1.000 | 0.970 | 150.21 |
| `rrf_k_100` | 5 | 100 | 30 | same | `True` | 2 | 0.972 | 1.000 | 0.970 | 165.51 |
| `cand_limit_10` | 5 | 60 | 10 | same | `True` | 2 | 1.000 | 1.000 | 0.984 | 145.54 |
| `cand_limit_20` | 5 | 60 | 20 | same | `True` | 2 | 0.972 | 1.000 | 0.970 | 147.94 |
| `dense_cand_5` | 5 | 60 | 30 | 5 | `True` | 2 | 1.000 | 1.000 | 0.984 | 157.20 |
| `lexical_and_only` | 5 | 60 | 30 | same | `False` | 2 | 0.981 | 1.000 | 0.971 | 143.85 |
| `structural_1hop_tight` | 5 | 60 | 30 | same | `True` | 1 | 1.000 | 0.972 | 0.978 | 157.44 |
| `top_k_3` | 3 | 60 | 30 | same | `True` | 2 | 0.972 | 1.000 | 0.970 | 163.95 |
| `top_k_10` | 10 | 60 | 30 | same | `True` | 2 | 1.000 | 1.000 | 0.982 | 158.23 |

## 4. Per-Query Results (`hybrid_all`, K=5)

| Case ID | Category | Recall@5 | MRR | NDCG@5 | Line Cov | Latency ms | Top Retrieved |
|---|---|---:|---:|---:|---:|---:|---|
| `sym_signature_verifier` | `exact_symbol` | 1.000 | 1.000 | 1.000 | 1.000 | 114.61 | `src/webhooks/verifier.py, src/webhooks/dispatcher.py, src/webhooks/dispatcher.py` |
| `sym_compute_backoff` | `exact_symbol` | 1.000 | 1.000 | 1.000 | 1.000 | 109.58 | `src/billing/retry.py, src/billing/gateway.py, src/billing/gateway.py` |
| `id_hmac_tolerance` | `identifier` | 1.000 | 1.000 | 1.000 | 0.917 | 112.48 | `src/webhooks/verifier.py, src/billing/retry.py, src/webhooks/dispatcher.py` |
| `id_replay_guard` | `identifier` | 1.000 | 1.000 | 1.000 | 1.000 | 123.98 | `src/billing/gateway.py, src/billing/gateway.py, docs/deployment-guide.rst` |
| `id_sig_v2_header` | `identifier` | 1.000 | 1.000 | 1.000 | 0.900 | 121.19 | `src/ts/webhookClient.ts, src/webhooks/dispatcher.py, src/webhooks/verifier.py` |
| `nl_key_rotation` | `natural_language` | 1.000 | 1.000 | 1.000 | 1.000 | 128.97 | `src/webhooks/keyring.py, docs/signature-migration-notes.pdf, src/webhooks/verifier.py` |
| `nl_java_backoff_policy` | `natural_language` | 1.000 | 1.000 | 1.000 | 0.938 | 154.51 | `src/java/RetryPolicy.java, src/java/RetryPolicy.java, src/billing/retry.py` |
| `nl_worker_advisory_locks` | `natural_language` | 1.000 | 1.000 | 0.920 | 1.000 | 141.20 | `src/worker/lease.py, src/billing/gateway.py, docs/deployment-guide.rst` |
| `path_dispatcher` | `file_path` | 1.000 | 1.000 | 1.000 | 0.889 | 144.44 | `src/webhooks/dispatcher.py, src/webhooks/dispatcher.py, src/webhooks/verifier.py` |
| `path_java_retry` | `file_path` | 1.000 | 1.000 | 1.000 | 0.889 | 141.23 | `src/java/RetryPolicy.java, src/java/RetryPolicy.java, src/java/RetryPolicy.java` |
| `err_timestamp_skew` | `error_trace` | 0.500 | 1.000 | 0.613 | 1.000 | 148.28 | `src/webhooks/verifier.py, src/webhooks/verifier.py, src/ts/webhookClient.ts` |
| `err_ledger_503` | `error_trace` | 1.000 | 1.000 | 0.920 | 0.250 | 134.34 | `src/billing/retry.py, src/billing/retry.py, docs/incident-runbook.md` |
| `err_advisory_lock_trace` | `error_trace` | 1.000 | 1.000 | 1.000 | 1.000 | 134.11 | `src/worker/lease.py, src/worker/lease.py, docs/deployment-guide.rst` |
| `dep_dispatcher_to_keyring` | `cross_file_dependency` | 1.000 | 1.000 | 1.000 | 1.000 | 136.13 | `src/webhooks/dispatcher.py, src/webhooks/verifier.py, src/webhooks/keyring.py` |
| `dep_gateway_to_backoff` | `cross_file_dependency` | 1.000 | 1.000 | 1.000 | 1.000 | 138.20 | `src/billing/gateway.py, src/billing/retry.py, src/billing/gateway.py` |
| `doc_sla_retry_schedule` | `documentation` | 1.000 | 1.000 | 1.000 | 0.667 | 79.82 | `docs/incident-runbook.md, docs/incident-runbook.md, docs/incident-runbook.md` |
| `doc_advisory_lock_tuning` | `documentation` | 1.000 | 1.000 | 1.000 | 1.000 | 76.81 | `docs/deployment-guide.rst, docs/signature-migration-notes.pdf, docs/incident-runbook.md` |
| `hist_legacy_sha1` | `historical_snapshot` | 1.000 | 1.000 | 1.000 | 1.000 | 125.83 | `src/webhooks/hmac.py, src/webhooks/verifier.py, src/webhooks/verifier.py` |

## 5. Local Ollama Verification

- **Endpoint**: `http://127.0.0.1:11434`
- **Reachable**: `True`
- **Embedding Target**: `nomic-embed-text:v1.5` (installed: `True`)
- **Generation Target**: `qwen3:4b-instruct` (installed: `True`)
- **Unavailable Handling Verified**: `False`
- **Notes**: Live local Ollama embedding smoke check succeeded (v1.5@sha256:0a109f422b47e3a3).

## 6. Known Limitations & Recommendations

- **Limitation**: Live local-model benchmark uses OllamaEmbeddingProvider (nomic-embed-text:v1.5, revision v1.5) on local Ollama.
- **Limitation**: Dense retrieval returns top-K cosine neighbors without a similarity threshold, so ungrounded abstention queries are left to Milestone 6/Task 09 verification.
- **Limitation**: Small 18-query synthetic corpus measures architectural lane behavior and parameter sensitivity cleanly, not large-scale real-world recall variance.
- **Recommendation**: Keep production defaults conservative (RRF k=60, candidate_limit=30, lexical OR-fallback enabled) until re-benchmarked against live `nomic-embed-text:v1.5`; tuning shows `candidate_limit=10` and `dense_candidate_limit=5` eliminate cross-lane tail noise on mixed code+doc error queries (`err_timestamp_skew`, Recall@5 1.000 vs 0.972 baseline).
- **Recommendation**: Keep structural traversal bounded (`max_hops=2`, `seed_limit=12`, `max_expanded=40`, ~42ms structural lane mean) or tighten to 1-hop (`max_hops=1`, `seed_limit=4`) for latency-sensitive interactive queries.
- **Recommendation**: Re-run this exact harness against live `nomic-embed-text:v1.5` once Ollama is installed locally to measure neural semantic recall on paraphrased questions.

## 7. Reproduction Command

```powershell
Push-Location backend; .\.venv\Scripts\python.exe -m app.ai.evaluation.runner --output-md ..\docs\evaluation\retrieval-benchmark-report.md; Pop-Location
```
