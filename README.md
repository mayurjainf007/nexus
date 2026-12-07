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

Open http://127.0.0.1:3000. Nexus has no account system. Keep it bound to loopback; the application expects a loopback Host and the WebSocket checks the browser's Origin.

1. Paste or import a UTF-8 `.txt` or `.md` document up to 50,000 characters.
2. Analyze the document. Review each candidate alongside the quoted source and line range.
3. Select the candidates you approve and generate a project preview. Review the proposed files, claimed requirement links, and any approved requirements without links.
4. Pause or resume preview delivery, or stop the active operation. Stopping cancels local work. A provider may finish or charge for a request it already received.

Without an API key, a local English-language ruleset extracts explicit requirements and the preview shows an illustrative scaffold with all requirements uncovered. For model-assisted extraction and generation, set `OPENAI_API_KEY` in the server environment. `NEXUS_MODEL` defaults to `gpt-4.1-mini` and must support structured Chat Completions. In provider mode, analyzing sends the source document to the configured provider. Generation sends approved candidate text and IDs. Use nonconfidential input.

Requirement IDs derive from normalized wording. They survive reordering, line-number shifts, and supported formatting edits. Wording changes, including alternate model paraphrases, can produce new IDs. Analysis revisions and previews live in memory for the current connection. Editing the document requires a new analysis and approval in the workbench.

The preview shows proposed file contents. Nexus does not apply or execute generated code. Evidence quotes are checked against the source, and file links are checked against the approved IDs. Review semantic accuracy and behavior independently.

## Engineering

Run `python -m pytest -q` with the test extra installed. The tests exercise the local workflow and use mocked responses for model behavior. CI also builds and smoke-tests the wheel from outside the checkout.

- [Architecture and discipline responsibilities](docs/architecture.md)
- [Engineering backlog and acceptance criteria](docs/backlog.md)
- [Security model](docs/security.md)
- [Testing and release strategy](docs/verification.md)
- [Architecture decision record](docs/adr/0001-revision-bound-in-memory-previews.md)
