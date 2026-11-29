# OpsPilot Architecture Index

This folder contains the architecture specifications for **OpsPilot**.

- [Product Specification & Overview](product-overview.md) — Product differentiation, MVP workflow, explicit MVP boundaries, and human-in-the-loop rules.
- [System Architecture](system-architecture.md) — Modular monolith structure, backend layer boundaries, Celery + Redis + SSE runtime flows, and technology stack.
- [AI & Orchestration Architecture](ai-architecture.md) — LangGraph 6-agent pipeline, hybrid RAG (`pgvector` + lexical search), MCP tool isolation, and Langfuse evaluation.
- [Frontend Architecture & Design System](frontend-architecture.md) — Visual design system, 8 core screens, Investigation Workspace design, and React/TanStack Query/Zustand state model.
- [Conceptual Database Design](database-design.md) — 16 core entities, ownership boundaries, relationships, and constraints.
- [Security Architecture](security-architecture.md) — Threat model, multi-tenant isolation, prompt-injection defenses, secret handling, and approval-gated writes.

For architectural decisions, see [`docs/decisions/`](../decisions/).
