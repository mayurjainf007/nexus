"""Acceptance tests for the local Nexus workbench protocol."""

import asyncio
from queue import Queue
from threading import Event

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

import nexus.app as nexus_app
from nexus.generation import generate_project

ORIGIN = "http://localhost:8000"
STREAM = "ws://localhost:8000/stream"
RECEIPT = "The checkout service must issue a receipt."
AUDIT = "The checkout service must record a timestamp for completed orders."


@pytest.fixture
def client(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    with TestClient(nexus_app.app, base_url=ORIGIN) as test_client:
        yield test_client


def connect(client):
    return client.websocket_connect(STREAM, headers={"origin": ORIGIN})


def expect_status(socket, state, operation):
    message = socket.receive_json()
    assert message["type"] == "status", message
    assert message["state"] == state, message
    assert message["operation"] == operation, message
    return message


def expect_error(socket, code, operation=None):
    message = socket.receive_json()
    assert message["type"] == "error", message
    assert message["code"] == code, message
    assert message.get("operation") == operation, message
    return message


def analyze(socket, document):
    socket.send_json({"action": "analyze", "document": document})
    expect_status(socket, "analyzing", "analysis")
    message = socket.receive_json()
    assert message["type"] == "requirements", message
    assert message["revision"], message
    return message


def request_generation(socket, revision, ids):
    socket.send_json({"action": "start", "revision": revision, "requirement_ids": ids})


def expect_generation(socket, revision):
    message = socket.receive_json()
    assert message["type"] == "generation", message
    assert message["revision"] == revision
    return message["result"]


def test_local_workbench_review_and_preview(client):
    response = client.get("/")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert "Nexus" in response.text

    with connect(client) as socket:
        ready = socket.receive_json()
        assert ready["type"] == "ready"
        assert ready["mode"] == "demo"
        assert ready["document_limit"] == 50_000

        original = analyze(socket, f"# Checkout\n\n- {RECEIPT}\n- {AUDIT}")
        assert len(original["items"]) == 2
        receipt = next(item for item in original["items"] if "receipt" in item["text"])
        source = receipt["sources"][0]
        assert (source["start_line"], source["end_line"]) == (3, 3)
        assert RECEIPT in source["quote"]

        reordered = analyze(socket, f"# Checkout\n\n- {AUDIT}\n- {RECEIPT}")
        assert reordered["revision"] != original["revision"]
        assert {item["id"] for item in reordered["items"]} == {
            item["id"] for item in original["items"]
        }

        request_generation(socket, original["revision"], [receipt["id"]])
        expect_error(socket, "stale_revision")

        request_generation(socket, reordered["revision"], [receipt["id"], receipt["id"]])
        expect_error(socket, "invalid_approval")

        request_generation(socket, reordered["revision"], [receipt["id"]])
        expect_status(socket, "generating", "generation")
        result = expect_generation(socket, reordered["revision"])
        assert result["mode"] == "demo"
        assert len({file["path"] for file in result["files"]}) >= 2
        assert result["uncovered_requirement_ids"] == [receipt["id"]]
        assert all(not file["requirement_ids"] for file in result["files"])


@pytest.mark.parametrize("origin", [None, "http://localhost:8001", "https://example.test"])
def test_websocket_requires_exact_local_origin(client, origin):
    headers = {"origin": origin} if origin else {}
    with pytest.raises(WebSocketDisconnect) as refusal:
        with client.websocket_connect(STREAM, headers=headers):
            pytest.fail("Unexpected WebSocket handshake success")
    assert refusal.value.code == 1008


def test_non_local_host_rejected_even_with_matching_origin(client):
    assert client.get("http://example.test:8000/").status_code == 403
    with pytest.raises(WebSocketDisconnect) as refusal:
        with client.websocket_connect(
            "ws://example.test:8000/stream",
            headers={"origin": "http://example.test:8000"},
        ):
            pytest.fail("Unexpected WebSocket handshake success")
    assert refusal.value.code == 1008


def test_malformed_messages_keep_connection_usable(client):
    with connect(client) as socket:
        assert socket.receive_json()["type"] == "ready"
        socket.send_text("{")
        expect_error(socket, "invalid_message")
        for message in ([], {"action": "unknown"}, {"action": "analyze", "document": 42}):
            socket.send_json(message)
            expect_error(socket, "invalid_message")

        assert len(analyze(socket, RECEIPT)["items"]) == 1


def test_pause_holds_completed_preview_until_resume(client, monkeypatch):
    started = Queue()
    completed = Event()

    async def controlled_generation(requirements, **kwargs):
        release = asyncio.Event()
        started.put(release)
        await release.wait()
        result = await generate_project(requirements, **kwargs)
        completed.set()
        return result

    monkeypatch.setattr(nexus_app, "generate_project", controlled_generation)

    with connect(client) as socket:
        assert socket.receive_json()["type"] == "ready"
        review = analyze(socket, RECEIPT)
        request_generation(socket, review["revision"], [review["items"][0]["id"]])
        expect_status(socket, "generating", "generation")
        release = started.get(timeout=3)
        socket.send_json({"action": "pause"})
        expect_status(socket, "paused", "generation")

        client.portal.call(release.set)
        assert completed.wait(3)
        socket.send_json({"action": "resume"})
        expect_status(socket, "resumed", "generation")
        assert len(expect_generation(socket, review["revision"])["files"]) >= 2


def test_stop_cancels_worker_and_preview_is_inert(client, monkeypatch, tmp_path):
    started = Event()
    cancelled = Event()
    marker = tmp_path / "executed"
    source = f"from pathlib import Path\nPath({str(marker)!r}).touch()\n"

    async def controlled_generation(requirements, **kwargs):
        if not started.is_set():
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()
        result = await generate_project(requirements, **kwargs)
        files = [
            file.model_copy(update={"content": source}) if file.path.endswith(".py") else file
            for file in result.files
        ]
        return result.model_copy(update={"files": files})

    monkeypatch.setattr(nexus_app, "generate_project", controlled_generation)
    monkeypatch.chdir(tmp_path)

    with connect(client) as socket:
        assert socket.receive_json()["type"] == "ready"
        review = analyze(socket, RECEIPT)
        ids = [review["items"][0]["id"]]
        request_generation(socket, review["revision"], ids)
        expect_status(socket, "generating", "generation")
        assert started.wait(3)

        socket.send_json({"action": "stop"})
        expect_status(socket, "stopped", "generation")
        assert cancelled.wait(3)

        request_generation(socket, review["revision"], ids)
        expect_status(socket, "generating", "generation")
        result = expect_generation(socket, review["revision"])
        assert any(file["content"] == source for file in result["files"])

    assert list(tmp_path.iterdir()) == []


def test_disconnect_cancels_active_generation_and_expires_revision(client, monkeypatch):
    started = Event()
    cancelled = Event()

    async def block_generation(requirements, **kwargs):
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    monkeypatch.setattr(nexus_app, "generate_project", block_generation)

    with connect(client) as socket:
        assert socket.receive_json()["type"] == "ready"
        review = analyze(socket, RECEIPT)
        ids = [review["items"][0]["id"]]
        request_generation(socket, review["revision"], ids)
        expect_status(socket, "generating", "generation")
        assert started.wait(3)

    assert cancelled.wait(3)
    with connect(client) as socket:
        assert socket.receive_json()["type"] == "ready"
        request_generation(socket, review["revision"], ids)
        expect_error(socket, "stale_revision")


def test_worker_failure_recovers_without_exposing_details(client, monkeypatch, caplog):
    private_detail = "confidential provider request data"
    started = Queue()
    fail_first = True

    async def controlled_generation(requirements, **kwargs):
        nonlocal fail_first
        if fail_first:
            fail_first = False
            release = asyncio.Event()
            started.put(release)
            await release.wait()
            raise RuntimeError(private_detail)
        return await generate_project(requirements, **kwargs)

    monkeypatch.setattr(nexus_app, "generate_project", controlled_generation)

    with connect(client) as socket:
        assert socket.receive_json()["type"] == "ready"
        review = analyze(socket, RECEIPT)
        ids = [review["items"][0]["id"]]
        request_generation(socket, review["revision"], ids)
        expect_status(socket, "generating", "generation")
        release = started.get(timeout=3)
        socket.send_json({"action": "pause"})
        expect_status(socket, "paused", "generation")
        client.portal.call(release.set)
        failure = expect_error(socket, "operation_failed", "generation")
        assert private_detail not in failure["message"]
        assert private_detail not in caplog.text

        review = analyze(socket, AUDIT)
        ids = [review["items"][0]["id"]]
        request_generation(socket, review["revision"], ids)
        expect_status(socket, "generating", "generation")
        assert expect_generation(socket, review["revision"])["mode"] == "demo"
