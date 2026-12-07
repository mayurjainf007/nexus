# ADR 0002 — Durable local projects

Accepted for the durable project increment.

## Context

The workbench binds approvals to analyzed text and returns an inert multi-file preview. To resume a project after disconnecting, it needs the exact source, extracted candidates, approvals, and previews that the operator reviewed. Two tabs can share one saved project, so each write must verify the revision or approval it was based on.

## Decision

Add a versioned SQLite store, enabled only when the operator sets `NEXUS_DB_PATH`. Keep per-connection operation controls in memory. Save successful analyses as immutable revisions with original source and provenance. Use unchanged requirement IDs as the link between revisions. A new revision requires its own approval.

Record an approval when the user requests generation, so the selected requirements remain auditable if generation fails or is canceled. Save successful preview output against its exact approval. Commit an audit event in the same transaction as its associated record. Opening a project reads a consistent snapshot of its latest revision, approval, preview, and recent events.

Check expected revisions and approvals inside the transaction that writes the corresponding record. A stale request returns a conflict and the operator can reopen the project. Model calls run outside write transactions. Recheck the active revision and approval before publishing a completed async result.

## Consequences

The database is a local, single-operator store. Recovery restores saved records. Interrupted work must be requested again, and pending text edits or unsubmitted selection changes remain in the browser. A stable ID across revisions establishes a content match. Edited, split, and merged requirement lineage remains future work.

The file contains project data in plaintext and uses the operator's filesystem protections. Keep it out of version control and retain backups according to the project's needs. A future filesystem-apply increment must bind each reviewed plan to a managed Git base and handle updates independently of project persistence.
