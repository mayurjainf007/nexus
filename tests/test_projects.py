import os
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from nexus.projects import HISTORY_LIMIT, ProjectConflict, ProjectNotFound, ProjectStore, ProjectStoreError

ITEMS = [{"id": "REQ-a", "text": "Record audit events"}]
PREVIEW = {"files": [{"path": "audit.py", "content": "# inert preview"}]}


@pytest.fixture
def store(tmp_path):
    return ProjectStore(str(tmp_path / "projects?#.sqlite3"))


def test_reopening_restores_latest_snapshot_and_ordered_events(store, monkeypatch):
    now = "2026-12-07T12:00:00.000+00:00"
    monkeypatch.setattr("nexus.projects._timestamp", lambda: now)
    project = store.create_project("Customer's Café")
    listed, = store.list_projects()
    assert listed == {"id": project, "title": "Customer's Café", "created_at": now}
    assert store.open_project(project)["snapshot"] is None

    document = "# Requirements\n\nRecord audit events"
    analysis_history = store.save_analysis(project, None, "revision-1", document, ITEMS)
    approval_id, approval_history = store.record_approval(project, "revision-1", ["REQ-a"])
    preview_history = store.record_preview(project, "revision-1", approval_id, PREVIEW)

    restored = ProjectStore(str(store.path)).open_project(project)
    assert restored["project"] == listed
    assert restored["snapshot"] == {
        "revision": "revision-1",
        "document": document,
        "items": ITEMS,
        "approved_ids": ["REQ-a"],
        "approval_id": approval_id,
        "result": PREVIEW,
    }
    assert restored["history"] == preview_history
    assert [event["kind"] for event in preview_history] == [
        "preview_recorded",
        "approval_recorded",
        "analysis_saved",
        "project_created",
    ]
    assert preview_history[0]["approval_id"] == approval_id
    assert all(event["created_at"] == now for event in preview_history)
    assert preview_history[1:] == approval_history
    assert preview_history[2:] == analysis_history


def test_concurrent_analysis_writers_cannot_replace_an_unseen_revision(store):
    project = store.create_project("Audit")
    second_tab = ProjectStore(str(store.path))
    ready = Barrier(2, timeout=5)

    def save(tab, revision):
        ready.wait()
        try:
            tab.save_analysis(project, None, revision, revision, ITEMS)
        except ProjectConflict:
            return None
        return revision

    with ThreadPoolExecutor(max_workers=2) as workers:
        first = workers.submit(save, store, "revision-one")
        second = workers.submit(save, second_tab, "revision-two")
        winner, = [result for result in (first.result(), second.result()) if result]

    state = store.open_project(project)
    assert state["snapshot"]["revision"] == winner
    assert [event["kind"] for event in state["history"]] == ["analysis_saved", "project_created"]


def test_new_approval_and_new_analysis_each_invalidate_the_previous_preview(store):
    project = store.create_project("Audit")
    store.save_analysis(project, None, "r1", "Record audit events", ITEMS)
    first, _ = store.record_approval(project, "r1", ["REQ-a"])
    store.record_preview(project, "r1", first, PREVIEW)

    latest, _ = store.record_approval(project, "r1", ["REQ-a"])
    assert latest != first
    snapshot = store.open_project(project)["snapshot"]
    assert snapshot["approval_id"] == latest
    assert snapshot["result"] is None
    with pytest.raises(ProjectConflict, match="approval changed"):
        store.record_preview(project, "r1", first, PREVIEW)

    store.record_preview(project, "r1", latest, PREVIEW)
    with pytest.raises(ProjectConflict, match="already has a preview"):
        store.record_preview(project, "r1", latest, {"files": []})
    assert store.open_project(project)["snapshot"]["result"] == PREVIEW

    store.save_analysis(project, "r1", "r2", "Validate audit events", ITEMS)
    with pytest.raises(ProjectConflict, match="analysis changed"):
        store.record_approval(project, "r1", ["REQ-a"])
    with pytest.raises(ProjectConflict, match="analysis changed"):
        store.record_preview(project, "r1", latest, PREVIEW)
    with pytest.raises(ProjectConflict, match="already exists"):
        store.save_analysis(project, "r2", "r1", "Would change immutable history", ITEMS)
    snapshot = store.open_project(project)["snapshot"]
    assert snapshot["revision"] == "r2"
    assert snapshot["approved_ids"] == []
    assert snapshot["result"] is None


def test_same_revision_in_two_projects_keeps_approvals_separate(store):
    first = store.create_project("First")
    second = store.create_project("Second")
    store.save_analysis(first, None, "r1", "Record audit events", ITEMS)
    store.save_analysis(second, None, "r1", "Authenticate", [{"id": "REQ-b"}])

    first_approval, _ = store.record_approval(first, "r1", ["REQ-a"])
    for invalid in ([], ["REQ-a"], ["REQ-b", "REQ-b"]):
        with pytest.raises(ProjectConflict, match="distinct requirements"):
            store.record_approval(second, "r1", invalid)
    store.record_approval(second, "r1", ["REQ-b"])
    with pytest.raises(ProjectConflict, match="approval changed"):
        store.record_preview(second, "r1", first_approval, PREVIEW)
    state = store.open_project(second)
    assert state["snapshot"]["approved_ids"] == ["REQ-b"]
    assert [event["kind"] for event in state["history"]] == [
        "approval_recorded",
        "analysis_saved",
        "project_created",
    ]
    with pytest.raises(ProjectNotFound):
        store.open_project("missing")


def test_failure_to_record_event_rolls_back_snapshot(store, monkeypatch):
    project = store.create_project("Audit")

    def fail(*args):
        raise sqlite3.OperationalError("database detail")

    with monkeypatch.context() as patch:
        patch.setattr(store, "_event", fail)
        with pytest.raises(ProjectStoreError, match="database operation failed"):
            store.save_analysis(project, None, "r1", "Record audit events", ITEMS)

    state = store.open_project(project)
    assert state["snapshot"] is None
    assert [event["kind"] for event in state["history"]] == ["project_created"]
    store.save_analysis(project, None, "r1", "Record audit events", ITEMS)


def test_history_view_is_bounded_and_keeps_the_latest_state(store):
    project = store.create_project("Audit")
    expected = None
    for index in range(HISTORY_LIMIT + 1):
        current = f"r{index}"
        store.save_analysis(project, expected, current, current, ITEMS)
        expected = current

    state = store.open_project(project)
    assert state["snapshot"]["revision"] == expected
    assert len(state["history"]) == HISTORY_LIMIT
    assert state["history"][0]["revision"] == expected
    assert state["history"][-1]["revision"] == "r1"


@pytest.mark.skipif(os.name != "posix", reason="POSIX file modes and symlinks")
def test_database_path_must_be_private_and_regular(store, tmp_path):
    assert store.path.stat().st_mode & 0o777 == 0o600
    link = tmp_path / "link.sqlite3"
    link.symlink_to(store.path)
    with pytest.raises(ProjectStoreError):
        ProjectStore(str(link))
    store.path.chmod(0o644)
    with pytest.raises(ProjectStoreError, match="private"):
        ProjectStore(str(store.path))


def test_unsupported_schema_version_is_left_untouched(store):
    with sqlite3.connect(store.path) as database:
        database.execute("PRAGMA user_version = 99")
    with pytest.raises(ProjectStoreError, match="version is unsupported"):
        ProjectStore(str(store.path))
    with sqlite3.connect(store.path) as database:
        assert database.execute("PRAGMA user_version").fetchone() == (99,)
