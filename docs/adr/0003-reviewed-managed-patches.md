# ADR 0003 — Reviewed patches against managed file revisions

Accepted for the local patch increment.

## Context

A saved preview proposes file contents for an approved analysis. Applying those contents requires a separate decision against an exact file base. A second tab may supersede the analysis, approval, or base while review is open. The existing project database provides a transactional boundary for file revisions and audit history.

## Decision

Build a deterministic create and replace plan from the active saved preview and current SQLite file snapshot. The plan digest covers the base revision and content digest, file operations and their content digests, and unified diff. The service binds the exact plan served for review to the session's project, analysis, and approval. Export uses the same diff. Review does not write project state.

Accept apply only for the plan served on the current connection. In a write transaction, verify the analysis, approval, and managed base again, regenerate the plan, compare its digest, and append the new immutable file snapshot and audit event together. Return a conflict if the state changed and require a fresh review.

Extend the database from schema version 1 to version 2 with a transactional migration. Existing projects start with an empty managed file base and retain their saved analyses, approvals, and previews.

## Consequences

The operator can review or export the exact proposed changes. Apply is a database operation. Edits to external worktrees, Git ref changes, and execution are outside this boundary. The feature supports creates and replacements of bounded text files. The proposal can contain behavior that needs independent review. The offline generator continues to produce an illustrative scaffold.

Reconnecting discards the pending review and restores committed project data. Take a private backup before migrating so that the original database remains available to the earlier release.
