import asyncio
import json
from types import SimpleNamespace

import pytest

from nexus.core import MAX_DOCUMENT_CHARS, MAX_REQUIREMENTS, analyze_requirements, extract_requirements


def test_offline_extraction_classifies_requirements_and_preserves_literal_source():
    document = """# Audit requirements

This section describes the current system.

- Authenticate users

The service must store an audit record for each
  configuration change. The API must respond within 100 ms.

> We should discuss who owns alerting.

```text
Never execute this example.
```

Should the dashboard include an alert history?
"""

    login, audit, latency = extract_requirements(document)

    assert (login.text, login.kind) == ("Authenticate users", "functional")
    assert (audit.text, audit.kind) == (
        "The service must store an audit record for each configuration change.",
        "functional",
    )
    assert (latency.text, latency.kind) == ("The API must respond within 100 ms.", "constraint")
    assert audit.sources[0].model_dump() == {
        "start_line": 7,
        "end_line": 8,
        "quote": "The service must store an audit record for each\n  configuration change.",
    }
    assert latency.sources[0].start_line == latency.sources[0].end_line == 8


def test_ids_survive_reordering_insertions_wrapping_and_markdown_with_deduplication():
    original = {r.text: r.id for r in extract_requirements("1. Authenticate users\n2. Record audit events")}
    revised = """# Updated

- Record **audit** events.
- Limit retries to 3.
- Authenticate
  users
- Authenticate users.
"""

    audit, retries, login = extract_requirements(revised)

    assert audit.id == original["Record audit events"]
    assert login.id == original["Authenticate users"]
    assert retries.id not in original.values()
    assert [span.start_line for span in login.sources] == [5, 7]
    assert [span.quote for span in login.sources] == ["Authenticate\n  users", "Authenticate users."]


def test_code_literals_are_kept_when_normalizing_text_for_ids():
    first, second = extract_requirements("- Store `A.  B`\n- Store `A. B`")

    assert first.text == "Store `A.  B`"
    assert second.text == "Store `A. B`"
    assert first.id != second.id


def test_empty_and_context_only_documents_have_no_requirements():
    assert extract_requirements(" \n") == []
    assert extract_requirements("# Notes\n\nExisting data is retained.") == []


def test_limits_reject_input_instead_of_truncating():
    with pytest.raises(ValueError, match="at most"):
        extract_requirements("a" * (MAX_DOCUMENT_CHARS + 1))
    with pytest.raises(ValueError, match=f"more than {MAX_REQUIREMENTS}"):
        extract_requirements(
            "\n".join(f"- Store item {i}" for i in range(MAX_REQUIREMENTS + 1))
        )


class FakeCompletions:
    def __init__(self, candidates, refusal=None):
        self.candidates = candidates
        self.refusal = refusal
        self.call = None

    async def parse(self, **kwargs):
        self.call = kwargs
        parsed = (
            None
            if self.refusal
            else kwargs["response_format"].model_validate({"candidates": self.candidates})
        )
        message = SimpleNamespace(parsed=parsed, refusal=self.refusal)
        return SimpleNamespace(choices=[SimpleNamespace(message=message)])


def _fake_client(candidates, refusal=None):
    completions = FakeCompletions(candidates, refusal)
    return SimpleNamespace(chat=SimpleNamespace(completions=completions))


def _candidate(*sources):
    return {
        "text": "Keep customer records for seven years.",
        "kind": "constraint",
        "sources": list(sources),
    }


def _span(start, end, quote):
    return {"start_line": start, "end_line": end, "quote": quote}


def test_model_extraction_keeps_data_in_user_message_and_verifies_repeated_sources():
    quote = "Customer records are kept for seven years"
    document = f"# Policy\r\n\r\n- {quote}.\r\n\r\n{quote}."
    client = _fake_client([_candidate(_span(5, 5, quote)), _candidate(_span(3, 3, quote))])

    requirement, = asyncio.run(analyze_requirements(document, client=client, model="structured-model"))

    request = client.chat.completions.call
    assert request["model"] == "structured-model"
    assert request["max_completion_tokens"] > 0
    assert [message["role"] for message in request["messages"]] == ["system", "user"]
    assert document.replace("\r\n", "\n") not in request["messages"][0]["content"]
    assert json.loads(request["messages"][1]["content"])["document"] == document.replace("\r\n", "\n")
    assert requirement.id.startswith("REQ-")
    assert requirement.kind == "constraint"
    assert [source.model_dump() for source in requirement.sources] == [
        _span(3, 3, quote),
        _span(5, 5, quote),
    ]


@pytest.mark.parametrize(
    "source",
    [
        _span(1, 1, "records are kept for seven years"),
        _span(2, 2, "records are kept for six years"),
        _span(1, 2, "records are kept for seven years"),
        _span(0, 2, "# Policy\nCustomer"),
        _span(2, 2, " "),
    ],
)
def test_model_extraction_rejects_unverifiable_sources(source):
    client = _fake_client([_candidate(source)])

    with pytest.raises(ValueError, match="source"):
        asyncio.run(analyze_requirements("# Policy\nCustomer records are kept for seven years.", client=client))


def test_model_refusal_returns_an_error_instead_of_falling_back():
    client = _fake_client([], refusal="Cannot analyze")

    with pytest.raises(ValueError, match="structured extraction"):
        asyncio.run(analyze_requirements("Retain audit records.", client=client))
