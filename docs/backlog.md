# Engineering backlog

Deliver vertical increments through the browser and server. Each pull request should tie its changes to acceptance criteria, show the checks that ran, and document remaining limitations. Milestone IDs identify program work and are separate from the identifiers extracted from user documents.

## M1 — Requirement approval and project preview

| Acceptance | Condition |
| --- | --- |
| M1.1 | Analyze a Markdown brief containing headings, prose, lists, and functional and constraint statements. Returned candidates can be traced to supporting text in the submitted brief. Provider proposals with invalid source references fail visibly. |
| M1.2 | Insert an unrelated statement and reorder existing statements. Retained candidates with the same canonical content keep their IDs and point to the current source lines. |
| M1.3 | Select a subset of requirements and generate from that analysis revision. Reject unknown, empty, and stale selections without starting provider generation. |
| M1.4 | Preview at least two files. In provider mode, preserve valid declared links to approved requirements and reject unsafe paths and dangling references. Surface approved requirements the result leaves uncovered. Preview content remains inert. |
| M1.5 | Operate offline without credentials. Show the status of analysis, approval, and generation. The offline preview reports its illustrative scope, and output carries an unverified status. |
| M1.6 | Pause delivery, resume, and stop. Cancel in-flight work when its session closes. A stopped run cannot publish a new result. Errors allow the operator to recover and retry within the session. |
| M1.7 | Install a built wheel into a clean environment and serve the workbench from its included assets. |

## M2a — Durable local projects

| Acceptance | Condition |
| --- | --- |
| M2a.1 | Start without storage configuration and complete the M1 workflow in a temporary connection. When a database path is set, create and reopen projects from the workbench. |
| M2a.2 | Analyze two versions of one document. Preserve the original source, candidates, and source positions for each committed revision. Retain IDs of unchanged requirements across revisions and require a separate approval for each revision. |
| M2a.3 | On explicit generation, record the selected IDs against the current revision. A successful preview is linked to that exact approval. A canceled or failed run keeps its approval and has no saved preview. |
| M2a.4 | Close the connection and reopen the project after restarting the application. Restore the latest saved revision, its newest approval and corresponding preview if available, and recent activity. Unsaved edits remain outside the durable project record. |
| M2a.5 | Open the same project in two tabs. After one commits a new revision, the stale tab receives a conflict on a conflicting write and can reopen to continue. An in-flight generation cannot publish after the approved state has been superseded. |
| M2a.6 | Keep stored data private to the local operator and version records in SQLite. A failed transaction leaves its record and associated audit event uncommitted. |

## M2b — Reviewed plans and patches

| Acceptance | Condition |
| --- | --- |
| M2b.1 | Review a saved preview as create or replace operations and download its diff. Review and download leave the managed file revision unchanged. Verify the exported diff against a matching Git fixture. |
| M2b.2 | Apply the exact plan served for review on the current connection. Record the new file snapshot and activity event together, linked to the analysis and approval that produced the preview. Confirm the applied state on reopen. |
| M2b.3 | Change the analysis, approval, or managed base after review. Reject a stale apply and keep the project file history consistent. Recover by reopening the project and reviewing a fresh plan. |
| M2b.4 | Reject conflicting paths, unsupported content, oversized output, and no-op plans. Keep patch application within the project database. |
| M2b.5 | Open a version 1 database with saved project history. Upgrade it to version 2 and restore existing records with an empty managed file base. |

## M3a — Generation runs and live invalidation

| Acceptance | Condition |
| --- | --- |
| M3a.1 | Start generation for a saved project. Commit the run's start event and exact approval together. Record pause and resume as delivery controls. Commit the completed event and preview together. |
| M3a.2 | Stop generation, edit the source mid-run, or close the connection. Record one terminal event for active durable work and reject later publication from that run. Record generation failure with a bounded reason. |
| M3a.3 | Save a newer analysis or accept a newer approval in a second tab. Revoke the superseded run and prevent its preview from publishing if the superseding transaction wins. |
| M3a.4 | Reopen or refresh a saved project and inspect recent runs and their recorded event order. Complete the temporary workflow with live invalidation and no durable records. |
| M3a.5 | Migrate version 1 and 2 databases, preserving approval, preview, and applied file history. Start recording run events with new generation requests. |

## Subsequent increments

| Milestone | Depends on | Deliverable | Acceptance gate |
| --- | --- | --- | --- |
| M3b — Dependency-aware generation and steering | M3a | Per-requirement generation, editable plans, dependency-aware cancellation and regeneration, and bounded speculative generation | Editing one requirement cancels work invalidated by reachable dependencies while eligible artifacts remain reusable. Approving a valid speculative result avoids duplicate work. Stale, canceled, and unapproved speculative output cannot publish to the active project. |
| M4 — Independent continuous validation | M2b, then M3b for incremental validation | Separate evaluator, isolated workers, repeatable acceptance suites, and linked evidence | A seeded regression fails an independently authored acceptance check. The record names the exact input revision, artifact, evaluator, and outcome. Isolation checks demonstrate confinement and quota enforcement before enabling generated-code execution. |
| M5 — Architecture branches and engineering history | M2b, M4 | Alternative design branches, architectural decision records, and comparison with validation evidence | Evaluate two branches against the same approved snapshot. Review their differences and recorded tradeoffs before selecting an outcome. Preserve an auditable history after selection. |
| M6 — Bidirectional traceability and drift | M2a–M5 | Navigable requirement → decision → artifact → test lineage, explicit requirement edit/split/merge decisions, and revision-aware drift detection | Traverse links from a requirement to evidence and back. A source, artifact, or dependency change identifies impacted links and distinguishes missing, stale, and failing evidence. |

M1 establishes declared coverage, M2a adds durable trace links, and M4 adds independently supported coverage. Prioritize precision, recovery, and review quality before widening automation.
