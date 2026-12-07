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

## Subsequent increments

| Milestone | Depends on | Deliverable | Acceptance gate |
| --- | --- | --- | --- |
| M2 — Durable projects and patches | M1 | Versioned source, explicit requirement lineage, persisted approvals, structured plans, and reviewable Git patches | Reopening a project restores the approved snapshot and audit history. An approved patch either applies in full to its reviewed base revision or reports a conflict with no partial write. |
| M3 — Continuous generation and steering | M2 | Run events, per-requirement generation, editable plans, dependency-aware cancellation and regeneration, and bounded speculative generation | Editing one requirement cancels work invalidated by reachable dependencies while eligible artifacts remain reusable. Approving a valid speculative result avoids duplicate work. Stale, canceled, and unapproved speculative output cannot publish to the active project. |
| M4 — Independent continuous validation | M2, then M3 for incremental validation | Separate evaluator, isolated workers, repeatable acceptance suites, and linked evidence | A seeded regression fails an independently authored acceptance check. The record names the exact input revision, artifact, evaluator, and outcome. Isolation checks demonstrate confinement and quota enforcement before enabling generated-code execution. |
| M5 — Architecture branches and engineering history | M2, M4 | Alternative design branches, architectural decision records, and comparison with validation evidence | Evaluate two branches against the same approved snapshot. Review their differences and recorded tradeoffs before selecting an outcome. Preserve an auditable history after selection. |
| M6 — Bidirectional traceability and drift | M2–M5 | Navigable requirement → decision → artifact → test lineage and revision-aware drift detection | Traverse links from a requirement to evidence and back. A source, artifact, or dependency change identifies impacted links and distinguishes missing, stale, and failing evidence. |

M1 establishes declared coverage. M2 adds durable trace links, and M4 adds independently supported coverage. Prioritize precision, recovery, and review quality before widening automation.
