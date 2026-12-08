# Nexus IDE

Nexus is a requirements-driven engineering workbench. Import a requirements document, review evidence for each candidate, and choose which requirements a multi-file software preview should address.

## Run locally

Python 3.11 or newer is required.

```sh
python -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[test]'
python -m uvicorn nexus.app:app --host 127.0.0.1 --port 3000 --ws-max-size 700000
```

Open http://127.0.0.1:3000. Nexus is designed for one local operator. Keep it bound to loopback. The application checks the loopback Host and the browser's WebSocket Origin.

1. Paste or import a UTF-8 `.txt` or `.md` document up to 50,000 characters.
2. Analyze the document. Review each candidate alongside the quoted source and line range.
3. Select the candidates you approve and generate a project preview. Review the proposed files, claimed requirement links, and any approved requirements without links.
4. Pause or resume preview delivery, or stop the active operation. Stopping cancels local work. A provider may finish or charge for a request it already received.

Without an API key, a local English-language ruleset extracts explicit requirements and the preview shows an illustrative scaffold with all requirements uncovered. For model-assisted extraction and generation, set `OPENAI_API_KEY` in the server environment. `NEXUS_MODEL` defaults to `gpt-4.1-mini` and must support structured Chat Completions. In provider mode, analyzing sends the source document to the configured provider. Generation sends approved candidate text and IDs. Use nonconfidential input.

Requirement IDs derive from normalized wording. They survive reordering, line-number shifts, and supported formatting edits. Wording changes, including alternate model paraphrases, can produce new IDs. Editing the document requires a new analysis and approval in the workbench.

The preview displays proposed file contents as inert text. Evidence quotes are checked against the source, and file links are checked against the approved IDs. Review semantic accuracy and behavior independently.

## Save projects locally

By default the workbench keeps analysis and previews in memory for the current connection. The commands below create a private directory and enable durable projects.

```sh
mkdir -p -m 700 .nexus
NEXUS_DB_PATH=.nexus/projects.sqlite3 python -m uvicorn nexus.app:app --host 127.0.0.1 --port 3000 --ws-max-size 700000
```

Under **Local projects**, create or open a project. A completed analysis saves the source, candidates, and provenance as an immutable revision. **Generate preview** records the selected requirements against that revision. Completed previews are saved against the exact approval that produced them. On reopening, Nexus restores the latest saved analysis, its newest approval and any preview for that approval, and recent history. Use **Temporary workspace** to return to the in-memory workflow.

An interrupted analysis leaves the saved revision unchanged. An interrupted generation keeps the accepted approval without a preview. Any earlier previews remain in the database under their original approval. Edits made in the source editor before analysis and checkbox selections before generation remain in the browser.

When another tab has updated the project, reopen it to load the saved version. The workbench prompts before replacing unsaved changes. Unchanged requirement IDs provide the link between saved revisions. Changed wording may appear under a new ID. Review and approve each new revision separately.

The SQLite file stores source text, requirement quotes, approvals, generated previews, and applied file snapshots in plaintext. Keep the database and backups private. The example `.nexus/` folder is ignored by Git. The operator manages retention at the database-file level. See [the security model](docs/security.md) for storage and backup details.

## Review and apply a patch

1. Generate a preview in a saved project. In offline mode the proposed files remain an illustrative scaffold.
2. Select **Review patch** in **File preview** to compare the saved preview with the project's current file snapshot. Review the create and replace operations, requirement links, and unified diff. Preparing a patch is read-only. **Download .patch** exports the diff for separate Git review against a matching base.
3. Select **Apply to project** to commit the reviewed changes as a new SQLite file revision and record an activity event. This action changes only the local project database. Generated contents stay inert.

After reloading, reopening a project, or receiving a conflict, review a fresh patch against the current snapshot before applying. The managed snapshot supports up to 120 files. Each file is limited to 24,000 characters, and the snapshot and diff each have a 600,000-character limit.

Opening a version 1 database with this release migrates it to version 2 and preserves the existing history. Save a private backup before upgrading. To open the projects in a version 1 release again, use that backup.

## Engineering

Run `python -m pytest -q` with the test extra installed and Git on your path. The tests exercise the local workflow and use mocked responses for model behavior. CI also builds and smoke-tests the wheel from outside the checkout.

- [Architecture and discipline responsibilities](docs/architecture.md)
- [Engineering backlog and acceptance criteria](docs/backlog.md)
- [Security model](docs/security.md)
- [Testing and release strategy](docs/verification.md)
- [ADR 0001 on revision-bound previews](docs/adr/0001-revision-bound-in-memory-previews.md)
- [ADR 0002 on durable local projects](docs/adr/0002-durable-local-projects.md)
- [ADR 0003 on reviewed patches](docs/adr/0003-reviewed-managed-patches.md)
