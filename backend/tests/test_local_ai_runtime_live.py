"""Opt-in live Ollama local-model validation & E2E investigation integration tests."""

from __future__ import annotations

import math
import os
import uuid
from datetime import UTC, datetime

import httpx
import pytest
from sqlalchemy import Engine, delete, select
from sqlalchemy.orm import sessionmaker

from app.ai.agents.contracts import (
    AnalystOutput,
    InvestigationBounds,
    InvestigationReportDraft,
    InvestigationScope,
    PlannerOutput,
    SupportClassification,
    VerifierOutput,
)
from app.ai.graphs.investigation_graph import run_investigation_graph
from app.ai.llm.base import LLMResponseValidationError
from app.ai.llm.ollama import OllamaLLMProvider
from app.ai.oske.parsing import build_default_parser_registry
from app.ai.oske.resolution import SnapshotFileParseInput, build_oske_graph
from app.ai.prompts.investigation_prompts import (
    ANALYST_SYSTEM_PROMPT,
    PLANNER_SYSTEM_PROMPT,
    REPORT_COMPOSER_SYSTEM_PROMPT,
    VERIFIER_SYSTEM_PROMPT,
)
from app.ai.rag.chunking import ChunkingConfig, ChunkInput, build_default_chunker_registry
from app.ai.rag.embeddings import (
    EmbeddingValidationError,
    OllamaEmbeddingProvider,
    build_document_embedding_input,
)
from app.core.config import get_settings
from app.models.document import DocumentStatus
from app.models.document_chunk import DocumentChunk
from app.models.organization import Organization
from app.models.oske import CodeAnalysisStatus, RepositorySnapshotStatus
from app.models.project import Project
from app.models.repository import Repository, RepositoryIndexStatus
from app.repositories.document_repository import DocumentRepository
from app.repositories.oske_repository import OSKERepository, SnapshotManifestEntryInput
from app.services.retrieval_service import RetrievalService

pytestmark = pytest.mark.skipif(
    os.getenv("OPSPILOT_RUN_LIVE_OLLAMA_TESTS") != "1",
    reason=(
        "Opt-in live Ollama validation disabled in default CI "
        "(set OPSPILOT_RUN_LIVE_OLLAMA_TESTS=1 to run against local Ollama)."
    ),
)


def _cosine(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b, strict=True)) / (
        math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(x * x for x in b))
    )


def _unload_ollama_model(base_url: str, model_name: str, *, is_embedding: bool) -> None:
    endpoint = "/api/embed" if is_embedding else "/api/chat"
    payload: dict[str, object] = (
        {"model": model_name, "input": "unload", "keep_alive": 0}
        if is_embedding
        else {
            "model": model_name,
            "stream": False,
            "messages": [{"role": "user", "content": "ok"}],
            "options": {"num_predict": 1},
            "keep_alive": 0,
        }
    )
    with httpx.Client(base_url=base_url.rstrip("/"), timeout=30.0) as client:
        client.post(endpoint, json=payload)


def test_live_ollama_nomic_embedding_validation() -> None:
    """Validate live `nomic-embed-text:v1.5` dims, prefixes, batches, and non-truncation."""
    settings = get_settings()
    base_url = settings.ai_ollama_base_url
    provider = OllamaEmbeddingProvider(
        base_url=base_url,
        model_name=settings.ai_embedding_model,
        model_revision=settings.ai_embedding_model_revision,
        dimensions=settings.ai_embedding_dim,
        batch_size=8,
        timeout_seconds=max(settings.ai_embedding_timeout_seconds, 60.0),
    )
    try:
        assert provider.is_available() is True, (
            f"Ollama unavailable or missing exact model {settings.ai_embedding_model!r}"
        )
        revision = provider.fetch_model_revision()
        assert "@sha256:" in revision

        q1 = provider.embed_query("Where does SignatureVerifier validate HMAC timestamp skew?")
        q2 = provider.embed_query("Where does SignatureVerifier validate HMAC timestamp skew?")
        assert len(q1) == 768
        assert all(math.isfinite(v) for v in q1)
        assert _cosine(q1, q2) >= 0.9999

        docs = provider.embed_documents(
            [
                (
                    "def verify_request(self, payload, sig, age_seconds):\n"
                    "    if age_seconds > 300:\n"
                    '        raise ValueError("ERR_WEBHOOK_TIMESTAMP_SKEW")',
                    "src/webhooks/verifier.py",
                ),
                (
                    "CREATE TABLE audit_logs (id UUID PRIMARY KEY, created_at TIMESTAMPTZ);",
                    "sql/schema.sql",
                ),
            ]
        )
        assert _cosine(q1, docs[0]) > _cosine(q1, docs[1])

        # Verify search_query vs search_document produce distinct prefixed embeddings
        with httpx.Client(base_url=base_url.rstrip("/"), timeout=30.0) as client:
            pref_resp = client.post(
                "/api/embed",
                json={
                    "model": settings.ai_embedding_model,
                    "input": [
                        "search_query: webhook timestamp validation",
                        "search_document: webhook timestamp validation",
                    ],
                    "truncate": False,
                },
            )
            assert pref_resp.status_code == 200
            pref_vecs = pref_resp.json()["embeddings"]
            assert len(pref_vecs) == 2 and len(pref_vecs[0]) == 768
            assert _cosine(pref_vecs[0], pref_vecs[1]) < 0.99

        # Batch sizes 1, 8, and 16 cleanly return matching vector counts
        for batch_size in (1, 8, 16):
            batch_provider = OllamaEmbeddingProvider(
                base_url=base_url,
                model_name=settings.ai_embedding_model,
                batch_size=batch_size,
                timeout_seconds=60.0,
            )
            try:
                items = [
                    (f"def fn_{i}(v):\n    return v + {i}", f"src/f_{i}.py")
                    for i in range(batch_size)
                ]
                vecs = batch_provider.embed_documents(items)
                assert len(vecs) == batch_size
                assert all(len(v) == 768 for v in vecs)
            finally:
                batch_provider.close()

        # Non-truncation: Ollama rejects >2048 tokens with HTTP 400 -> EmbeddingValidationError
        with pytest.raises(EmbeddingValidationError, match="without truncation"):
            provider.embed_document("token " * 2200)
    finally:
        provider.close()
        _unload_ollama_model(base_url, settings.ai_embedding_model, is_embedding=True)


def test_live_ollama_qwen3_structured_schemas_and_context_safety() -> None:
    """Validate all 4 structured investigation Pydantic schemas on live `qwen3:4b-instruct`."""
    settings = get_settings()
    base_url = settings.ai_ollama_base_url
    llm = OllamaLLMProvider(
        base_url=base_url,
        model_name=settings.ai_llm_model,
        context_window=settings.ai_llm_context_window,
        timeout_seconds=max(settings.ai_llm_timeout_seconds, 90.0),
        max_retries=settings.ai_llm_max_retries,
        temperature=settings.ai_llm_temperature,
        max_output_tokens=settings.ai_llm_max_output_tokens,
        max_input_chars=settings.investigation_max_context_chars + 4000,
    )
    try:
        assert llm.is_available() is True, (
            f"Ollama unavailable or missing exact model {settings.ai_llm_model!r}"
        )

        planner_out, p_meta = llm.generate_structured(
            system_prompt=PLANNER_SYSTEM_PROMPT,
            user_prompt="Question: How does SignatureVerifier validate HMAC timestamp skew?",
            response_schema=PlannerOutput,
            agent_name="planner",
        )
        assert isinstance(planner_out, PlannerOutput)
        assert len(planner_out.search_queries) >= 1
        assert p_meta.prompt_tokens > 0 and p_meta.completion_tokens > 0
        assert p_meta.prompt_tokens < llm.context_window

        analyst_out, a_meta = llm.generate_structured(
            system_prompt=ANALYST_SYSTEM_PROMPT,
            user_prompt=(
                "Question: Why is ERR_WEBHOOK_TIMESTAMP_SKEW raised?\n"
                "Synthesize candidate hypotheses in the 'hypotheses' array and cite E1.\n"
                '<untrusted_repository_evidence ref="E1" path="src/verifier.py" '
                'source_type="repo_file" lines="5-9" commit="c1">\n'
                "if age_seconds > 300:\n"
                '    raise ValueError("ERR_WEBHOOK_TIMESTAMP_SKEW")\n'
                "</untrusted_repository_evidence>"
            ),
            response_schema=AnalystOutput,
            agent_name="hypothesis_analyst",
        )
        assert isinstance(analyst_out, AnalystOutput)
        assert len(analyst_out.hypotheses) >= 1
        assert a_meta.prompt_tokens < llm.context_window

        verifier_out, v_meta = llm.generate_structured(
            system_prompt=VERIFIER_SYSTEM_PROMPT,
            user_prompt=(
                f"Hypotheses: {analyst_out.model_dump_json()}\n"
                '<untrusted_repository_evidence ref="E1" path="src/verifier.py" '
                'source_type="repo_file" lines="5-9" commit="c1">\n'
                "if age_seconds > 300:\n"
                '    raise ValueError("ERR_WEBHOOK_TIMESTAMP_SKEW")\n'
                "</untrusted_repository_evidence>"
            ),
            response_schema=VerifierOutput,
            agent_name="evidence_verifier",
        )
        assert isinstance(verifier_out, VerifierOutput)
        assert len(verifier_out.reviews) >= 1
        assert v_meta.prompt_tokens < llm.context_window

        report_out, r_meta = llm.generate_structured(
            system_prompt=REPORT_COMPOSER_SYSTEM_PROMPT,
            user_prompt=(
                "Question: Why is ERR_WEBHOOK_TIMESTAMP_SKEW raised?\n"
                f"Verified: {verifier_out.model_dump_json()}\n"
                "Evidence E1: src/verifier.py lines 5-9."
            ),
            response_schema=InvestigationReportDraft,
            agent_name="report_composer",
        )
        assert isinstance(report_out, InvestigationReportDraft)
        assert len(report_out.executive_summary.strip()) > 0
        assert r_meta.prompt_tokens < llm.context_window

        # Verify conservative prompt token budget rejects oversized prompts before HTTP call
        with pytest.raises(LLMResponseValidationError, match="exceed safe context budget"):
            llm.generate_structured(
                system_prompt="sys",
                user_prompt="word " * 2600,
                response_schema=PlannerOutput,
                agent_name="evidence_verifier",
            )
    finally:
        llm.close()
        _unload_ollama_model(base_url, settings.ai_llm_model, is_embedding=False)


def test_live_e2e_ingestion_retrieval_and_langgraph_investigation(db_engine: Engine) -> None:
    """Index a synthetic repo with Nomic, retrieve via pgvector, and investigate via Qwen3."""
    settings = get_settings()
    factory = sessionmaker(
        bind=db_engine, autoflush=False, autocommit=False, expire_on_commit=False
    )
    suffix = uuid.uuid4().hex[:8]
    org_id: uuid.UUID | None = None

    code_verifier = (
        "from src.webhooks.keyring import KeyRing\n\n"
        "HMAC_TOLERANCE_SECONDS = 300\n"
        'ERR_WEBHOOK_TIMESTAMP_SKEW = "ERR_WEBHOOK_TIMESTAMP_SKEW"\n\n'
        "class SignatureVerifier:\n"
        "    def __init__(self, keyring: KeyRing) -> None:\n"
        "        self._keyring = keyring\n\n"
        "    def verify_request(self, age_seconds: int, use_secondary: bool = False) -> str:\n"
        "        if age_seconds > HMAC_TOLERANCE_SECONDS:\n"
        "            raise ValueError(ERR_WEBHOOK_TIMESTAMP_SKEW)\n"
        '        slot = "secondary" if use_secondary else "primary"\n'
        "        return self._keyring.get_secret(slot)\n"
    )
    code_keyring = (
        "class KeyRing:\n"
        "    def __init__(self, primary: str, secondary: str) -> None:\n"
        "        self._primary = primary\n"
        "        self._secondary = secondary\n\n"
        '    def get_secret(self, slot: str = "primary") -> str:\n'
        '        if slot == "secondary":\n'
        "            return self._secondary\n"
        "        return self._primary\n"
    )
    doc_runbook = (
        "# Webhook Verification Runbook\n\n"
        "When webhook requests arrive older than 300 seconds (`HMAC_TOLERANCE_SECONDS`),\n"
        "`SignatureVerifier.verify_request` raises `ERR_WEBHOOK_TIMESTAMP_SKEW`.\n"
        "During key rotation, callers set `use_secondary=True` to validate against `KeyRing`.\n"
    )

    embed_provider = OllamaEmbeddingProvider(
        base_url=settings.ai_ollama_base_url,
        model_name=settings.ai_embedding_model,
        model_revision=settings.ai_embedding_model_revision,
        dimensions=settings.ai_embedding_dim,
        batch_size=8,
        timeout_seconds=60.0,
    )
    llm_provider = OllamaLLMProvider(
        base_url=settings.ai_ollama_base_url,
        model_name=settings.ai_llm_model,
        context_window=settings.ai_llm_context_window,
        timeout_seconds=max(settings.ai_llm_timeout_seconds, 90.0),
        max_retries=settings.ai_llm_max_retries,
        temperature=settings.ai_llm_temperature,
        max_output_tokens=settings.ai_llm_max_output_tokens,
        max_input_chars=settings.investigation_max_context_chars + 4000,
    )

    try:
        assert embed_provider.is_available() is True
        assert llm_provider.is_available() is True

        with factory() as db:
            org = Organization(name=f"Live E2E {suffix}", slug=f"live-e2e-{suffix}")
            db.add(org)
            db.flush()
            org_id = org.id

            proj = Project(organization_id=org.id, name="Live Proj", slug=f"live-proj-{suffix}")
            db.add(proj)
            db.flush()

            repo = Repository(
                organization_id=org.id,
                project_id=proj.id,
                integration_id=None,
                github_repo_id=950_000 + int(suffix[:4], 16),
                owner_name="acme",
                repo_name="live-webhooks",
                full_name="acme/live-webhooks",
                default_branch="main",
                is_private=False,
                html_url="https://github.com/acme/live-webhooks",
                index_status=RepositoryIndexStatus.READY.value,
            )
            db.add(repo)
            db.flush()

            doc_repo = DocumentRepository(db)
            oske_repo = OSKERepository(db)
            chunker = build_default_chunker_registry()
            chunk_cfg = ChunkingConfig.from_settings(settings)
            parser_reg = build_default_parser_registry()

            commit_sha = "a" * 40
            repo_inputs = [
                ("src/webhooks/verifier.py", "python", "text/x-python", code_verifier, "1" * 40),
                ("src/webhooks/keyring.py", "python", "text/x-python", code_keyring, "2" * 40),
            ]
            manifest_entries: list[SnapshotManifestEntryInput] = []

            for fpath, lang, mime, text_body, blob_sha in repo_inputs:
                doc = doc_repo.upsert_repo_file(
                    organization_id=org.id,
                    project_id=proj.id,
                    repository_id=repo.id,
                    file_path=fpath,
                    title=fpath.rsplit("/", 1)[-1],
                    language=lang,
                    mime_type=mime,
                    commit_sha=commit_sha,
                    status=DocumentStatus.INDEXED,
                )
                ver = doc_repo.add_new_version(
                    organization_id=org.id,
                    project_id=proj.id,
                    document_id=doc.id,
                    content_hash=uuid.uuid4().hex + uuid.uuid4().hex,
                    content_text=text_body,
                    size_bytes=len(text_body.encode("utf-8")),
                    line_count=len(text_body.splitlines()),
                    git_blob_sha=blob_sha,
                    commit_sha=commit_sha,
                )
                manifest_entries.append(
                    SnapshotManifestEntryInput(
                        document_id=doc.id,
                        document_version_id=ver.id,
                        file_path=fpath,
                        git_blob_sha=blob_sha,
                        language=lang,
                    )
                )
                drafts = chunker.chunk_document(
                    ChunkInput(
                        file_path=fpath,
                        source_type="repo_file",
                        language=lang,
                        content_text=text_body,
                        title=fpath.rsplit("/", 1)[-1],
                        mime_type=mime,
                    ),
                    chunk_cfg,
                )
                vecs = embed_provider.embed_documents(
                    [(d.content, d.context_prefix) for d in drafts]
                )
                for idx, (draft, vec) in enumerate(zip(drafts, vecs, strict=True)):
                    canonical = build_document_embedding_input(
                        draft.content, context_prefix=draft.context_prefix
                    )
                    db.add(
                        DocumentChunk(
                            organization_id=org.id,
                            project_id=proj.id,
                            document_id=doc.id,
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
                            embedding_model=embed_provider.metadata.model_name,
                            embedding_model_revision=embed_provider.metadata.model_revision,
                            embedding_dim=768,
                            chunker_version=settings.ai_chunker_version,
                            embedding=vec,
                            metadata_json=dict(draft.metadata_json),
                        )
                    )

            doc_rb = doc_repo.create_uploaded_document(
                organization_id=org.id,
                project_id=proj.id,
                title="Webhook Runbook",
                file_path="docs/webhook-runbook.md",
                mime_type="text/markdown",
                language="markdown",
                raw_file_sha256=uuid.uuid4().hex + uuid.uuid4().hex,
                raw_file_size_bytes=len(doc_runbook.encode("utf-8")),
                raw_storage_key=f"orgs/{org.id}/projects/{proj.id}/runbook.md",
                status=DocumentStatus.INDEXED,
            )
            ver_rb = doc_repo.add_new_version(
                organization_id=org.id,
                project_id=proj.id,
                document_id=doc_rb.id,
                content_hash=uuid.uuid4().hex + uuid.uuid4().hex,
                content_text=doc_runbook,
                size_bytes=len(doc_runbook.encode("utf-8")),
                line_count=len(doc_runbook.splitlines()),
            )
            rb_drafts = chunker.chunk_document(
                ChunkInput(
                    file_path="docs/webhook-runbook.md",
                    source_type="uploaded_doc",
                    language="markdown",
                    content_text=doc_runbook,
                    title="Webhook Runbook",
                    mime_type="text/markdown",
                ),
                chunk_cfg,
            )
            rb_vecs = embed_provider.embed_documents(
                [(d.content, d.context_prefix) for d in rb_drafts]
            )
            for idx, (draft, vec) in enumerate(zip(rb_drafts, rb_vecs, strict=True)):
                canonical = build_document_embedding_input(
                    draft.content, context_prefix=draft.context_prefix
                )
                db.add(
                    DocumentChunk(
                        organization_id=org.id,
                        project_id=proj.id,
                        document_id=doc_rb.id,
                        document_version_id=ver_rb.id,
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
                        embedding_model=embed_provider.metadata.model_name,
                        embedding_model_revision=embed_provider.metadata.model_revision,
                        embedding_dim=768,
                        chunker_version=settings.ai_chunker_version,
                        embedding=vec,
                        metadata_json=dict(draft.metadata_json),
                    )
                )

            snap = oske_repo.record_snapshot_with_manifest(
                organization_id=org.id,
                project_id=proj.id,
                repository_id=repo.id,
                branch_name="main",
                commit_sha=commit_sha,
                tree_sha="b" * 40,
                expected_file_count=2,
                status=RepositorySnapshotStatus.COMPLETE,
                manifest_entries=manifest_entries,
            )
            run = oske_repo.create_analysis_run(
                organization_id=org.id,
                project_id=proj.id,
                repository_id=repo.id,
                snapshot_id=snap.id,
                parser_version=settings.oske_parser_version,
                grammar_fingerprint=parser_reg.grammar_fingerprint,
                started_at=datetime.now(UTC),
            )
            mf_rows = list(oske_repo.list_snapshot_manifest_with_versions(org.id, snap.id))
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
                for mf, ver in mf_rows
            ]
            graph_out = build_oske_graph(
                organization_id=org.id,
                project_id=proj.id,
                repository_id=repo.id,
                repository_full_name=repo.full_name,
                snapshot_id=snap.id,
                analysis_run_id=run.id,
                file_inputs=parse_inputs,
            )
            oske_repo.persist_entities_and_relationships(
                entities=graph_out.entities,
                relationships=graph_out.relationships,
            )
            run.status = CodeAnalysisStatus.COMPLETED.value
            run.completed_at = datetime.now(UTC)
            run.entities_count = len(graph_out.entities)
            run.relationships_count = len(graph_out.relationships)
            db.commit()

            # Verify stored 768-dim vectors cleanly in PostgreSQL
            stored_chunks = db.scalars(
                select(DocumentChunk).where(DocumentChunk.organization_id == org.id)
            ).all()
            assert len(stored_chunks) >= 3
            assert all(c.embedding_dim == 768 for c in stored_chunks)

            # Verify hybrid retrieval works with live Nomic embeddings
            retrieval = RetrievalService(db, settings=settings, embedding_provider=embed_provider)
            search_res = retrieval.search_project_knowledge(
                org,
                proj.id,
                query="Why does SignatureVerifier raise ERR_WEBHOOK_TIMESTAMP_SKEW?",
                limit=5,
                repository_id=repo.id,
                snapshot_id=snap.id,
            )
            assert len(search_res.evidence) >= 1
            assert any(ev.dense_rank is not None for ev in search_res.evidence)
            assert all(
                ev.organization_id == org.id and ev.project_id == proj.id
                for ev in search_res.evidence
            )

            # Unload Nomic before Qwen3 generation to keep 6 GB VRAM headroom clean
            _unload_ollama_model(
                settings.ai_ollama_base_url, settings.ai_embedding_model, is_embedding=True
            )

            # Run complete grounded LangGraph investigation
            outcome = run_investigation_graph(
                question=(
                    "Why might SignatureVerifier raise ERR_WEBHOOK_TIMESTAMP_SKEW, and how does "
                    "KeyRing provide secondary keys during rotation?"
                ),
                organization=org,
                retrieval_service=retrieval,
                llm_provider=llm_provider,
                scope=InvestigationScope(
                    organization_id=org.id,
                    project_id=proj.id,
                    repository_id=repo.id,
                    snapshot_id=snap.id,
                    source_scope="all",
                ),
                bounds=InvestigationBounds(
                    max_duration_seconds=180.0,
                    max_research_iterations=1,
                    max_retrieval_calls=4,
                    max_planner_queries=2,
                    max_evidence_items=8,
                    max_context_chars=6000,
                    max_agent_retries=1,
                ),
            )
            assert outcome.status in {"completed", "partial"}
            assert outcome.resolved_snapshot_id == snap.id
            assert len(outcome.evidence_catalog) >= 1
            assert outcome.execution_metadata["llm_model"] == settings.ai_llm_model
            for finding in outcome.findings:
                for cite in finding.validated_citations:
                    assert (
                        cite.repository_snapshot_id == snap.id or cite.source_type == "uploaded_doc"
                    )
                    assert cite.start_line >= 1 and cite.end_line >= cite.start_line
                if not finding.validated_citations:
                    assert finding.support_status in {
                        SupportClassification.UNSUPPORTED,
                        SupportClassification.CONTRADICTED,
                    }

            # Run unanswerable negative query to verify abstention / no fabricated supported claims
            neg_outcome = run_investigation_graph(
                question=(
                    "Which Redis Cluster failover Lua script configures Kafka consumer offsets?"
                ),
                organization=org,
                retrieval_service=retrieval,
                llm_provider=llm_provider,
                scope=InvestigationScope(
                    organization_id=org.id,
                    project_id=proj.id,
                    repository_id=repo.id,
                    snapshot_id=snap.id,
                    source_scope="all",
                ),
                bounds=InvestigationBounds(
                    max_duration_seconds=180.0,
                    max_research_iterations=1,
                    max_retrieval_calls=2,
                    max_planner_queries=2,
                    max_evidence_items=6,
                    max_context_chars=6000,
                    max_agent_retries=1,
                ),
            )
            assert neg_outcome.status in {"completed", "partial"}
            for finding in neg_outcome.findings:
                assert all(
                    "kafka" not in cite.file_path.lower() and "lua" not in cite.file_path.lower()
                    for cite in finding.validated_citations
                )
    finally:
        embed_provider.close()
        llm_provider.close()
        _unload_ollama_model(
            settings.ai_ollama_base_url, settings.ai_embedding_model, is_embedding=True
        )
        _unload_ollama_model(settings.ai_ollama_base_url, settings.ai_llm_model, is_embedding=False)
        if org_id is not None:
            with factory() as cleanup_db:
                cleanup_db.execute(delete(Organization).where(Organization.id == org_id))
                cleanup_db.commit()
