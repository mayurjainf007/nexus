# ADR 0001 — Revision-bound, in-memory previews

Accepted for the first MVP increment. [ADR 0002](0002-durable-local-projects.md) adds optional project persistence.

## Context

The starter assigned requirements by line order and immediately streamed a single source file to the browser. Reordering input could move an ID to a different statement, making that ID unsuitable for approval or traceability. Streaming raw tokens also makes it difficult to validate file boundaries and coverage before showing a result.

The first increment targets one operator running a local application and working with one active input per browser connection. Text and Markdown are the supported document types. Provider-assisted extraction may paraphrase or omit candidates, and operating without credentials still needs to support review of the workflow.

## Decision

Assign deterministic IDs from canonical requirement content on the server. Keep source line ranges and their supporting quotes with the candidate. In a session, bind approved IDs to a specific analysis revision and resolve them against that snapshot. Accept model proposals only after schema and provenance checks. Give the offline rules and preview an explicit mode so users can judge their limitations.

Return generation as a structured preview after validation of paths and requirement references. The preview sits outside the workspace and execution environment. Keep the dependency surface small with the existing FastAPI process, a browser UI, and in-memory session state.

## Consequences

A retained statement keeps its ID as input lines move, and its provenance reflects the newly analyzed input. Conceptually equivalent paraphrases may receive different IDs, and identical canonical statements can share an ID with multiple source spans. Future persistence must scope identities to projects and record explicit edits, splits, and merges.

A complete preview can be checked as one artifact, with the tradeoff that source arrives after the response is assembled. A lost connection ends that workspace session. Provider extraction can produce different candidate wording across runs, even with identical input. Reproducible evaluations therefore need to record provider, model, prompt, and test fixture versions.

Stable snapshots and preview metadata are prerequisites for atomic patches, dependency-aware job scheduling, and validation evidence. Add durability and sandboxed workers as separate increments with their own acceptance gates.
