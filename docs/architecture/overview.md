# OpsPilot Architecture Index

This folder contains the architecture specifications for **OpsPilot**.

- [Product Specification & Overview](product-overview.md) — Product differentiation, implemented workflow, explicit MVP boundaries, and upcoming human-in-the-loop rules.
- [System Architecture](system-architecture.md) — Modular monolith structure, backend layer boundaries, Celery + durable PostgreSQL + SSE runtime flows, and technology stack.
- [AI & Orchestration Architecture](ai-architecture.md) — LangGraph investigation state machine, hybrid RAG (`pgvector` + FTS), Tree-sitter OSKE, MCP STDIO isolation, and offline evaluation (`app/ai/evaluation/`).
- [Ingestion, Storage & Workers](ingestion-and-workers.md) — GitHub sync, file/secret filtering, document parsing, `DocumentVersion` retention, and durable Celery dispatch.
- [Read-Only MCP Integration](mcp-integration.md) — Official Python MCP SDK STDIO server, `mcp_tokens` scoping, exposed read-only tools, and security invariants.
- [Frontend Architecture & Design System](frontend-architecture.md) — Visual design system, workspace screens, Investigation Workspace SSE flow, and React/TanStack Query/Zustand state model.
- [Database Design & Implementation Status](database-design.md) — Implemented tenant/RAG/OSKE/investigation/MCP schema (`9c8e1d4a7b55`) and pending Task 10 approval blueprints.
- [Security Architecture](security-architecture.md) — Threat model, multi-tenant isolation, prompt-injection defenses, secret handling, and approval-gated writes.

For architectural decisions, see [`docs/decisions/`](../decisions/).
