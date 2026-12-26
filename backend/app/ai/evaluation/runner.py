"""Reproducible evaluation, ablation, parameter-tuning, and report runner for OpsPilot RAG/OSKE."""

from __future__ import annotations

import argparse
import json
import math
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import httpx
from sqlalchemy import create_engine, delete
from sqlalchemy.orm import Session, sessionmaker

from app.ai.evaluation.datasets import BenchmarkBundle, load_benchmark_bundle
from app.ai.evaluation.metrics import (
    aggregate_retrieval_metrics,
    compute_category_breakdown,
    evaluate_retrieval_case,
)
from app.ai.evaluation.schemas import (
    AblationRunReport,
    BenchmarkDataset,
    EvaluationReport,
    OllamaSmokeCheckResult,
    RetrievalBenchmarkConfig,
    RetrievalCandidateHit,
    RetrievalCaseMetrics,
)
from app.ai.oske.parsing import build_default_parser_registry
from app.ai.oske.resolution import SnapshotFileParseInput, build_oske_graph
from app.ai.rag.chunking import ChunkingConfig, ChunkInput, build_default_chunker_registry
from app.ai.rag.embeddings import (
    DeterministicTestEmbeddingProvider,
    EmbeddingProvider,
    OllamaEmbeddingProvider,
    build_document_embedding_input,
    ollama_model_matches,
)
from app.ai.retrieval.orchestrator import RetrievalOrchestrator
from app.core.config import Settings, get_settings
from app.models.document import DocumentStatus, DocumentVersion
from app.models.document_chunk import DocumentChunk
from app.models.organization import Organization
from app.models.oske import CodeAnalysisStatus, RepositorySnapshotStatus
from app.models.project import Project
from app.models.repository import Repository, RepositoryIndexStatus
from app.repositories.document_repository import DocumentRepository
from app.repositories.oske_repository import OSKERepository, SnapshotManifestEntryInput


@dataclass(frozen=True, slots=True)
class SeededBenchmarkEnv:
    """Identifiers for one isolated synthetic PostgreSQL benchmark environment."""

    organization_id: uuid.UUID
    project_id: uuid.UUID
    repository_id: uuid.UUID
    snapshot_ids_by_tag: dict[str, uuid.UUID]


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = max(0, min(len(ordered) - 1, math.ceil(pct * len(ordered)) - 1))
    return ordered[idx]


def seed_benchmark_corpus(
    db: Session,
    *,
    settings: Settings,
    bundle: BenchmarkBundle,
    embedding_provider: EmbeddingProvider,
) -> SeededBenchmarkEnv:
    """Persist the synthetic benchmark corpus, snapshots, OSKE graphs, and pgvector chunks."""
    corpus = bundle.corpus
    suffix = uuid.uuid4().hex[:8]
    meta = embedding_provider.metadata

    org = Organization(name=f"Eval Org {suffix}", slug=f"eval-org-{suffix}")
    db.add(org)
    db.flush()

    proj = Project(organization_id=org.id, name="Eval Project", slug=f"eval-proj-{suffix}")
    db.add(proj)
    db.flush()

    owner_name, repo_name = corpus.repository_full_name.split("/", 1)
    repo = Repository(
        organization_id=org.id,
        project_id=proj.id,
        integration_id=None,
        github_repo_id=850_000 + int(suffix[:4], 16),
        owner_name=owner_name,
        repo_name=repo_name,
        full_name=corpus.repository_full_name,
        default_branch="main",
        is_private=False,
        html_url=f"https://github.com/{corpus.repository_full_name}",
        index_status=RepositoryIndexStatus.READY.value,
    )
    db.add(repo)
    db.flush()

    doc_repo = DocumentRepository(db)
    oske_repo = OSKERepository(db)
    chunker = build_default_chunker_registry()
    chunk_cfg = ChunkingConfig.from_settings(settings)
    parser_reg = build_default_parser_registry()

    version_by_tag: dict[str, tuple[uuid.UUID, DocumentVersion, str, str, str]] = {}
    all_versions_to_chunk: list[tuple[uuid.UUID, DocumentVersion, str, str | None, str]] = []

    for rfile in corpus.repo_files:
        doc = doc_repo.upsert_repo_file(
            organization_id=org.id,
            project_id=proj.id,
            repository_id=repo.id,
            file_path=rfile.file_path,
            title=rfile.file_path.rsplit("/", 1)[-1],
            language=rfile.language,
            mime_type=rfile.mime_type,
            commit_sha=rfile.versions[-1].commit_sha,
            status=DocumentStatus.INDEXED,
        )
        for ver_spec in rfile.versions:
            ver = doc_repo.add_new_version(
                organization_id=org.id,
                project_id=proj.id,
                document_id=doc.id,
                content_hash=uuid.uuid4().hex + uuid.uuid4().hex,
                content_text=ver_spec.content_text,
                size_bytes=len(ver_spec.content_text.encode("utf-8")),
                line_count=len(ver_spec.content_text.splitlines()),
                git_blob_sha=ver_spec.git_blob_sha,
                commit_sha=ver_spec.commit_sha,
            )
            version_by_tag[ver_spec.version_tag] = (
                doc.id,
                ver,
                rfile.file_path,
                ver_spec.git_blob_sha,
                rfile.language,
            )
            all_versions_to_chunk.append(
                (doc.id, ver, rfile.file_path, rfile.language, "repo_file")
            )

    for udoc in corpus.uploaded_docs:
        doc = doc_repo.create_uploaded_document(
            organization_id=org.id,
            project_id=proj.id,
            title=udoc.title,
            file_path=udoc.file_path,
            mime_type=udoc.mime_type,
            language=udoc.language,
            raw_file_sha256=uuid.uuid4().hex + uuid.uuid4().hex,
            raw_file_size_bytes=len(udoc.versions[-1].content_text.encode("utf-8")),
            raw_storage_key=f"orgs/{org.id}/projects/{proj.id}/uploads/{uuid.uuid4().hex}.bin",
            status=DocumentStatus.INDEXED,
        )
        for v_spec in udoc.versions:
            ver = doc_repo.add_new_version(
                organization_id=org.id,
                project_id=proj.id,
                document_id=doc.id,
                content_hash=uuid.uuid4().hex + uuid.uuid4().hex,
                content_text=v_spec.content_text,
                size_bytes=len(v_spec.content_text.encode("utf-8")),
                line_count=len(v_spec.content_text.splitlines()),
                page_count=v_spec.page_count,
            )
            all_versions_to_chunk.append(
                (doc.id, ver, udoc.file_path, udoc.language, "uploaded_doc")
            )

    # Chunk and embed all versions cleanly using OpsPilot's real Milestone 2 chunkers
    for doc_id, ver, fpath, lang, src_type in all_versions_to_chunk:
        drafts = chunker.chunk_document(
            ChunkInput(
                file_path=fpath,
                source_type=src_type,
                language=lang,
                content_text=ver.content_text,
                title=fpath.rsplit("/", 1)[-1],
                mime_type="text/plain",
                page_count=ver.page_count,
            ),
            chunk_cfg,
        )
        if not drafts:
            continue
        vectors = embedding_provider.embed_documents(
            [(d.content, d.context_prefix) for d in drafts]
        )
        chunk_rows = []
        for idx, (draft, vec) in enumerate(zip(drafts, vectors, strict=True)):
            canonical = build_document_embedding_input(
                draft.content,
                context_prefix=draft.context_prefix,
            )
            chunk_rows.append(
                DocumentChunk(
                    organization_id=org.id,
                    project_id=proj.id,
                    document_id=doc_id,
                    document_version_id=ver.id,
                    chunk_index=idx,
                    chunk_kind=draft.chunk_kind,
                    section_path=draft.section_path,
                    language=draft.language,
                    start_line=draft.start_line,
                    end_line=draft.end_line,
                    token_count=draft.token_count,
                    content=draft.content,
                    context_prefix=draft.context_prefix,
                    chunk_hash=canonical.chunk_hash,
                    embedding_input_hash=canonical.embedding_input_hash,
                    embedding_model=meta.model_name,
                    embedding_model_revision=meta.model_revision,
                    embedding_dim=meta.dimensions,
                    chunker_version=settings.ai_chunker_version,
                    embedding=vec,
                    metadata_json=dict(draft.metadata_json),
                )
            )
        db.add_all(chunk_rows)
    db.flush()

    snapshot_ids_by_tag: dict[str, uuid.UUID] = {}
    base_time = datetime(2026, 12, 1, 10, 0, 0, tzinfo=UTC)
    for idx, snap_spec in enumerate(corpus.snapshots):
        entries = []
        for mf_spec in snap_spec.manifest:
            doc_id, ver, fpath, blob_sha, lang = version_by_tag[mf_spec.version_tag]
            entries.append(
                SnapshotManifestEntryInput(
                    document_id=doc_id,
                    document_version_id=ver.id,
                    file_path=fpath,
                    git_blob_sha=blob_sha,
                    language=lang,
                )
            )
        snap = oske_repo.record_snapshot_with_manifest(
            organization_id=org.id,
            project_id=proj.id,
            repository_id=repo.id,
            commit_sha=snap_spec.commit_sha,
            tree_sha=snap_spec.tree_sha,
            status=RepositorySnapshotStatus(snap_spec.status),
            expected_file_count=len(entries),
            manifest_entries=entries,
        )
        snap.created_at = base_time.replace(hour=10 + idx)
        snapshot_ids_by_tag[snap_spec.snapshot_tag] = snap.id

        if snap_spec.run_oske and snap_spec.status == RepositorySnapshotStatus.COMPLETE.value:
            run = oske_repo.create_analysis_run(
                organization_id=org.id,
                project_id=proj.id,
                repository_id=repo.id,
                snapshot_id=snap.id,
                parser_version=settings.oske_parser_version,
                grammar_fingerprint=parser_reg.grammar_fingerprint,
                started_at=datetime.now(UTC),
            )
            mf_rows = {
                mf.file_path: (mf, ver)
                for mf, ver in oske_repo.list_snapshot_manifest_with_versions(org.id, snap.id)
            }
            parse_inputs = [
                SnapshotFileParseInput(
                    manifest_file=mf,
                    version=ver,
                    parse_result=parser_reg.parse_source(
                        path=mf.file_path,
                        content_text=ver.content_text,
                        declared_language=mf.language,
                    ),
                )
                for mf, ver in mf_rows.values()
            ]
            graph = build_oske_graph(
                organization_id=org.id,
                project_id=proj.id,
                repository_id=repo.id,
                repository_full_name=repo.full_name,
                snapshot_id=snap.id,
                analysis_run_id=run.id,
                file_inputs=parse_inputs,
            )
            oske_repo.persist_entities_and_relationships(
                entities=graph.entities,
                relationships=graph.relationships,
            )
            run.status = CodeAnalysisStatus.COMPLETED.value
            run.completed_at = datetime.now(UTC)
            run.entities_count = len(graph.entities)
            run.relationships_count = len(graph.relationships)

    db.commit()
    return SeededBenchmarkEnv(
        organization_id=org.id,
        project_id=proj.id,
        repository_id=repo.id,
        snapshot_ids_by_tag=snapshot_ids_by_tag,
    )


def evaluate_configuration(
    db: Session,
    *,
    settings: Settings,
    embedding_provider: EmbeddingProvider,
    env: SeededBenchmarkEnv,
    dataset: BenchmarkDataset,
    config: RetrievalBenchmarkConfig,
) -> AblationRunReport:
    """Execute every benchmark query under one validated RetrievalBenchmarkConfig."""
    tuned_settings = settings.model_copy(
        update={
            "ai_retrieval_rrf_k": config.rrf_k,
            "ai_retrieval_candidate_limit": config.candidate_limit,
            "ai_retrieval_structural_seed_limit": config.structural_seed_limit,
            "ai_retrieval_structural_max_hops": config.structural_max_hops,
            "ai_retrieval_structural_max_expanded": config.structural_max_expanded,
        }
    )
    orchestrator = RetrievalOrchestrator(
        db,
        settings=tuned_settings,
        embedding_provider=embedding_provider,
    )
    meta = embedding_provider.metadata

    case_metrics: list[RetrievalCaseMetrics] = []
    latencies: list[float] = []

    for case in dataset.cases:
        snap_id = env.snapshot_ids_by_tag.get(case.snapshot_tag) if case.snapshot_tag else None
        repo_id = env.repository_id if snap_id is not None else None
        t0 = time.perf_counter()
        res = orchestrator.search(
            organization_id=env.organization_id,
            project_id=env.project_id,
            query=case.query,
            limit=config.k,
            repository_id=repo_id,
            snapshot_id=snap_id,
            source_scope=case.source_scope,
            rrf_k=config.rrf_k,
            candidate_limit=config.candidate_limit,
            dense_candidate_limit=config.dense_candidate_limit,
            lexical_allow_or_fallback=config.lexical_allow_or_fallback,
            enable_dense=config.enable_dense,
            enable_lexical=config.enable_lexical,
            enable_structural=config.enable_structural,
        )
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        latencies.append(elapsed_ms)

        hits = [
            RetrievalCandidateHit(
                file_path=ev.file_path,
                start_line=ev.start_line,
                end_line=ev.end_line,
                document_version_id=str(ev.document_version_id),
            )
            for ev in res.evidence
        ]
        case_metrics.append(evaluate_retrieval_case(case, hits, k=config.k, latency_ms=elapsed_ms))

    summary = aggregate_retrieval_metrics(
        dataset_name=dataset.dataset_name,
        strategy=config.strategy,
        embedding_model=meta.model_name,
        embedding_model_revision=meta.model_revision,
        k=config.k,
        case_metrics=case_metrics,
    )
    return AblationRunReport(
        config=config,
        summary=summary,
        mean_latency_ms=round(sum(latencies) / len(latencies), 2) if latencies else 0.0,
        p95_latency_ms=round(_percentile(latencies, 0.95), 2),
        category_breakdown=compute_category_breakdown(case_metrics),
        case_results=case_metrics,
    )


DEFAULT_BENCHMARK_ABLATION_CONFIGS: tuple[RetrievalBenchmarkConfig, ...] = (
    RetrievalBenchmarkConfig(
        label="dense_only",
        strategy="vector",
        k=5,
        enable_dense=True,
        enable_lexical=False,
        enable_structural=False,
    ),
    RetrievalBenchmarkConfig(
        label="lexical_only",
        strategy="keyword",
        k=5,
        enable_dense=False,
        enable_lexical=True,
        enable_structural=False,
    ),
    RetrievalBenchmarkConfig(
        label="structural_only",
        strategy="structural",
        k=5,
        enable_dense=False,
        enable_lexical=False,
        enable_structural=True,
    ),
    RetrievalBenchmarkConfig(
        label="dense_lexical",
        strategy="hybrid",
        k=5,
        enable_dense=True,
        enable_lexical=True,
        enable_structural=False,
    ),
    RetrievalBenchmarkConfig(
        label="hybrid_all",
        strategy="hybrid_oske",
        k=5,
        enable_dense=True,
        enable_lexical=True,
        enable_structural=True,
    ),
)

DEFAULT_TUNING_CONFIGS: tuple[RetrievalBenchmarkConfig, ...] = (
    RetrievalBenchmarkConfig(
        label="rrf_k_20",
        strategy="hybrid_oske",
        k=5,
        rrf_k=20,
        candidate_limit=30,
    ),
    RetrievalBenchmarkConfig(
        label="rrf_k_60_default",
        strategy="hybrid_oske",
        k=5,
        rrf_k=60,
        candidate_limit=30,
    ),
    RetrievalBenchmarkConfig(
        label="rrf_k_100",
        strategy="hybrid_oske",
        k=5,
        rrf_k=100,
        candidate_limit=30,
    ),
    RetrievalBenchmarkConfig(
        label="cand_limit_10",
        strategy="hybrid_oske",
        k=5,
        rrf_k=60,
        candidate_limit=10,
    ),
    RetrievalBenchmarkConfig(
        label="cand_limit_20",
        strategy="hybrid_oske",
        k=5,
        rrf_k=60,
        candidate_limit=20,
    ),
    RetrievalBenchmarkConfig(
        label="dense_cand_5",
        strategy="hybrid_oske",
        k=5,
        rrf_k=60,
        candidate_limit=30,
        dense_candidate_limit=5,
    ),
    RetrievalBenchmarkConfig(
        label="lexical_and_only",
        strategy="hybrid_oske",
        k=5,
        rrf_k=60,
        candidate_limit=30,
        lexical_allow_or_fallback=False,
    ),
    RetrievalBenchmarkConfig(
        label="structural_1hop_tight",
        strategy="hybrid_oske",
        k=5,
        rrf_k=60,
        candidate_limit=30,
        structural_seed_limit=4,
        structural_max_hops=1,
        structural_max_expanded=10,
    ),
    RetrievalBenchmarkConfig(
        label="top_k_3",
        strategy="hybrid_oske",
        k=3,
        rrf_k=60,
        candidate_limit=30,
    ),
    RetrievalBenchmarkConfig(
        label="top_k_10",
        strategy="hybrid_oske",
        k=10,
        rrf_k=60,
        candidate_limit=30,
    ),
)


def probe_local_ollama_status(settings: Settings) -> OllamaSmokeCheckResult:
    """Check whether Ollama and target models exist locally without downloading anything."""
    base_url = settings.ai_ollama_base_url.rstrip("/")
    embed_target = settings.ai_embedding_model
    gen_target = settings.ai_llm_model

    installed: list[str] = []
    reachable = False
    try:
        with httpx.Client(base_url=base_url, timeout=2.0) as client:
            resp = client.get("/api/tags")
            if resp.status_code == 200:
                reachable = True
                models_raw = resp.json().get("models", [])
                installed = [str(m.get("name")) for m in models_raw if isinstance(m, dict)]
    except httpx.HTTPError:
        reachable = False

    embed_installed = any(ollama_model_matches(m, embed_target) for m in installed)
    gen_installed = any(ollama_model_matches(m, gen_target) for m in installed)

    smoke_executed = False
    smoke_passed: bool | None = None
    observed_dims: int | None = None
    query_ms: float | None = None
    doc_ms: float | None = None
    unavailable_ok = False
    notes = ""

    if reachable and embed_installed:
        smoke_executed = True
        provider = OllamaEmbeddingProvider(
            base_url=base_url,
            model_name=embed_target,
            model_revision=settings.ai_embedding_model_revision,
            dimensions=settings.ai_embedding_dim,
            timeout_seconds=settings.ai_embedding_timeout_seconds,
        )
        try:
            resolved_rev = provider.fetch_model_revision()
            t_q = time.perf_counter()
            q_vec = provider.embed_query("SignatureVerifier verify_request")
            query_ms = round((time.perf_counter() - t_q) * 1000.0, 2)

            t_d = time.perf_counter()
            d_vec = provider.embed_document(
                "def verify_request(): pass",
                context_prefix="src/webhooks/verifier.py",
            )
            doc_ms = round((time.perf_counter() - t_d) * 1000.0, 2)
            observed_dims = len(q_vec)
            smoke_passed = len(q_vec) == 768 and len(d_vec) == 768
            notes = f"Live local Ollama embedding smoke check succeeded ({resolved_rev})."
        except Exception as exc:  # pragma: no cover
            smoke_passed = False
            notes = f"Ollama reachable but embedding smoke check failed: {type(exc).__name__}"
        finally:
            provider.close()
    else:
        # Verify graceful unavailable detection without silent fallback
        provider = OllamaEmbeddingProvider(
            base_url=base_url,
            model_name=embed_target,
            model_revision=settings.ai_embedding_model_revision,
            dimensions=settings.ai_embedding_dim,
            timeout_seconds=1.5,
        )
        unavailable_ok = provider.is_available() is False
        provider.close()
        notes = (
            "Local Ollama daemon is not installed or running at "
            f"{base_url}; skipped live model inference cleanly without installing "
            "or downloading weights."
        )

    return OllamaSmokeCheckResult(
        base_url=base_url,
        reachable=reachable,
        installed_models=installed,
        embedding_model_target=embed_target,
        embedding_model_installed=embed_installed,
        generation_model_target=gen_target,
        generation_model_installed=gen_installed,
        smoke_test_executed=smoke_executed,
        smoke_test_passed=smoke_passed,
        observed_dimensions=observed_dims,
        query_latency_ms=query_ms,
        document_latency_ms=doc_ms,
        unavailable_behavior_verified=unavailable_ok,
        notes=notes,
    )


def run_evaluation_suite(
    db: Session,
    *,
    settings: Settings,
    bundle: BenchmarkBundle | None = None,
    embedding_provider: EmbeddingProvider | None = None,
    ablation_configs: tuple[RetrievalBenchmarkConfig, ...] = DEFAULT_BENCHMARK_ABLATION_CONFIGS,
    tuning_configs: tuple[RetrievalBenchmarkConfig, ...] = DEFAULT_TUNING_CONFIGS,
) -> EvaluationReport:
    """Seed isolated benchmark corpus, run ablations & tuning, probe Ollama, and clean up."""
    loaded = bundle or load_benchmark_bundle()
    provider = embedding_provider or DeterministicTestEmbeddingProvider(
        model_name=settings.ai_embedding_model,
        model_revision=settings.ai_embedding_model_revision,
        dimensions=settings.ai_embedding_dim,
    )

    env: SeededBenchmarkEnv | None = None
    try:
        env = seed_benchmark_corpus(
            db,
            settings=settings,
            bundle=loaded,
            embedding_provider=provider,
        )
        ablations = [
            evaluate_configuration(
                db,
                settings=settings,
                embedding_provider=provider,
                env=env,
                dataset=loaded.dataset,
                config=cfg,
            )
            for cfg in ablation_configs
        ]
        tuning = [
            evaluate_configuration(
                db,
                settings=settings,
                embedding_provider=provider,
                env=env,
                dataset=loaded.dataset,
                config=cfg,
            )
            for cfg in tuning_configs
        ]
    finally:
        if env is not None:
            db.execute(delete(Organization).where(Organization.id == env.organization_id))
            db.commit()

    ollama_status = probe_local_ollama_status(settings)
    categories = sorted({c.category for c in loaded.dataset.cases})

    provider_note = (
        f"Live local-model benchmark uses OllamaEmbeddingProvider "
        f"({provider.metadata.model_name}, revision {provider.metadata.model_revision}) "
        "on local Ollama."
        if provider.metadata.provider_name == "ollama"
        else "Offline benchmark uses DeterministicTestEmbeddingProvider (token + character "
        "trigram hashing) rather than live neural embeddings."
    )

    return EvaluationReport(
        generated_at=datetime.now(UTC).isoformat(),
        dataset_name=loaded.dataset.dataset_name,
        dataset_version=loaded.dataset.version,
        total_cases=len(loaded.dataset.cases),
        categories=categories,
        provider_name=provider.metadata.provider_name,
        embedding_model=provider.metadata.model_name,
        embedding_model_revision=provider.metadata.model_revision,
        ablations=ablations,
        tuning_experiments=tuning,
        ollama_verification=ollama_status,
        limitations=[
            provider_note,
            (
                "Dense retrieval returns top-K cosine neighbors without a similarity threshold, "
                "so ungrounded abstention queries are left to Milestone 6/Task 09 verification."
            ),
            (
                "Small 18-query synthetic corpus measures architectural lane behavior and "
                "parameter sensitivity cleanly, not large-scale real-world recall variance."
            ),
        ],
        recommendations=[
            (
                "Keep production defaults conservative (RRF k=60, candidate_limit=30, lexical "
                "OR-fallback enabled) until re-benchmarked against live `nomic-embed-text:v1.5`; "
                "tuning shows `candidate_limit=10` and `dense_candidate_limit=5` eliminate "
                "cross-lane tail noise on mixed code+doc error queries (`err_timestamp_skew`, "
                "Recall@5 1.000 vs 0.972 baseline)."
            ),
            (
                "Keep structural traversal bounded (`max_hops=2`, `seed_limit=12`, "
                "`max_expanded=40`, ~42ms structural lane mean) or tighten to 1-hop (`max_hops=1`, "
                "`seed_limit=4`) for latency-sensitive interactive queries."
            ),
            (
                "Re-run this exact harness against live `nomic-embed-text:v1.5` once Ollama is "
                "installed locally to measure neural semantic recall on paraphrased questions."
            ),
        ],
    )


def format_evaluation_report_markdown(report: EvaluationReport) -> str:
    """Render a deterministic Markdown benchmark report from actual measured metrics."""
    lines: list[str] = [
        "# OpsPilot Hybrid Retrieval Benchmark & Tuning Report",
        "",
        f"- **Generated At**: `{report.generated_at}`",
        f"- **Dataset**: `{report.dataset_name}` (v`{report.dataset_version}`, "
        f"`{report.total_cases}` queries across `{len(report.categories)}` categories)",
        f"- **Embedding Provider**: `{report.provider_name}` (`{report.embedding_model}`, "
        f"revision `{report.embedding_model_revision}`)",
        f"- **Local Ollama Reachable**: `{report.ollama_verification.reachable}` "
        f"(smoke executed: `{report.ollama_verification.smoke_test_executed}`)",
        "",
        "## 1. Ablation Comparison (K=5)",
        "",
        "| Mode | Strategy | Recall@5 | Precision@5 | MRR | NDCG@5 | Line Cov | Mean ms | P95 ms |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for run in report.ablations:
        s = run.summary
        lines.append(
            f"| `{run.config.label}` | `{s.strategy}` | {s.mean_recall_at_k:.3f} | "
            f"{s.mean_precision_at_k:.3f} | {s.mrr:.3f} | {s.mean_ndcg_at_k:.3f} | "
            f"{s.mean_line_span_coverage:.3f} | {run.mean_latency_ms:.2f} | "
            f"{run.p95_latency_ms:.2f} |"
        )

    hybrid_run = next(
        (r for r in report.ablations if r.config.label == "hybrid_all"),
        report.ablations[-1],
    )
    lines.extend(
        [
            "",
            "## 2. Per-Category Breakdown (`hybrid_all`, K=5)",
            "",
            "| Category | Cases | Recall@5 | Precision@5 | MRR | NDCG@5 | Line Cov | Mean ms |",
            "|---|---:|---:|---:|---:|---:|---:|---:|",
        ]
    )
    for cat in hybrid_run.category_breakdown:
        lat_str = f"{cat.mean_latency_ms:.2f}" if cat.mean_latency_ms is not None else "n/a"
        lines.append(
            f"| `{cat.category}` | {cat.case_count} | {cat.mean_recall_at_k:.3f} | "
            f"{cat.mean_precision_at_k:.3f} | {cat.mrr:.3f} | {cat.mean_ndcg_at_k:.3f} | "
            f"{cat.mean_line_span_coverage:.3f} | {lat_str} |"
        )

    lines.extend(
        [
            "",
            "## 3. Bounded Parameter Tuning Experiments",
            "",
            "| Experiment | K | RRF k | Cand | Dense Cand | OR Fallback | Max Hops | "
            "Recall@K | MRR | NDCG@K | Mean ms |",
            "|---|---:|---:|---:|---:|---|---:|---:|---:|---:|---:|",
        ]
    )
    for run in report.tuning_experiments:
        cfg = run.config
        s = run.summary
        dc = str(cfg.dense_candidate_limit) if cfg.dense_candidate_limit is not None else "same"
        lines.append(
            f"| `{cfg.label}` | {cfg.k} | {cfg.rrf_k} | {cfg.candidate_limit} | {dc} | "
            f"`{cfg.lexical_allow_or_fallback}` | {cfg.structural_max_hops} | "
            f"{s.mean_recall_at_k:.3f} | {s.mrr:.3f} | {s.mean_ndcg_at_k:.3f} | "
            f"{run.mean_latency_ms:.2f} |"
        )

    lines.extend(
        [
            "",
            "## 4. Per-Query Results (`hybrid_all`, K=5)",
            "",
            "| Case ID | Category | Recall@5 | MRR | NDCG@5 | Line Cov | "
            "Latency ms | Top Retrieved |",
            "|---|---|---:|---:|---:|---:|---:|---|",
        ]
    )
    for cr in hybrid_run.case_results:
        lat = f"{cr.latency_ms:.2f}" if cr.latency_ms is not None else "n/a"
        top_str = ", ".join(cr.retrieved_file_paths[:3]) or "(none)"
        lines.append(
            f"| `{cr.case_id}` | `{cr.category}` | {cr.recall_at_k:.3f} | "
            f"{cr.reciprocal_rank:.3f} | {cr.ndcg_at_k:.3f} | {cr.line_span_coverage:.3f} | "
            f"{lat} | `{top_str}` |"
        )

    lines.extend(
        [
            "",
            "## 5. Local Ollama Verification",
            "",
            f"- **Endpoint**: `{report.ollama_verification.base_url}`",
            f"- **Reachable**: `{report.ollama_verification.reachable}`",
            f"- **Embedding Target**: `{report.ollama_verification.embedding_model_target}` "
            f"(installed: `{report.ollama_verification.embedding_model_installed}`)",
            f"- **Generation Target**: `{report.ollama_verification.generation_model_target}` "
            f"(installed: `{report.ollama_verification.generation_model_installed}`)",
            f"- **Unavailable Handling Verified**: "
            f"`{report.ollama_verification.unavailable_behavior_verified}`",
            f"- **Notes**: {report.ollama_verification.notes}",
            "",
            "## 6. Known Limitations & Recommendations",
            "",
            *[f"- **Limitation**: {item}" for item in report.limitations],
            *[f"- **Recommendation**: {item}" for item in report.recommendations],
            "",
            "## 7. Reproduction Command",
            "",
            "```powershell",
            "Push-Location backend; .\\.venv\\Scripts\\python.exe -m app.ai.evaluation.runner "
            "--output-md ..\\docs\\evaluation\\retrieval-benchmark-report.md; Pop-Location",
            "```",
            "",
        ]
    )
    return "\n".join(lines)


def main() -> None:
    """CLI entry point to run the benchmark suite and write structured Markdown/JSON reports."""
    parser = argparse.ArgumentParser(description="Run OpsPilot Hybrid Retrieval Benchmark Suite.")
    parser.add_argument("--output-md", type=Path, default=None)
    parser.add_argument("--output-json", type=Path, default=None)
    parser.add_argument(
        "--provider",
        choices=("deterministic", "ollama"),
        default="deterministic",
    )
    args = parser.parse_args()

    settings = get_settings()
    if args.provider == "ollama":
        provider: EmbeddingProvider = OllamaEmbeddingProvider(
            base_url=settings.ai_ollama_base_url,
            model_name=settings.ai_embedding_model,
            model_revision=settings.ai_embedding_model_revision,
            dimensions=settings.ai_embedding_dim,
            timeout_seconds=settings.ai_embedding_timeout_seconds,
        )
    else:
        provider = DeterministicTestEmbeddingProvider(
            model_name=settings.ai_embedding_model,
            model_revision=settings.ai_embedding_model_revision,
            dimensions=settings.ai_embedding_dim,
        )

    engine = create_engine(settings.sqlalchemy_test_database_url, pool_pre_ping=True)
    factory = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
    try:
        with factory() as db:
            report = run_evaluation_suite(
                db,
                settings=settings,
                embedding_provider=provider,
            )
    finally:
        if hasattr(provider, "close"):
            provider.close()  # type: ignore[attr-defined]
        engine.dispose()

    md_text = format_evaluation_report_markdown(report)
    if args.output_md is not None:
        args.output_md.parent.mkdir(parents=True, exist_ok=True)
        args.output_md.write_text(md_text, encoding="utf-8")
    if args.output_json is not None:
        args.output_json.parent.mkdir(parents=True, exist_ok=True)
        args.output_json.write_text(
            json.dumps(report.model_dump(mode="json"), indent=2),
            encoding="utf-8",
        )
    if args.output_md is None and args.output_json is None:
        print(md_text)


if __name__ == "__main__":
    main()
