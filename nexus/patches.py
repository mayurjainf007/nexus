"""Reviewable text patches for Nexus-managed file snapshots."""

import hashlib
import json
from collections.abc import Mapping
from difflib import unified_diff
from typing import Literal

from pydantic import BaseModel, ConfigDict

from nexus.generation import (
    MAX_FILE_CHARS,
    MAX_FILES,
    MAX_PATH_CHARS,
    MAX_PROJECT_CHARS,
    GeneratedFile,
    Generation,
    validate_tree_paths,
)

MAX_MANIFEST_FILES = 120
MAX_MANIFEST_CHARS = 600_000
MAX_DIFF_CHARS = 600_000


class PatchError(ValueError):
    """The proposed patch cannot be represented or reviewed."""


class PatchConflict(PatchError):
    """The reviewed patch cannot be used with the supplied snapshot."""


class FileChange(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    path: str
    operation: Literal["create", "replace"]
    old_digest: str | None
    new_digest: str
    requirement_ids: list[str]


class PatchPlan(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    base_revision: str | None
    base_digest: str
    mode: Literal["demo", "provider"]
    files: list[FileChange]
    diff: str


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _json_digest(data: dict) -> str:
    return _digest(json.dumps(data, sort_keys=True, separators=(",", ":")))


def _lines(content: str) -> list[str]:
    # Git uses LF record boundaries. A CR in a record is part of its content.
    lines = content.split("\n")
    terminated = [line + "\n" for line in lines[:-1]]
    if lines[-1]:
        terminated.append(lines[-1])
    return terminated


def _file_diff(path: str, old: str | None, new: str) -> str:
    before = "/dev/null" if old is None else f"a/{path}"
    after = f"b/{path}"
    records = [f"diff --git a/{path} {after}\n"]
    if old is None:
        records.append("new file mode 100644\n")
    for line in unified_diff(_lines(old or ""), _lines(new), fromfile=before, tofile=after):
        records.append(line)
        if not line.endswith("\n"):
            records.append("\n\\ No newline at end of file\n")
    return "".join(records)


def _validate_manifest(files: Mapping[str, str]) -> None:
    if len(files) > MAX_MANIFEST_FILES:
        raise PatchError(f"Managed snapshots support up to {MAX_MANIFEST_FILES} files.")
    if any(
        not isinstance(path, str) or len(path) > MAX_PATH_CHARS
        or not isinstance(content, str) or len(content) > MAX_FILE_CHARS
        for path, content in files.items()
    ):
        raise PatchError("Managed snapshot paths or file contents exceed the supported bounds.")
    if sum(map(len, files.values())) > MAX_MANIFEST_CHARS:
        raise PatchError("Managed snapshot exceeds the total text size limit.")
    try:
        for path, content in files.items():
            GeneratedFile.validate_path(path)
            GeneratedFile.validate_content(content)
        validate_tree_paths(list(files))
    except ValueError as error:
        raise PatchConflict("Managed snapshot contains unsafe content or conflicting paths.") from error


def _prepare_patch(
    base_revision: str | None,
    files: Mapping[str, str],
    generation: Generation,
    *,
    expected_base_digest: str | None = None,
) -> tuple[PatchPlan, dict[str, str]]:
    if base_revision is None and files:
        raise PatchConflict("An initial patch needs an empty managed snapshot.")
    _validate_manifest(files)
    base_digest = _json_digest({path: _digest(content) for path, content in files.items()})
    if expected_base_digest is not None and expected_base_digest != base_digest:
        raise PatchConflict("The managed revision contents changed. Review a new patch.")
    if not 1 <= len(generation.files) <= MAX_FILES:
        raise PatchError("The proposal contains an unsupported number of files.")
    if sum(len(file.content) for file in generation.files) > MAX_PROJECT_CHARS:
        raise PatchError("The proposal exceeds the patch text size limit.")
    try:
        validate_tree_paths([file.path for file in generation.files])
    except ValueError as error:
        raise PatchConflict("The proposal contains conflicting paths.") from error

    updated = dict(files)
    updated.update({file.path: file.content for file in generation.files})
    _validate_manifest(updated)

    changes = []
    diffs = []
    for file in sorted(generation.files, key=lambda file: file.path):
        original = files.get(file.path)
        if original == file.content:
            continue
        changes.append(FileChange(
            path=file.path,
            operation="create" if original is None else "replace",
            old_digest=None if original is None else _digest(original),
            new_digest=_digest(file.content),
            requirement_ids=sorted(file.requirement_ids),
        ))
        diffs.append(_file_diff(file.path, original, file.content))
    if not changes:
        raise PatchError("The proposal makes no changes to the managed snapshot.")
    diff = "".join(diffs)
    if len(diff) > MAX_DIFF_CHARS:
        raise PatchError("The unified diff exceeds the review size limit.")

    identifier = _json_digest({
        "base_revision": base_revision,
        "base_digest": base_digest,
        "mode": generation.mode,
        "changes": [change.model_dump() for change in changes],
        "diff_digest": _digest(diff),
    })
    return PatchPlan(
        id=identifier,
        base_revision=base_revision,
        base_digest=base_digest,
        mode=generation.mode,
        files=changes,
        diff=diff,
    ), updated


def build_patch(
    base_revision: str | None,
    files: Mapping[str, str],
    generation: Generation,
) -> PatchPlan:
    """Return a create/replace plan against an exact managed snapshot."""
    plan, _ = _prepare_patch(base_revision, files, generation)
    return plan


def verify_patch_id(
    plan_id: str,
    current_revision: str | None,
    current_files: Mapping[str, str],
    generation: Generation,
) -> dict[str, str]:
    """Rebuild a plan and return the prospective snapshot only if its ID matches."""
    plan, updated = _prepare_patch(current_revision, current_files, generation)
    if plan.id != plan_id:
        raise PatchConflict("The reviewed patch or its exact base contents changed.")
    return updated


def verify_patch(
    plan: PatchPlan,
    current_revision: str | None,
    current_files: Mapping[str, str],
    generation: Generation,
) -> dict[str, str]:
    """Verify a server-held reviewed plan and return its prospective managed snapshot."""
    if plan.base_revision != current_revision:
        raise PatchConflict("The managed revision changed. Review a new patch.")
    try:
        expected, updated = _prepare_patch(
            current_revision, current_files, generation, expected_base_digest=plan.base_digest,
        )
    except PatchConflict:
        raise
    except PatchError as error:
        raise PatchConflict("The reviewed patch is no longer valid.") from error
    if plan != expected:
        raise PatchConflict("The reviewed patch or its exact base contents changed.")
    return updated
