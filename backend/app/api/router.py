"""Top-level API v1 router aggregation."""

from fastapi import APIRouter

from app.api.routes.approvals import (
    org_approvals_router,
    project_approvals_router,
)
from app.api.routes.auth import router as auth_router
from app.api.routes.code_structure import code_structure_router
from app.api.routes.documents import (
    project_documents_router,
    project_ingestion_jobs_router,
)
from app.api.routes.executions import project_executions_router
from app.api.routes.health import router as health_router
from app.api.routes.integrations import (
    github_callbacks_router,
    org_integrations_router,
)
from app.api.routes.investigations import investigations_router
from app.api.routes.knowledge import knowledge_router
from app.api.routes.mcp_tokens import mcp_tokens_router
from app.api.routes.organizations import router as organizations_router
from app.api.routes.projects import router as projects_router
from app.api.routes.repositories import (
    github_discovery_router,
    org_repositories_router,
    project_repositories_router,
)

api_router = APIRouter()
api_router.include_router(health_router)
api_router.include_router(auth_router)
api_router.include_router(organizations_router)
api_router.include_router(projects_router)
api_router.include_router(org_integrations_router)
api_router.include_router(github_callbacks_router)
api_router.include_router(github_discovery_router)
api_router.include_router(org_repositories_router)
api_router.include_router(project_repositories_router)
api_router.include_router(project_documents_router)
api_router.include_router(project_ingestion_jobs_router)
api_router.include_router(knowledge_router)
api_router.include_router(code_structure_router)
api_router.include_router(investigations_router)
api_router.include_router(mcp_tokens_router)
api_router.include_router(org_approvals_router)
api_router.include_router(project_approvals_router)
api_router.include_router(project_executions_router)
