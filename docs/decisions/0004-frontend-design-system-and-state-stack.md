# ADR-0004: Frontend Design System, State Management & Co-Development Strategy

- **Status**: Accepted
- **Date**: 2026-11-25

## Context

OpsPilot is a developer-focused SaaS where clarity of evidence, code citations, live agent visibility, and human approval UX are core to product trust. Leaving the frontend until after all backend phases causes integration drift and rushed UI states.

## Decision

1. **Design & Component Stack**:
   - Use **Tailwind CSS** + **shadcn/ui** + **Lucide React** for accessible, composable developer UI primitives.
   - Use **Framer Motion** for restrained panel/step transitions and **Recharts** for evaluation and token/latency telemetry visualizations.
2. **State Separation**:
   - Use **TanStack Query** as the single source of truth for REST server state and caching.
   - Use **Zustand** minimally for cross-route client UI state (active workspace/project selection, inspector drawer state).
3. **Parallel Incremental Delivery**:
   - Build real frontend screens and typed `src/services/` clients in lockstep with each backend task—never using fabricated live activity or hardcoded demo data in completed features.

## Consequences

- **Positive**: End-to-end vertical slices stay testable throughout development, and every completed workflow exposes real backend behavior with proper loading, empty, error, and success states.
- **Negative**: Each milestone requires both API and UI verification before completion.
