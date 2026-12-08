# Verification and release

## Test strategy

| Layer | Evidence |
| --- | --- |
| Requirements unit tests | Fixtures cover mixed documents, source ranges, candidate kinds, duplicate statements, reorder and formatting stability, and changing canonical content. |
| Generation unit tests | Fixtures cover structured output, requirement links, coverage gaps, path safety, duplicate paths, and output bounds. |
| Provider contract tests | A fake structured-response client exercises valid responses, invalid provenance or file manifests, provider failures, and cancellation. Fake responses establish adapter behavior. Run an explicitly authorized provider smoke check for live model compatibility. |
| Protocol and acceptance tests | Start from user input through the normal application entry point. Verify approval before generation, stale and unknown selections, multi-file preview, traceability, cancellation, origin restrictions, and visible recovery from invalid messages. |
| Persistence and concurrency tests | Use an isolated SQLite database. Exercise optimistic conflicts, owner-private files on POSIX, transactional audit records, restart and reopen recovery, and approval-to-preview linkage after cancellation or provider failure. Exercise both temporary and durable workspaces. |
| Patch and migration tests | Check the exported diff against an isolated Git fixture. Exercise the review requirement, stale analysis or approval, managed base conflicts, and atomic commit of a file snapshot with its audit event. Migrate a version 1 database fixture and check that historical data remains accessible. |
| Generation run tests | Exercise start, pause, resume, stop, invalidation, disconnect, provider failure, and completion. Race preview publication against an analysis or approval committed in a second connection. Check atomic preview and completion persistence, event order, reload and refresh, and migration from versions 1 and 2. |
| Installation checks | Build a wheel, install it in an isolated environment, and assert the home page serves its packaged assets with the intended security headers. |
| Browser checks | Exercise keyboard navigation, selection and status changes, source and file rendering, and disconnect handling. Record browser and version when availability requires a manual or ad hoc run. |

M1 acceptance uses externally chosen documents and observes the public protocol or UI. Derive acceptance expectations from the approved requirements. Establish behavioral correctness of generated software through independent checks of those requirements.

For future generated-code validation, version acceptance tests independently of the generator. Attach test output, approved revision, artifact digest, evaluator version and isolation settings to every result. Track missing or stale evidence alongside failures.

## CI and delivery

GitHub Actions runs on pull requests and pushes to `main` using an offline test configuration and read-only repository permissions. Its gates run pytest on Python 3.11, 3.12, and 3.13 and build and install the wheel in a clean Python 3.12 environment for a packaged UI smoke check. Base releases on reviewed commits with passing checks. Merge through a reviewed pull request. Maintain a release record with its source commit, verification runs, and supported environment.

The first increment targets local installation. The delivery pipeline produces and verifies a wheel. Automated publishing and deployment are deferred until a release destination, environment promotion policy, and security review are in place. Capture the exact check results and any skipped live provider or browser checks in each pull request.

## Stacked pull requests

Review the durable projects change against `main`. While each parent is open, review structured patches against durable projects and generation runs against structured patches. Each change has its own acceptance gate.

Merge the parent first. If GitHub preserves the parent commits in `main`, retarget the child to `main` after fetching and verifying the diff. If the parent is squash merged, create an isolated local review branch from the child and rebase the child-only commits onto updated `main` using the original parent tip as the boundary. Review the resulting diff and commit list, then rerun its tests before updating the child review. Preserve unrelated commits and worktree changes throughout the branch update.
