"""Data-Lane path rules and pilot inventory ceilings (docs/V0_3_SPEC.md Section 4.2, stage 5).

Pure string checks: no filesystem access. The same rules apply to a path spelled in a
manifest, in a ledger inventory, on disk, or (in v0.3.0b) in a Git tree.
"""

from __future__ import annotations

import re

from fermi_desk.errors import ArtifactStructureError

MAX_FILES = 32
MAX_FILE_BYTES_EXCLUSIVE = 5_000_000  # every file strictly below 5,000,000 bytes
MAX_AGGREGATE_BYTES = 12_582_912  # 12 MiB
MAX_DIR_LEVELS = 4  # directory levels below the envelope root
MAX_DIRECTORIES = 128
MAX_COMPONENT_CHARS = 100
MAX_PATH_CHARS = 240

ARTIFACTS_ROOT = "artifacts"
LEDGER_ROOT = "ledger"
MANIFEST_NAME = "manifest.json"

_COMPONENT_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
_WINDOWS_RESERVED = frozenset(
    {"con", "prn", "aux", "nul", "conin$", "conout$"}
    | {f"com{i}" for i in range(10)}
    | {f"lpt{i}" for i in range(10)}
)


def check_relative_path(path: object) -> tuple[str, ...]:
    """Validate one POSIX-style relative path and return its components.

    Rejects non-ASCII text, absolute paths, ``.`` / ``..`` / empty components, backslashes,
    drive or stream colons, hidden or dot-terminated names, and reserved Windows device
    names (with or without an extension, in any case).
    """
    if type(path) is not str or not path:
        raise ArtifactStructureError("invalid_path", "path must be a non-empty string")
    if not path.isascii():
        raise ArtifactStructureError("non_ascii_path", ascii(path))
    if len(path) > MAX_PATH_CHARS:
        raise ArtifactStructureError("path_too_long", f"{path[:60]}... ({len(path)} chars)")
    components = tuple(path.split("/"))
    for component in components:
        if component in ("..", "."):
            raise ArtifactStructureError("path_traversal", path)
        if (
            _COMPONENT_RE.fullmatch(component) is None
            or component.endswith(".")
            or len(component) > MAX_COMPONENT_CHARS
        ):
            raise ArtifactStructureError("invalid_path_component", path)
        if component.split(".", 1)[0].lower() in _WINDOWS_RESERVED:
            raise ArtifactStructureError("reserved_windows_name", path)
    return components


def directory_levels(components: tuple[str, ...]) -> int:
    """Number of directory levels above a file (``a/b/c.json`` has two)."""
    return len(components) - 1
