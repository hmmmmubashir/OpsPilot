# ADR-0001: Modular Monolith & Initial Technology Foundation

- **Status**: Accepted
- **Date**: 2026-11-24

## Context

OpsPilot will evolve into a multi-capability AI platform involving repository indexing, hybrid RAG search, multi-agent LangGraph orchestration, MCP integrations, and human-in-the-loop approvals. Introducing distributed microservices or message brokers (e.g., Kafka) during initial setup would add operational overhead and slow down iteration without solving an immediate scaling bottleneck.

## Decision

1. **Modular Monolith Backend (Python 3.12 + FastAPI + Pydantic v2)**
   - Keep a single deployable backend service with strict internal package boundaries (`api`, `schemas`, `services`, `repositories`, `models`, `integrations`, `workers`, `ai`, `mcp`).
   - Isolate future AI and MCP logic inside `app/ai/` and `app/mcp/` so domain services and HTTP routes remain decoupled from LLM frameworks.

2. **Separated SPA Frontend (React + TypeScript + Vite + Tailwind CSS)**
   - Communicate exclusively over a typed REST API client (`src/services/apiClient.ts`) configured via `VITE_API_BASE_URL`.

3. **Local Infrastructure via Docker Compose (PostgreSQL 16 + pgvector, Redis 7)**
   - Use `pgvector/pgvector:pg16` so relational data and vector embeddings share one transactional database initially.
   - Use `redis:7-alpine` for future caching and background job brokering.

## Consequences

- **Positive**: Fast local setup, straightforward debugging, clear upgrade path to extract workers or services later if load demands it.
- **Negative**: Contributors must respect package boundaries (`AGENTS.md`) to prevent coupling between HTTP routes, persistence, and AI modules.
