"""Application settings loaded from environment variables."""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, computed_field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import URL

SUPPORTED_SCHEMA_EMBEDDING_MODELS: frozenset[str] = frozenset(
    {
        "nomic-embed-text:v1.5",
        "nomic-ai/nomic-embed-text-v1.5",
    }
)


class Settings(BaseSettings):
    """Environment-driven configuration for the OpsPilot backend."""

    model_config = SettingsConfigDict(
        env_file=(".env", "../.env"),
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    app_name: str = "OpsPilot API"
    app_version: str = "0.1.0"
    app_env: Literal["development", "test", "staging", "production"] = "development"
    debug: bool = False
    api_v1_prefix: str = "/api/v1"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
    cors_origins: list[str] = Field(default_factory=lambda: ["http://127.0.0.1:5173"])

    # Database connection parameters (loaded from environment / .env)
    postgres_user: str = "opspilot"
    postgres_password: str = Field(default="", repr=False)
    postgres_db: str = "opspilot"
    postgres_test_db: str = "opspilot_test"
    postgres_host: str = "127.0.0.1"
    postgres_port: int = 5432

    # Optional explicit DSN overrides (useful in CI or specialized environments)
    database_url: str | None = Field(default=None, repr=False)
    test_database_url: str | None = Field(default=None, repr=False)

    # SQLAlchemy connection pool settings
    db_pool_size: int = Field(default=5, ge=1, le=100)
    db_max_overflow: int = Field(default=10, ge=0, le=100)
    db_pool_timeout: int = Field(default=30, ge=1, le=300)
    db_echo: bool = False

    # Redis settings (local rate limiting and future queue/pubsub)
    redis_host: str = "127.0.0.1"
    redis_port: int = 6379
    redis_db: int = 0

    # Celery worker & PostgreSQL-backed durable dispatcher settings
    celery_broker_db: int = Field(default=1, ge=0, le=15)
    celery_broker_url: str | None = Field(default=None, repr=False)
    celery_task_always_eager: bool = False
    celery_worker_concurrency: int = Field(default=2, ge=1, le=16)
    celery_task_soft_time_limit_seconds: int = Field(default=600, ge=30, le=7200)
    celery_task_time_limit_seconds: int = Field(default=660, ge=60, le=7200)
    ingestion_blob_concurrency: int = Field(default=4, ge=1, le=16)
    ingestion_db_batch_size: int = Field(default=50, ge=1, le=500)
    ingestion_dispatcher_poll_interval_seconds: float = Field(default=2.0, ge=0.2, le=60.0)
    ingestion_dispatcher_claim_ttl_seconds: int = Field(default=30, ge=5, le=600)
    ingestion_dispatch_reconcile_timeout_seconds: int = Field(default=60, ge=10, le=3600)
    ingestion_stale_job_timeout_seconds: int = Field(default=300, ge=30, le=7200)
    ingestion_tree_max_dirs: int = Field(default=500, ge=10, le=10000)
    ingestion_tree_max_entries: int = Field(default=20000, ge=100, le=100000)

    # Authentication & security settings
    auth_jwt_secret_key: str = Field(default="", repr=False)
    auth_csrf_secret_key: str = Field(default="", repr=False)
    auth_jwt_algorithm: str = "HS256"
    auth_jwt_issuer: str = "opspilot"
    auth_jwt_audience: str = "opspilot-api"
    auth_access_token_expire_minutes: int = Field(default=15, ge=1, le=60)
    auth_refresh_token_expire_days: int = Field(default=7, ge=1, le=90)
    auth_refresh_grace_seconds: int = Field(default=10, ge=0, le=60)
    auth_cookie_secure: bool = False
    auth_cookie_samesite: Literal["lax", "strict", "none"] = "lax"
    auth_access_cookie_name: str = "opspilot_access_token"
    auth_refresh_cookie_name: str = "opspilot_refresh_token"
    auth_csrf_cookie_name: str = "opspilot_csrf"
    auth_csrf_header_name: str = "X-CSRF-Token"

    # Rate limiting for authentication endpoints
    auth_rate_limit_enabled: bool = True
    auth_login_rate_limit: int = Field(default=10, ge=1, le=1000)
    auth_register_rate_limit: int = Field(default=5, ge=1, le=1000)
    auth_rate_limit_window_seconds: int = Field(default=60, ge=1, le=3600)

    # Frontend redirect base URL
    frontend_base_url: str = "http://127.0.0.1:5173"

    # GitHub App settings (least-privilege installation-based integration)
    github_app_id: str | None = None
    github_app_slug: str | None = None
    github_app_client_id: str | None = None
    github_app_client_secret: str | None = Field(default=None, repr=False)
    github_app_private_key: str | None = Field(default=None, repr=False)
    github_app_private_key_path: str | None = None
    github_app_setup_url: str = (
        "http://127.0.0.1:8000/api/v1/integrations/github/installation-callback"
    )
    github_app_oauth_callback_url: str = (
        "http://127.0.0.1:8000/api/v1/integrations/github/oauth-callback"
    )
    github_api_base_url: str = "https://api.github.com"
    github_oauth_base_url: str = "https://github.com"
    github_state_ttl_seconds: int = Field(default=600, ge=60, le=1800)
    github_http_timeout_seconds: float = Field(default=15.0, ge=1.0, le=60.0)

    # AES-256-GCM integration token/secret encryption (supports key rotation)
    integration_encryption_key: str | None = Field(default=None, repr=False)
    integration_encryption_previous_keys: list[str] = Field(default_factory=list, repr=False)

    # Local blob storage & repository/document ingestion bounds
    storage_backend: Literal["local"] = "local"
    storage_local_root: str = ".local_storage"
    ingestion_max_upload_bytes: int = Field(default=10 * 1024 * 1024, ge=1024)
    ingestion_max_pdf_pages: int = Field(default=500, ge=1, le=5000)
    ingestion_max_docx_uncompressed_bytes: int = Field(default=50 * 1024 * 1024, ge=1024)
    ingestion_max_repo_file_bytes: int = Field(default=262_144, ge=1024)
    ingestion_max_repo_files: int = Field(default=1500, ge=1, le=20_000)
    ingestion_max_repo_total_bytes: int = Field(default=25 * 1024 * 1024, ge=1024)
    ingestion_version_retention_limit: int = Field(default=5, ge=1, le=100)
    ingestion_preview_max_chars: int = Field(default=4000, ge=256, le=20_000)

    # AI local embedding & generation settings (zero-cost local inference)
    ai_embedding_provider: Literal["ollama", "fastembed", "deterministic"] = "ollama"
    ai_embedding_model: str = "nomic-embed-text:v1.5"
    ai_embedding_model_revision: str = "v1.5"
    ai_embedding_dim: int = Field(default=768, ge=768, le=768)
    ai_embedding_batch_size: int = Field(default=16, ge=1, le=256)
    ai_embedding_timeout_seconds: float = Field(default=30.0, ge=1.0, le=300.0)
    ai_embedding_concurrency: int = Field(default=1, ge=1, le=8)
    ai_embedding_cpu_fallback_enabled: bool = False
    ai_embedding_max_input_chars: int = Field(default=24_000, ge=256, le=128_000)
    ai_embedding_max_input_tokens: int = Field(default=8192, ge=128, le=8192)
    ai_chunker_version: str = "v1"
    ai_chunk_target_tokens: int = Field(default=500, ge=64, le=2000)
    ai_chunk_overlap_tokens: int = Field(default=75, ge=0, le=500)
    ai_chunk_max_tokens: int = Field(default=1000, ge=128, le=4096)
    ai_chunk_min_tokens: int = Field(default=40, ge=1, le=500)
    ai_auto_index_on_ingestion: bool = True
    oske_parser_version: str = "oske-ts-v1"
    oske_auto_analyze_on_sync: bool = True
    oske_max_file_bytes: int = Field(default=262_144, ge=1024, le=5_242_880)
    oske_max_ast_depth: int = Field(default=256, ge=16, le=2048)
    oske_max_ast_nodes: int = Field(default=150_000, ge=1000, le=2_000_000)
    oske_parse_timeout_seconds: float = Field(default=5.0, ge=0.5, le=60.0)
    ai_retrieval_rrf_k: int = Field(default=60, ge=1, le=1000)
    ai_retrieval_default_limit: int = Field(default=10, ge=1, le=50)
    ai_retrieval_max_limit: int = Field(default=30, ge=1, le=100)
    ai_retrieval_candidate_limit: int = Field(default=30, ge=5, le=200)
    ai_retrieval_max_query_chars: int = Field(default=1000, ge=16, le=8000)
    ai_retrieval_hnsw_iterative_scan: Literal["off", "relaxed_order", "strict_order"] = (
        "strict_order"
    )
    ai_retrieval_hnsw_ef_search: int = Field(default=64, ge=10, le=500)
    ai_retrieval_hnsw_max_scan_tuples: int = Field(default=20_000, ge=1000, le=200_000)
    ai_retrieval_sql_timeout_ms: int = Field(default=5000, ge=250, le=30_000)
    ai_retrieval_structural_seed_limit: int = Field(default=12, ge=1, le=50)
    ai_retrieval_structural_max_hops: int = Field(default=2, ge=1, le=2)
    ai_retrieval_structural_max_expanded: int = Field(default=40, ge=5, le=200)
    ai_retrieval_rate_limit: int = Field(default=60, ge=1, le=1000)
    ai_retrieval_rate_limit_window_seconds: int = Field(default=60, ge=1, le=3600)
    ai_ollama_base_url: str = "http://127.0.0.1:11434"
    ai_llm_provider: Literal["ollama", "fake"] = "ollama"
    ai_llm_model: str = "qwen3:4b-instruct"
    ai_llm_context_window: int = Field(default=4096, ge=1024, le=32_768)
    ai_llm_timeout_seconds: float = Field(default=60.0, ge=5.0, le=300.0)
    ai_llm_max_retries: int = Field(default=2, ge=0, le=5)
    ai_llm_temperature: float = Field(default=0.1, ge=0.0, le=1.0)
    ai_llm_max_output_tokens: int = Field(default=1024, ge=128, le=4096)

    # Bounded agentic investigation defaults (Task 09)
    investigation_max_duration_seconds: float = Field(default=180.0, ge=10.0, le=600.0)
    investigation_max_research_iterations: int = Field(default=2, ge=1, le=5)
    investigation_max_retrieval_calls: int = Field(default=8, ge=1, le=20)
    investigation_max_planner_queries: int = Field(default=4, ge=1, le=10)
    investigation_max_evidence_items: int = Field(default=16, ge=1, le=40)
    investigation_max_context_chars: int = Field(default=12_000, ge=1000, le=48_000)
    investigation_max_agent_retries: int = Field(default=1, ge=0, le=3)
    investigation_rate_limit: int = Field(default=20, ge=1, le=200)
    investigation_rate_limit_window_seconds: int = Field(default=60, ge=1, le=3600)
    investigation_sse_poll_interval_seconds: float = Field(default=0.5, ge=0.05, le=10.0)
    investigation_sse_heartbeat_seconds: float = Field(default=15.0, ge=0.1, le=60.0)
    investigation_sse_max_stream_seconds: float = Field(default=300.0, ge=1.0, le=900.0)
    investigation_sse_batch_limit: int = Field(default=100, ge=10, le=500)

    # MCP credential and STDIO read-only integration limits
    mcp_token_default_ttl_days: int = Field(default=30, ge=1, le=90)
    mcp_token_max_ttl_days: int = Field(default=90, ge=1, le=90)
    mcp_token_max_per_user_per_project: int = Field(default=20, ge=1, le=50)
    mcp_token_rate_limit: int = Field(default=30, ge=1, le=200)
    mcp_token_rate_limit_window_seconds: int = Field(default=60, ge=1, le=3600)
    mcp_tool_timeout_seconds: float = Field(default=20.0, ge=1.0, le=120.0)
    mcp_max_search_limit: int = Field(default=10, ge=1, le=10)
    mcp_max_list_limit: int = Field(default=20, ge=1, le=20)
    mcp_max_graph_depth: int = Field(default=2, ge=1, le=2)
    mcp_max_snippet_chars: int = Field(default=2000, ge=200, le=8000)

    # Human-in-the-loop Action Governance limits (Task 10)
    approval_default_ttl_hours: int = Field(default=72, ge=1, le=720)
    approval_max_ttl_hours: int = Field(default=720, ge=1, le=2160)
    approval_max_files_per_proposal: int = Field(default=20, ge=1, le=100)
    approval_max_file_bytes: int = Field(default=262_144, ge=1024, le=1_048_576)
    approval_max_total_bytes: int = Field(default=1_048_576, ge=4096, le=5_242_880)
    approval_max_diff_bytes: int = Field(default=524_288, ge=1024, le=2_097_152)
    approval_max_description_chars: int = Field(default=8_000, ge=100, le=32_000)
    approval_rate_limit: int = Field(default=30, ge=1, le=300)
    approval_rate_limit_window_seconds: int = Field(default=60, ge=1, le=3600)
    execution_rate_limit: int = Field(default=15, ge=1, le=200)
    execution_rate_limit_window_seconds: int = Field(default=60, ge=1, le=3600)
    execution_max_attempts: int = Field(default=3, ge=1, le=5)
    execution_branch_prefix: str = "opspilot/proposal"

    @model_validator(mode="after")
    def validate_embedding_compatibility(self) -> "Settings":
        """Enforce 768-dim schema compatibility and Nomic 8,192-token context limit."""
        if self.ai_embedding_dim != 768:
            raise ValueError(
                f"ai_embedding_dim must be 768 to match document_chunks VECTOR(768); "
                f"got {self.ai_embedding_dim}."
            )
        if self.ai_embedding_max_input_tokens > 8192:
            raise ValueError(
                f"ai_embedding_max_input_tokens ({self.ai_embedding_max_input_tokens}) exceeds "
                "nomic-embed-text:v1.5 maximum context limit of 8192 tokens."
            )
        if self.ai_embedding_model not in SUPPORTED_SCHEMA_EMBEDDING_MODELS:
            supported = ", ".join(sorted(SUPPORTED_SCHEMA_EMBEDDING_MODELS))
            raise ValueError(
                f"Unsupported ai_embedding_model {self.ai_embedding_model!r} for 768-dim "
                f"schema. Supported models: {supported}."
            )
        if (
            self.ai_embedding_provider == "ollama"
            and self.ai_embedding_model != "nomic-embed-text:v1.5"
        ):
            raise ValueError(
                "Ollama embedding provider must use 'nomic-embed-text:v1.5' in Milestone 1."
            )
        if self.ai_chunk_min_tokens > self.ai_chunk_target_tokens:
            raise ValueError("ai_chunk_min_tokens cannot exceed ai_chunk_target_tokens.")
        if self.ai_chunk_target_tokens > self.ai_chunk_max_tokens:
            raise ValueError("ai_chunk_target_tokens cannot exceed ai_chunk_max_tokens.")
        if self.ai_chunk_overlap_tokens >= self.ai_chunk_target_tokens:
            raise ValueError("ai_chunk_overlap_tokens must be smaller than ai_chunk_target_tokens.")
        if self.ai_chunk_max_tokens + 256 > self.ai_embedding_max_input_tokens:
            raise ValueError(
                "ai_chunk_max_tokens leaves insufficient headroom for embedding prefix tokens."
            )
        return self

    @computed_field  # type: ignore[prop-decorator]
    @property
    def resolved_celery_broker_url(self) -> str:
        """Return explicit Celery Redis broker URL targeting an isolated Redis DB index."""
        if self.celery_broker_url:
            return self.celery_broker_url
        return f"redis://{self.redis_host}:{self.redis_port}/{self.celery_broker_db}"

    @computed_field  # type: ignore[prop-decorator]
    @property
    def resolved_storage_root(self) -> Path:
        """Resolve local storage path consistently across API & Celery worker processes."""
        raw = Path(self.storage_local_root)
        if raw.is_absolute():
            return raw.resolve()
        backend_root = Path(__file__).resolve().parents[2]
        return (backend_root / raw).resolve()

    def build_database_url(self, database_name: str) -> URL:
        """Build a PostgreSQL psycopg connection URL safely without string interpolation."""
        return URL.create(
            drivername="postgresql+psycopg",
            username=self.postgres_user,
            password=self.postgres_password or None,
            host=self.postgres_host,
            port=self.postgres_port,
            database=database_name,
        )

    @computed_field  # type: ignore[prop-decorator]
    @property
    def sqlalchemy_database_url(self) -> str | URL:
        """Return the primary application SQLAlchemy connection target."""
        if self.database_url:
            return self.database_url
        return self.build_database_url(self.postgres_db)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def sqlalchemy_test_database_url(self) -> str | URL:
        """Return the isolated test database SQLAlchemy connection target."""
        if self.test_database_url:
            return self.test_database_url
        return self.build_database_url(self.postgres_test_db)


@lru_cache
def get_settings() -> Settings:
    """Return a cached Settings instance."""
    return Settings()
