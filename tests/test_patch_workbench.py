"""Acceptance tests for reviewing and applying managed project patches."""

import hashlib
import re

import pytest

import nexus.app as nexus_app
from nexus.generation import GeneratedFile, Generation
from test_project_workbench import (
    analyze,
    connect,
    create_project,
    open_project,
    read,
    ready,
    running_client,
    send,
    start,
)


@pytest.fixture(autouse=True)
def offline(monkeypatch, tmp_path):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("NEXUS_DB_PATH", str(tmp_path / "projects.sqlite3"))


def generate_preview(socket, review, index=0):
    revision = review["revision"]
    approval = start(socket, revision, [review["items"][index]["id"]])
    preview = read(socket, "generation", revision=revision)
    return approval, preview["result"]


def review_patch(socket, approval):
    revision = approval["revision"]
    approval_id = approval["approval_id"]
    send(socket, "review_patch", revision=revision, approval_id=approval_id)
    return read(socket, "patch", revision=revision, approval_id=approval_id)["plan"]


def apply_patch(socket, approval, plan, **overrides):
    fields = {
        "revision": approval["revision"],
        "approval_id": approval["approval_id"],
        "plan_id": plan["id"],
        "base_revision": plan["base_revision"],
    }
    send(socket, "apply_patch", **(fields | overrides))


def assert_audit_entry(message, approval):
    entry = message["history"][0]
    assert entry["kind"] == "patch_applied"
    assert entry["revision"] == approval["revision"]
    assert entry["approval_id"] == approval["approval_id"]
    assert entry["workspace_revision"] == message["workspace_revision"]
    assert entry["created_at"]


@pytest.mark.parametrize("database_enabled", [True, False])
def test_temporary_preview_cannot_enter_patch_workflow(monkeypatch, database_enabled):
    if not database_enabled:
        monkeypatch.delenv("NEXUS_DB_PATH")
    with running_client() as client, connect(client) as socket:
        ready(socket, enabled=database_enabled)
        revision = analyze(socket)["revision"]
        read_id = "a" * 32
        send(socket, "review_patch", revision=revision, approval_id=read_id)
        read(socket, "error", code="patch_invalid")
        send(
            socket,
            "apply_patch",
            revision=revision,
            approval_id=read_id,
            plan_id="b" * 64,
            base_revision=None,
        )
        read(socket, "error", code="patch_invalid")
        assert analyze(socket)["revision"] != revision


def test_review_then_apply_creates_audited_head_without_touching_files(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    marker = tmp_path / "executed"
    source = f"from pathlib import Path\nPath({str(marker)!r}).touch()\n"
    path = "src/main.py"

    async def controlled_generation(requirements, **kwargs):
        return Generation(
            mode="provider",
            summary="A reviewed application entry point.",
            uncovered_requirement_ids=[],
            files=[
                GeneratedFile(
                    path=path,
                    content=source,
                    purpose="Application entry point.",
                    requirement_ids=[requirements[0].id],
                ),
            ],
        )

    monkeypatch.setattr(nexus_app, "generate_project", controlled_generation)
    with running_client() as client, connect(client) as socket:
        ready(socket)
        project = create_project(socket)
        assert open_project(socket, project["id"])["workspace_revision"] is None
        review = analyze(socket)
        approval, _ = generate_preview(socket, review)
        plan = review_patch(socket, approval)
        assert plan["base_revision"] is None
        assert plan["base_digest"] == hashlib.sha256(b"{}").hexdigest()
        assert plan["mode"] == "provider"
        assert plan["files"] == [
            {
                "path": path,
                "operation": "create",
                "old_digest": None,
                "new_digest": hashlib.sha256(source.encode()).hexdigest(),
                "requirement_ids": [review["items"][0]["id"]],
            }
        ]
        assert "--- /dev/null\n+++ b/src/main.py\n" in plan["diff"]
        assert "+from pathlib import Path\n" in plan["diff"]

        # Refreshing the project returns the saved preview but discards the tab's reviewed plan.
        assert open_project(socket, project["id"])["workspace_revision"] is None
        apply_patch(socket, approval, plan)
        read(socket, "error", code="project_conflict")

        plan = review_patch(socket, approval)
        bad_id = ("a" if plan["id"][0] != "a" else "b") + plan["id"][1:]
        apply_patch(socket, approval, plan, plan_id=bad_id)
        read(socket, "error", code="project_conflict")
        plan = review_patch(socket, approval)
        apply_patch(socket, approval, plan, base_revision="f" * 32)
        read(socket, "error", code="project_conflict")

        plan = review_patch(socket, approval)
        apply_patch(socket, approval, plan)
        applied = read(socket, "patch_applied")
        assert re.fullmatch(r"[a-f0-9]{32}", applied["workspace_revision"])
        assert_audit_entry(applied, approval)
        apply_patch(socket, approval, plan)
        read(socket, "error", code="project_conflict")
        send(socket, "review_patch", revision=approval["revision"], approval_id=approval["approval_id"])
        read(socket, "error", code="patch_invalid")

    assert not marker.exists()
    assert not (tmp_path / path).exists()
    with running_client() as restarted, connect(restarted) as restored_socket:
        ready(restored_socket)
        restored = open_project(restored_socket, project["id"])
        assert restored["workspace_revision"] == applied["workspace_revision"]
        assert restored["history"] == applied["history"]
        assert sum(entry["kind"] == "patch_applied" for entry in restored["history"]) == 1
        assert restored["snapshot"]["result"]["files"][0]["content"] == source


def test_concurrent_tab_cannot_apply_foreign_or_stale_review():
    with running_client() as client, connect(client) as first, connect(client) as second:
        ready(first)
        ready(second)
        project = create_project(first)
        requirements = analyze(first)
        approval, _ = generate_preview(first, requirements)
        plan = review_patch(first, approval)
        open_project(second, project["id"])

        apply_patch(second, approval, plan)
        read(second, "error", code="project_conflict")
        competing = review_patch(second, approval)
        assert competing["id"] == plan["id"]

        apply_patch(first, approval, plan)
        applied = read(first, "patch_applied")
        apply_patch(second, approval, competing)
        read(second, "error", code="project_conflict")
        assert open_project(second, project["id"])["workspace_revision"] == applied["workspace_revision"]


def test_new_approval_invalidates_pending_review_even_with_identical_preview():
    with running_client() as client, connect(client) as first, connect(client) as second:
        ready(first)
        ready(second)
        project = create_project(first)
        review = analyze(first)
        old_approval, old_result = generate_preview(first, review)
        old_plan = review_patch(first, old_approval)
        open_project(second, project["id"])

        new_approval, new_result = generate_preview(second, review)
        assert new_approval["approval_id"] != old_approval["approval_id"]
        assert new_result == old_result
        new_plan = review_patch(second, new_approval)
        assert new_plan["id"] == old_plan["id"]

        apply_patch(first, old_approval, old_plan)
        read(first, "error", code="project_conflict")
        send(
            first,
            "review_patch",
            revision=old_approval["revision"],
            approval_id=old_approval["approval_id"],
        )
        read(first, "error", code="project_conflict")
        assert open_project(first, project["id"])["workspace_revision"] is None

        apply_patch(second, new_approval, new_plan)
        applied = read(second, "patch_applied")
        assert_audit_entry(applied, new_approval)


def test_patch_replace_uses_exact_base_and_conflicting_path_cannot_advance_it(monkeypatch):
    files = {"README.md": "Original overview.\n", "src/main.py": "print('original')\n"}

    async def controlled_generation(requirements, **kwargs):
        return Generation(
            mode="demo",
            summary="Test preview.",
            uncovered_requirement_ids=[item.id for item in requirements],
            files=[
                GeneratedFile(path=path, content=content, purpose="Test fixture.", requirement_ids=[])
                for path, content in files.items()
            ],
        )

    monkeypatch.setattr(nexus_app, "generate_project", controlled_generation)
    with running_client() as client, connect(client) as socket:
        ready(socket)
        project = create_project(socket)
        requirements = analyze(socket)
        approval, _ = generate_preview(socket, requirements)
        plan = review_patch(socket, approval)
        apply_patch(socket, approval, plan)
        initial = read(socket, "patch_applied")["workspace_revision"]

        files = {"src/main.py": "print('updated')\n", "src/check.py": "print('check')\n"}
        approval, _ = generate_preview(socket, requirements)
        replacement = review_patch(socket, approval)
        assert replacement["base_revision"] == initial
        assert [(change["path"], change["operation"]) for change in replacement["files"]] == [
            ("src/check.py", "create"),
            ("src/main.py", "replace"),
        ]
        assert replacement["files"][1]["old_digest"] == hashlib.sha256(b"print('original')\n").hexdigest()
        assert "-print('original')\n+print('updated')\n" in replacement["diff"]
        apply_patch(socket, approval, replacement)
        updated = read(socket, "patch_applied")
        assert updated["workspace_revision"] != initial

        # The untouched README remains part of the new snapshot and the path case collides.
        files = {"readme.md": "A conflicting path.\n"}
        approval, _ = generate_preview(socket, requirements)
        send(socket, "review_patch", revision=approval["revision"], approval_id=approval["approval_id"])
        read(socket, "error", code="patch_invalid")
        assert open_project(socket, project["id"])["workspace_revision"] == updated["workspace_revision"]
