# OpsPilot Hybrid Retrieval Benchmark & Tuning Report

- **Generated At**: `2026-12-21T18:29:30.569715+00:00`
- **Dataset**: `opspilot_benchmark_v1` (v`1.0`, `18` queries across `8` categories)
- **Embedding Provider**: `deterministic` (`nomic-embed-text:v1.5`, revision `v1.5`)
- **Local Ollama Reachable**: `False` (smoke executed: `False`)

## 1. Ablation Comparison (K=5)

| Mode | Strategy | Recall@5 | Precision@5 | MRR | NDCG@5 | Line Cov | Mean ms | P95 ms |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| `dense_only` | `vector` | 0.963 | 0.478 | 0.963 | 0.943 | 0.886 | 37.45 | 66.88 |
| `lexical_only` | `keyword` | 1.000 | 0.645 | 1.000 | 1.000 | 0.914 | 32.77 | 45.19 |
| `structural_only` | `structural` | 0.769 | 0.439 | 0.755 | 0.706 | 0.795 | 42.19 | 55.66 |
| `dense_lexical` | `hybrid` | 1.000 | 0.511 | 0.972 | 0.977 | 0.914 | 50.75 | 58.46 |
| `hybrid_all` | `hybrid_oske` | 0.972 | 0.500 | 1.000 | 0.970 | 0.914 | 75.61 | 91.02 |

## 2. Per-Category Breakdown (`hybrid_all`, K=5)

| Category | Cases | Recall@5 | Precision@5 | MRR | NDCG@5 | Line Cov | Mean ms |
|---|---:|---:|---:|---:|---:|---:|---:|
| `cross_file_dependency` | 2 | 1.000 | 0.800 | 1.000 | 1.000 | 1.000 | 83.02 |
| `documentation` | 2 | 1.000 | 0.400 | 1.000 | 1.000 | 0.833 | 33.86 |
| `error_trace` | 3 | 0.833 | 0.467 | 1.000 | 0.844 | 0.750 | 82.15 |
| `exact_symbol` | 2 | 1.000 | 0.300 | 1.000 | 1.000 | 1.000 | 86.19 |
| `file_path` | 2 | 1.000 | 0.500 | 1.000 | 1.000 | 0.889 | 80.04 |
| `historical_snapshot` | 1 | 1.000 | 0.600 | 1.000 | 1.000 | 1.000 | 66.91 |
| `identifier` | 3 | 1.000 | 0.400 | 1.000 | 1.000 | 0.939 | 83.98 |
| `natural_language` | 3 | 1.000 | 0.600 | 1.000 | 0.973 | 0.979 | 76.49 |

## 3. Bounded Parameter Tuning Experiments

| Experiment | K | RRF k | Cand | Dense Cand | OR Fallback | Max Hops | Recall@K | MRR | NDCG@K | Mean ms |
|---|---:|---:|---:|---:|---|---:|---:|---:|---:|---:|
| `rrf_k_20` | 5 | 20 | 30 | same | `True` | 2 | 0.972 | 1.000 | 0.970 | 82.17 |
| `rrf_k_60_default` | 5 | 60 | 30 | same | `True` | 2 | 0.972 | 1.000 | 0.970 | 79.38 |
| `rrf_k_100` | 5 | 100 | 30 | same | `True` | 2 | 0.972 | 1.000 | 0.970 | 75.41 |
| `cand_limit_10` | 5 | 60 | 10 | same | `True` | 2 | 1.000 | 1.000 | 0.987 | 70.72 |
| `cand_limit_20` | 5 | 60 | 20 | same | `True` | 2 | 0.972 | 1.000 | 0.970 | 73.35 |
| `dense_cand_5` | 5 | 60 | 30 | 5 | `True` | 2 | 1.000 | 1.000 | 0.992 | 79.30 |
| `lexical_and_only` | 5 | 60 | 30 | same | `False` | 2 | 0.963 | 1.000 | 0.958 | 69.86 |
| `structural_1hop_tight` | 5 | 60 | 30 | same | `True` | 1 | 0.981 | 0.972 | 0.970 | 70.22 |
| `top_k_3` | 3 | 60 | 30 | same | `True` | 2 | 0.972 | 1.000 | 0.970 | 82.69 |
| `top_k_10` | 10 | 60 | 30 | same | `True` | 2 | 1.000 | 1.000 | 0.982 | 73.67 |

## 4. Per-Query Results (`hybrid_all`, K=5)

| Case ID | Category | Recall@5 | MRR | NDCG@5 | Line Cov | Latency ms | Top Retrieved |
|---|---|---:|---:|---:|---:|---:|---|
| `sym_signature_verifier` | `exact_symbol` | 1.000 | 1.000 | 1.000 | 1.000 | 81.37 | `src/webhooks/verifier.py, src/webhooks/dispatcher.py, src/webhooks/dispatcher.py` |
| `sym_compute_backoff` | `exact_symbol` | 1.000 | 1.000 | 1.000 | 1.000 | 91.02 | `src/billing/retry.py, src/billing/gateway.py, src/billing/gateway.py` |
| `id_hmac_tolerance` | `identifier` | 1.000 | 1.000 | 1.000 | 0.917 | 89.54 | `src/webhooks/verifier.py, src/billing/retry.py, src/webhooks/dispatcher.py` |
| `id_replay_guard` | `identifier` | 1.000 | 1.000 | 1.000 | 1.000 | 80.44 | `src/billing/gateway.py, src/billing/gateway.py, src/worker/lease.py` |
| `id_sig_v2_header` | `identifier` | 1.000 | 1.000 | 1.000 | 0.900 | 81.95 | `src/ts/webhookClient.ts, src/ts/webhookClient.ts, src/webhooks/dispatcher.py` |
| `nl_key_rotation` | `natural_language` | 1.000 | 1.000 | 1.000 | 1.000 | 72.57 | `src/webhooks/keyring.py, docs/signature-migration-notes.pdf, src/webhooks/verifier.py` |
| `nl_java_backoff_policy` | `natural_language` | 1.000 | 1.000 | 1.000 | 0.938 | 84.98 | `src/java/RetryPolicy.java, src/java/RetryPolicy.java, src/java/RetryPolicy.java` |
| `nl_worker_advisory_locks` | `natural_language` | 1.000 | 1.000 | 0.920 | 1.000 | 71.93 | `src/worker/lease.py, src/billing/gateway.py, docs/deployment-guide.rst` |
| `path_dispatcher` | `file_path` | 1.000 | 1.000 | 1.000 | 0.889 | 80.85 | `src/webhooks/dispatcher.py, src/webhooks/dispatcher.py, src/webhooks/verifier.py` |
| `path_java_retry` | `file_path` | 1.000 | 1.000 | 1.000 | 0.889 | 79.23 | `src/java/RetryPolicy.java, src/java/RetryPolicy.java, src/java/RetryPolicy.java` |
| `err_timestamp_skew` | `error_trace` | 0.500 | 1.000 | 0.613 | 1.000 | 87.78 | `src/webhooks/verifier.py, src/webhooks/verifier.py, src/webhooks/keyring.py` |
| `err_ledger_503` | `error_trace` | 1.000 | 1.000 | 0.920 | 0.250 | 79.67 | `src/billing/retry.py, src/billing/retry.py, docs/incident-runbook.md` |
| `err_advisory_lock_trace` | `error_trace` | 1.000 | 1.000 | 1.000 | 1.000 | 78.99 | `src/worker/lease.py, src/worker/lease.py, src/billing/retry.py` |
| `dep_dispatcher_to_keyring` | `cross_file_dependency` | 1.000 | 1.000 | 1.000 | 1.000 | 86.19 | `src/webhooks/dispatcher.py, src/webhooks/verifier.py, src/webhooks/keyring.py` |
| `dep_gateway_to_backoff` | `cross_file_dependency` | 1.000 | 1.000 | 1.000 | 1.000 | 79.85 | `src/billing/gateway.py, src/billing/retry.py, src/billing/gateway.py` |
| `doc_sla_retry_schedule` | `documentation` | 1.000 | 1.000 | 1.000 | 0.667 | 34.55 | `docs/incident-runbook.md, docs/incident-runbook.md, docs/incident-runbook.md` |
| `doc_advisory_lock_tuning` | `documentation` | 1.000 | 1.000 | 1.000 | 1.000 | 33.17 | `docs/deployment-guide.rst, docs/signature-migration-notes.pdf, docs/incident-runbook.md` |
| `hist_legacy_sha1` | `historical_snapshot` | 1.000 | 1.000 | 1.000 | 1.000 | 66.91 | `src/webhooks/hmac.py, src/webhooks/verifier.py, src/webhooks/verifier.py` |

## 5. Local Ollama Verification

- **Endpoint**: `http://127.0.0.1:11434`
- **Reachable**: `False`
- **Embedding Target**: `nomic-embed-text:v1.5` (installed: `False`)
- **Generation Target**: `qwen3:4b-instruct` (installed: `False`)
- **Unavailable Handling Verified**: `True`
- **Notes**: Local Ollama daemon is not installed or running at http://127.0.0.1:11434; skipped live model inference cleanly without installing or downloading weights.

## 6. Known Limitations & Recommendations

- **Limitation**: Offline benchmark uses DeterministicTestEmbeddingProvider (token + character trigram hashing) rather than live neural embeddings because Ollama is not installed locally.
- **Limitation**: Dense retrieval returns top-K cosine neighbors without a similarity threshold, so ungrounded abstention queries are left to Milestone 6/Task 09 verification.
- **Limitation**: Small 18-query synthetic corpus measures architectural lane behavior and parameter sensitivity cleanly, not large-scale real-world recall variance.
- **Recommendation**: Keep production defaults conservative (RRF k=60, candidate_limit=30, lexical OR-fallback enabled) until re-benchmarked against live `nomic-embed-text:v1.5`; tuning shows `candidate_limit=10` and `dense_candidate_limit=5` eliminate cross-lane tail noise on mixed code+doc error queries (`err_timestamp_skew`, Recall@5 1.000 vs 0.972 baseline).
- **Recommendation**: Keep structural traversal bounded (`max_hops=2`, `seed_limit=12`, `max_expanded=40`, ~42ms structural lane mean) or tighten to 1-hop (`max_hops=1`, `seed_limit=4`) for latency-sensitive interactive queries.
- **Recommendation**: Re-run this exact harness against live `nomic-embed-text:v1.5` once Ollama is installed locally to measure neural semantic recall on paraphrased questions.

## 7. Reproduction Command

```powershell
Push-Location backend; .\.venv\Scripts\python.exe -m app.ai.evaluation.runner --output-md ..\docs\evaluation\retrieval-benchmark-report.md; Pop-Location
```
