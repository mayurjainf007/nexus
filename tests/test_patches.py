import hashlib
import subprocess

import pytest

from nexus.generation import MAX_FILE_CHARS, GeneratedFile, Generation
from nexus.patches import (
    MAX_MANIFEST_CHARS,
    MAX_MANIFEST_FILES,
    PatchConflict,
    PatchError,
    PatchPlan,
    build_patch,
    verify_patch,
)


def proposal(files, *, mode="provider"):
    return Generation(
        summary="Test proposal",
        mode=mode,
        files=[
            GeneratedFile(
                path=path,
                content=content,
                purpose="Provide a preview for review.",
                requirement_ids=["REQ-reviewed"],
            )
            for path, content in files.items()
        ],
        uncovered_requirement_ids=[],
    )


def test_plan_is_order_independent_and_binds_exact_manifest():
    base = {"src/old.txt": "old\n", "keep.txt": "unmodified\n"}
    changes = {"src/new.txt": "new\n", "src/old.txt": "replacement\n", "keep.txt": base["keep.txt"]}
    generated = proposal(changes)
    plan = build_patch("revision-one", base, generated)
    assert plan == build_patch(
        "revision-one", dict(reversed(list(base.items()))), proposal(dict(reversed(list(changes.items()))))
    )
    assert [(file.path, file.operation) for file in plan.files] == [
        ("src/new.txt", "create"), ("src/old.txt", "replace"),
    ]
    assert plan.files[0].old_digest is None
    assert plan.files[1].old_digest == hashlib.sha256(b"old\n").hexdigest()
    assert plan.files[1].new_digest == hashlib.sha256(b"replacement\n").hexdigest()
    assert plan.files[1].requirement_ids == ["REQ-reviewed"]
    assert plan.id != build_patch("revision-two", base, generated).id
    assert plan.id != build_patch("revision-one", {**base, "keep.txt": "different\n"}, generated).id
    assert plan.id != build_patch("revision-one", base, proposal({**changes, "src/new.txt": "new"})).id
    assert plan == PatchPlan.model_validate_json(plan.model_dump_json())


def test_verify_returns_complete_manifest_and_preserves_base():
    base = {"keep.txt": "keep", "edit.txt": ""}
    generated = proposal({"edit.txt": "replace", "new.txt": ""}, mode="demo")
    plan = build_patch("base", base, generated)
    assert plan.mode == "demo"
    assert verify_patch(plan, "base", base, generated) == {
        "keep.txt": "keep", "edit.txt": "replace", "new.txt": "",
    }
    assert base == {"keep.txt": "keep", "edit.txt": ""}


def test_rejects_stale_and_altered_review():
    base = {"old.txt": "old", "unrelated.txt": "unchanged"}
    generated = proposal({"old.txt": "replacement"})
    plan = build_patch("base", base, generated)

    with pytest.raises(PatchConflict, match="revision changed"):
        verify_patch(plan, "other", base, generated)
    for changed in (
        {**base, "old.txt": "replacement"},
        {**base, "unrelated.txt": "changed"},
        {**base, "added.txt": "fresh"},
    ):
        with pytest.raises(PatchConflict, match="contents changed"):
            verify_patch(plan, "base", changed, generated)
    with pytest.raises(PatchConflict, match="reviewed patch"):
        verify_patch(plan, "base", base, proposal({"old.txt": "other proposed replacement"}))
    with pytest.raises(PatchConflict, match="reviewed patch"):
        verify_patch(plan.model_copy(update={"diff": plan.diff + "\n"}), "base", base, generated)


def test_requires_empty_unversioned_base_and_refuses_no_op():
    generated = proposal({"file.txt": ""})
    assert build_patch(None, {}, generated).base_revision is None
    with pytest.raises(PatchConflict, match="empty managed snapshot"):
        build_patch(None, {"existing.txt": ""}, generated)
    with pytest.raises(PatchError, match="makes no changes"):
        build_patch("base", {"file.txt": ""}, generated)


@pytest.mark.parametrize(("old_path", "new_path"), [
    ("src", "src/file.txt"),
    ("src/file.txt", "src"),
    ("src/file.txt", "Src/other.txt"),
    ("README.md", "readme.md"),
])
def test_path_conflicts_across_base_and_new_files(old_path, new_path):
    with pytest.raises(PatchConflict, match="conflicting paths"):
        build_patch("base", {old_path: ""}, proposal({new_path: ""}))


@pytest.mark.parametrize("base", [
    {"../unmanaged.txt": ""},
    {".git/config": ""},
    {"nul.txt": ""},
    {"broken.txt": "\x00"},
])
def test_validates_base_paths_and_text(base):
    with pytest.raises(PatchConflict, match="unsafe content"):
        build_patch("base", base, proposal({"file.txt": ""}))


def test_limits_full_updated_manifest_and_each_file():
    base = {f"file-{index}.txt": "" for index in range(MAX_MANIFEST_FILES)}
    with pytest.raises(PatchError, match="support up to"):
        build_patch("base", base, proposal({"overflow.txt": ""}))
    content = "v" * MAX_FILE_CHARS
    base = {f"file-{index}.txt": content for index in range(MAX_MANIFEST_CHARS // MAX_FILE_CHARS)}
    with pytest.raises(PatchError, match="total text size"):
        build_patch("base", base, proposal({"overflow.txt": content}))
    with pytest.raises(PatchError, match="supported bounds"):
        build_patch("base", {"oversized.txt": content + "v"}, proposal({"file.txt": ""}))


def test_export_applies_using_git_in_an_isolated_fixture(tmp_path):
    base = {
        "docs/crlf.txt": "first\r\nsecond\r\n",
        "docs/lone-cr.txt": "entry\r",
        "docs/clear.txt": "remove this content without deleting the file\n",
        "docs/eof.txt": "original",
        "docs/untouched.txt": "untouched",
    }
    generated = proposal({
        "docs/crlf.txt": "first\r\nreplacement\r\n",
        "docs/lone-cr.txt": "new entry\r",
        "docs/clear.txt": "",
        "docs/eof.txt": "modified\n",
        "docs/created.txt": "café\u2028heading\nlast",
        "docs/empty.txt": "",
    })
    plan = build_patch("base", base, generated)
    expected = verify_patch(plan, "base", base, generated)
    subprocess.run(["git", "init", "--quiet", str(tmp_path)], check=True)
    for path, content in base.items():
        destination = tmp_path / path
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(content.encode("utf-8"))
    git_apply = ["git", "-C", str(tmp_path), "-c", "core.autocrlf=false", "apply", "--whitespace=nowarn"]
    patch_bytes = plan.diff.encode("utf-8")
    subprocess.run([*git_apply, "--check"], input=patch_bytes, check=True, capture_output=True)
    subprocess.run(git_apply, input=patch_bytes, check=True, capture_output=True)
    assert {
        path: (tmp_path / path).read_bytes() for path in expected
    } == {path: content.encode("utf-8") for path, content in expected.items()}
