import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Barrier

import pytest

from nexus.patches import PatchConflict
from nexus.projects import _SCHEMA_V1, ProjectConflict, ProjectStore, ProjectStoreError


ITEMS = [{"id": "REQ-a", "text": "Record audit events"}]


def _preview(files):
    return {
        "summary": "Audit implementation preview.",
        "mode": "provider",
        "uncovered_requirement_ids": [],
        "files": [
            {"path": path, "content": content, "purpose": "Record events.", "requirement_ids": ["REQ-a"]}
            for path, content in files.items()
        ],
    }


def _propose(store, project, revision, files):
    approval, _ = store.record_approval(project, revision, ["REQ-a"])
    store.record_preview(project, revision, approval, _preview(files))
    return approval, store.prepare_patch(project, revision, approval)


@pytest.fixture
def store(tmp_path):
    return ProjectStore(str(tmp_path / "nexus.sqlite3"))


def test_apply_persists_a_revision_chain_without_touching_worktree(store, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    user_file = tmp_path / "audit.py"
    user_file.write_text("user's file\n")
    project = store.create_project("Audit")
    store.save_analysis(project, None, "r1", "Record audit events", ITEMS)
    first_approval, plan = _propose(store, project, "r1", {"audit.py": "initial\n", "README.md": "Keep me\n"})
    assert plan.base_revision is None
    assert plan.mode == "provider"
    assert [change.operation for change in plan.files] == ["create", "create"]
    assert "user's file" not in plan.diff

    first_head, history = store.apply_patch(project, "r1", first_approval, plan.base_revision, plan.id)
    assert {
        key: history[0][key]
        for key in ("kind", "revision", "approval_id", "workspace_revision")
    } == {
        "kind": "patch_applied",
        "revision": "r1",
        "approval_id": first_approval,
        "workspace_revision": first_head,
    }
    restarted = ProjectStore(str(store.path))
    restored = restarted.open_project(project)
    assert restored["workspace_revision"] == first_head
    assert restored["history"] == history

    latest_approval, second = _propose(restarted, project, "r1", {"audit.py": "new implementation\n"})
    assert second.base_revision == first_head
    assert [(change.path, change.operation) for change in second.files] == [("audit.py", "replace")]
    assert "-initial\n" in second.diff
    assert "+new implementation\n" in second.diff
    second_head, _ = restarted.apply_patch(project, "r1", latest_approval, second.base_revision, second.id)

    with closing(sqlite3.connect(store.path)) as database:
        rows = database.execute(
            "SELECT revision, base_revision, files FROM workspace_revisions ORDER BY sequence"
        ).fetchall()
    assert [(revision, base, json.loads(files)) for revision, base, files in rows] == [
        (first_head, None, {"audit.py": "initial\n", "README.md": "Keep me\n"}),
        (second_head, first_head, {"audit.py": "new implementation\n", "README.md": "Keep me\n"}),
    ]
    assert store.open_project(project)["workspace_revision"] == second_head
    assert user_file.read_text() == "user's file\n"
    assert not (tmp_path / "README.md").exists()


def test_rejected_apply_preserves_head_and_history(store):
    project = store.create_project("Audit")
    store.save_analysis(project, None, "r1", "Record audit events", ITEMS)
    first_approval, plan = _propose(store, project, "r1", {"audit.py": "initial\n"})

    reviewed_state = store.open_project(project)
    with pytest.raises(PatchConflict, match="exact base"):
        store.apply_patch(project, "r1", first_approval, None, "fabricated")
    with pytest.raises(ProjectConflict, match="workspace changed"):
        store.apply_patch(project, "r1", first_approval, "stale-base", plan.id)
    assert store.open_project(project) == reviewed_state

    second_approval, _ = store.record_approval(project, "r1", ["REQ-a"])
    newer_approval_state = store.open_project(project)
    with pytest.raises(ProjectConflict, match="approval changed"):
        store.apply_patch(project, "r1", first_approval, None, plan.id)
    with pytest.raises(ProjectConflict, match="preview before reviewing"):
        store.prepare_patch(project, "r1", second_approval)
    assert store.open_project(project) == newer_approval_state

    store.save_analysis(project, "r1", "r2", "Store audit events", ITEMS)
    newer_analysis_state = store.open_project(project)
    with pytest.raises(ProjectConflict, match="analysis changed"):
        store.apply_patch(project, "r1", second_approval, None, plan.id)
    assert store.open_project(project) == newer_analysis_state


def test_concurrent_applies_commit_only_one_workspace_revision(store):
    project = store.create_project("Audit")
    store.save_analysis(project, None, "r1", "Record audit events", ITEMS)
    approval, plan = _propose(store, project, "r1", {"audit.py": "initial\n"})
    second = ProjectStore(str(store.path))
    ready = Barrier(2, timeout=5)

    def apply(tab):
        ready.wait()
        try:
            return tab.apply_patch(project, "r1", approval, plan.base_revision, plan.id)[0]
        except ProjectConflict:
            return None

    with ThreadPoolExecutor(max_workers=2) as workers:
        results = list(workers.map(apply, (store, second)))
    winner, = [revision for revision in results if revision is not None]
    restored = store.open_project(project)
    assert restored["workspace_revision"] == winner
    assert len([event for event in restored["history"] if event["kind"] == "patch_applied"]) == 1


def test_patch_audit_failure_rolls_back_entire_workspace_revision(store, monkeypatch):
    project = store.create_project("Audit")
    store.save_analysis(project, None, "r1", "Record audit events", ITEMS)
    approval, plan = _propose(store, project, "r1", {"audit.py": "initial\n"})
    reviewed_state = store.open_project(project)

    def fail(*args, **kwargs):
        raise sqlite3.OperationalError("audit write failed")

    with monkeypatch.context() as patch:
        patch.setattr(store, "_event", fail)
        with pytest.raises(ProjectStoreError, match="database operation failed"):
            store.apply_patch(project, "r1", approval, None, plan.id)

    assert store.open_project(project) == reviewed_state
    with closing(sqlite3.connect(store.path)) as database:
        assert database.execute("SELECT count(*) FROM workspace_revisions").fetchone()[0] == 0
    revision, _ = store.apply_patch(project, "r1", approval, None, plan.id)
    assert store.open_project(project)["workspace_revision"] == revision


def test_v1_migration_preserves_a_project_and_supports_its_saved_preview(tmp_path):
    path = tmp_path / "old-nexus.sqlite3"
    path.touch(mode=0o600)
    result = _preview({"audit.py": "initial\n"})
    project, revision, approval = "existing-project", "r1", "existing-approval"
    created = "2026-12-07T12:00:00.000+00:00"
    with closing(sqlite3.connect(path)) as database, database:
        for statement in _SCHEMA_V1:
            database.execute(statement)
        database.execute("PRAGMA user_version = 1")
        database.execute("INSERT INTO projects VALUES (?, ?, ?)", (project, "Audit", created))
        database.execute(
            "INSERT INTO analyses (project_id, revision, document, items) VALUES (?, ?, ?, ?)",
            (project, revision, "Record audit events", json.dumps(ITEMS)),
        )
        database.execute(
            "INSERT INTO approvals (project_id, revision, id, approved_ids) VALUES (?, ?, ?, ?)",
            (project, revision, approval, '["REQ-a"]'),
        )
        database.execute("INSERT INTO previews VALUES (?, ?, ?, ?)", (project, revision, approval, json.dumps(result)))
        database.execute(
            "INSERT INTO events (project_id, kind, revision, approval_id, created_at) VALUES (?, ?, ?, ?, ?)",
            (project, "preview_recorded", revision, approval, created),
        )

    migrated = ProjectStore(str(path))
    restored = migrated.open_project(project)
    assert restored["workspace_revision"] is None
    assert restored["snapshot"] == {
        "revision": revision,
        "document": "Record audit events",
        "items": ITEMS,
        "approved_ids": ["REQ-a"],
        "approval_id": approval,
        "result": result,
    }
    assert restored["history"] == [{
        "kind": "preview_recorded",
        "revision": revision,
        "approval_id": approval,
        "created_at": created,
        "workspace_revision": None,
    }]
    plan = migrated.prepare_patch(project, revision, approval)
    workspace_revision, _ = migrated.apply_patch(project, revision, approval, None, plan.id)
    assert ProjectStore(str(path)).open_project(project)["workspace_revision"] == workspace_revision
    with closing(sqlite3.connect(path)) as database:
        assert database.execute("PRAGMA user_version").fetchone() == (2,)
        assert database.execute("PRAGMA foreign_key_check").fetchall() == []
