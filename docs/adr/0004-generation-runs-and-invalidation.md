# ADR 0004 — Generation runs and live invalidation

Accepted for the generation run increment.

## Context

An approval records intent. Its generation attempt needs an observable lifecycle, especially when users edit source while a preview is running or use more than one tab. Saved events must agree with published results and with the authorization in effect at publication time.

## Decision

For a saved project, start a generation run and append its initial event in the transaction that accepts the approval. Record pause and resume as changes to delivery. Commit a successful preview and its completion event together. Record cancellation and failure as terminal outcomes with bounded reasons. An explicit stop records cancellation by the user. Keep provider exception details out of the event records.

Keep the worker attached to its originating connection. Source changes send an invalidation command that cancels active work on that connection. Closing the connection cancels its active run. A transaction that supersedes the run's analysis or approval records cancellation and revokes its publication rights. Publishing checks the current run, analysis, and approval in the same transaction as the preview write.

Advance the SQLite schema to version 3 using additive migrations from versions 1 and 2. Preserve existing approvals and previews. Only new generation attempts produce run events.

## Consequences

History shows the latest 20 runs per project and up to 50 events per run, newest first. Reopen or refresh to see updates. A crash or failed storage write can leave the last committed state as running or paused. The operator can request a new run. Provider processing and billing follow provider behavior.

Invalidation covers the entire operation. Per-requirement scheduling, dependency-selective regeneration, and speculation remain subsequent work.
