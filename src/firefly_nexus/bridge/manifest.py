"""Manifest of the files Firefly Nexus creates inside ~/.firefly-nexus/.

~/.firefly-nexus/ may already exist and hold files that are not ours. The package
records every file and directory it creates there in
`~/.firefly-nexus/.nexus-manifest.json` (mode 0600). Cleanup removes only the
paths listed in that manifest, never the folder itself and never anything else.
A file that already exists and is not listed is left untouched.
"""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path

MANIFEST_NAME = ".nexus-manifest.json"
DATA_DIR_NAME = ".firefly-nexus"


class ForeignFileError(Exception):
    """A path inside the data folder exists but was not created by this package."""


def data_root() -> Path:
    return Path.home() / DATA_DIR_NAME


def manifest_path() -> Path:
    return data_root() / MANIFEST_NAME


def _relative(path: Path) -> str | None:
    root = Path(os.path.abspath(data_root()))
    try:
        rel = Path(os.path.abspath(path)).relative_to(root)
    except ValueError:
        return None
    text = rel.as_posix()
    if text in ("", ".") or text == MANIFEST_NAME or ".." in rel.parts:
        return None
    return text


def inside_root(path: str | Path) -> bool:
    return _relative(Path(path)) is not None


def listed() -> list[str]:
    try:
        data = json.loads(manifest_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    paths = data.get("paths") if isinstance(data, dict) else None
    if not isinstance(paths, list):
        return []
    return [p for p in paths if isinstance(p, str) and p and not p.startswith("/") and ".." not in Path(p).parts]


def is_ours(path: str | Path) -> bool:
    rel = _relative(Path(path))
    return rel is not None and rel in listed()


def guard_write(path: str | Path) -> None:
    """Refuse to replace an existing file in the data folder that we did not create."""
    p = Path(path)
    if not inside_root(p):
        return
    if (p.exists() or p.is_symlink()) and not is_ours(p):
        raise ForeignFileError("refusing to overwrite a file Firefly Nexus did not create: " + p.name)


def _save(paths: list[str]) -> None:
    mp = manifest_path()
    root = data_root()
    if root.is_symlink():
        return
    if not root.exists():
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = mp.with_name(MANIFEST_NAME + ".tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        os.write(fd, (json.dumps({"version": 1, "paths": sorted(set(paths))}, indent=2) + "\n").encode("utf-8"))
    finally:
        os.close(fd)
    os.replace(tmp, mp)
    try:
        os.chmod(mp, 0o600)
    except OSError:
        pass


def record(path: str | Path) -> None:
    """Remember a path the package created inside the data root. Never raises."""
    try:
        rel = _relative(Path(path))
        if rel is None:
            return
        paths = listed()
        if rel not in paths:
            paths.append(rel)
            _save(paths)
    except OSError:
        pass


def ensure_dir(path: str | Path, mode: int = 0o700) -> bool:
    """Create *path* and missing parents, recording only what did not exist.

    An existing directory keeps its permissions. Returns True if *path* was created.
    """
    target = Path(path)
    missing: list[Path] = []
    cur = target
    while not cur.exists() and cur != cur.parent:
        missing.append(cur)
        cur = cur.parent
    target.mkdir(parents=True, exist_ok=True, mode=mode)
    for created in reversed(missing):
        record(created)
    return target in missing


def clean() -> dict:
    """Delete only manifest-listed paths. Never deletes the data root or unlisted files."""
    root = data_root()
    removed: list[str] = []
    kept: list[str] = []
    for rel in sorted(listed(), key=lambda p: p.count("/"), reverse=True):
        target = root / rel
        try:
            st = target.lstat()
        except FileNotFoundError:
            removed.append(rel)
            continue
        try:
            if stat.S_ISDIR(st.st_mode) and not stat.S_ISLNK(st.st_mode):
                target.rmdir()
            else:
                target.unlink()
            removed.append(rel)
        except OSError:
            kept.append(rel)
    mp = manifest_path()
    if not kept and mp.exists() and not mp.is_symlink():
        mp.unlink()
    elif kept:
        _save(kept)
    return {"ok": not kept, "removed": sorted(removed), "kept": sorted(kept), "data_root": str(root)}
