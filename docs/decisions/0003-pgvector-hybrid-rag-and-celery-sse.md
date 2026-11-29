# ADR-0003: PostgreSQL pgvector Hybrid RAG, Celery Workers & SSE Streaming

- **Status**: Accepted
- **Date**: 2026-11-25

## Context

OpsPilot must store relational SaaS entities alongside vector embeddings, index large repositories and documents asynchronously, and stream multi-agent progress live to the Investigation Workspace without introducing premature distributed infrastructure.

## Decision

1. **PostgreSQL 16 + `pgvector` for Hybrid Retrieval**:
   - Store relational entities and `document_chunks` embeddings in a single PostgreSQL database rather than operating a separate vector store (e.g., Qdrant/Pinecone) during MVP.
   - Combine `pgvector` cosine similarity with PostgreSQL `tsvector` lexical search so both semantic concepts and exact symbol names/error codes are retrieved accurately with strict SQL tenant filters (`organization_id`, `project_id`).
2. **Celery + Redis for Background Processing**:
   - Offload repository cloning/syncing, chunking/embedding, and long-running LangGraph investigations to Celery workers backed by Redis.
3. **Server-Sent Events (SSE) for Live Investigation Updates**:
   - Stream one-way real-time investigation progress from FastAPI to React over SSE (`EventSource`) backed by Redis Pub/Sub and persisted DB state replay, avoiding full-duplex WebSocket complexity where client updates are REST mutations.

## Consequences

- **Positive**: Single transactional database for relational + vector + tenant constraints; simple reconnection semantics with SSE; clean operational footprint with Docker Compose.
- **Negative**: At massive vector scale (tens of millions of chunks per tenant), dedicated vector indexing or read replicas may later be required.
