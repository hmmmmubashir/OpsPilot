"""Version-pinned Hybrid Retrieval Engine (Dense pgvector + Lexical FTS + OSKE + RRF)."""

from app.ai.retrieval.benchmark import (
    DEFAULT_ABLATION_PROFILES,
    AblationProfile,
    build_default_hybrid_benchmark_fixture,
    evaluate_retrieval_ablations,
)
from app.ai.retrieval.dense import DenseRetriever
from app.ai.retrieval.evidence import EvidenceBuilder
from app.ai.retrieval.fusion import ReciprocalRankFusion
from app.ai.retrieval.lexical import LexicalRetriever
from app.ai.retrieval.models import (
    ChunkRowSnapshot,
    EligibleVersionContext,
    FusedChunkCandidate,
    LaneCandidate,
    LaneResult,
    LaneStatus,
    ResolvedRetrievalScope,
    RetrievalAllLanesFailedError,
    RetrievalError,
    RetrievalProjectNotFoundError,
    RetrievalRepositoryNotFoundError,
    RetrievalResult,
    RetrievalSnapshotIncompleteError,
    RetrievalSnapshotNotFoundError,
    RetrievalValidationError,
    RetrievedEvidence,
    SelectedAnalysisRun,
    SelectedSnapshotInfo,
    SourceScope,
)
from app.ai.retrieval.orchestrator import RetrievalOrchestrator
from app.ai.retrieval.scope_resolver import ScopeResolver
from app.ai.retrieval.structural import StructuralRetriever

__all__ = [
    "AblationProfile",
    "ChunkRowSnapshot",
    "DEFAULT_ABLATION_PROFILES",
    "DenseRetriever",
    "EligibleVersionContext",
    "EvidenceBuilder",
    "FusedChunkCandidate",
    "LaneCandidate",
    "LaneResult",
    "LaneStatus",
    "LexicalRetriever",
    "ReciprocalRankFusion",
    "ResolvedRetrievalScope",
    "RetrievalAllLanesFailedError",
    "RetrievalError",
    "RetrievalOrchestrator",
    "RetrievalProjectNotFoundError",
    "RetrievalRepositoryNotFoundError",
    "RetrievalResult",
    "RetrievalSnapshotIncompleteError",
    "RetrievalSnapshotNotFoundError",
    "RetrievalValidationError",
    "RetrievedEvidence",
    "ScopeResolver",
    "SelectedAnalysisRun",
    "SelectedSnapshotInfo",
    "SourceScope",
    "StructuralRetriever",
    "build_default_hybrid_benchmark_fixture",
    "evaluate_retrieval_ablations",
]
