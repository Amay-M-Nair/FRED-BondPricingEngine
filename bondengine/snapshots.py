"""Dated data snapshots and their SHA-256 manifest.

Market data enters the engine only through files in `data/snapshots/`. Each file is listed in
`manifest.json` beside it with its SHA-256 hash, size, source and fetch date, and every loader
checks the hash before reading. Results therefore depend only on the snapshot named, and a file
that changed by a single byte is refused rather than silently priced off.
"""

import hashlib
import json
from datetime import date
from pathlib import Path

MANIFEST_NAME = "manifest.json"


class SnapshotError(ValueError):
    """A snapshot that is missing from the manifest or does not match its recorded hash."""


def sha256(path: str | Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def manifest_path(path: str | Path) -> Path:
    return Path(path).parent / MANIFEST_NAME


def read_manifest(directory: str | Path) -> dict[str, dict]:
    file = Path(directory) / MANIFEST_NAME
    if not file.exists():
        return {}
    return json.loads(file.read_text(encoding="utf-8"))["files"]


def register(path: str | Path, source: str, fetched: date, description: str) -> str:
    """Record (or update) a snapshot's hash in the manifest beside it; return the hash."""
    path = Path(path)
    files = read_manifest(path.parent)
    digest = sha256(path)
    files[path.name] = {"sha256": digest, "bytes": path.stat().st_size, "source": source,
                        "fetched": fetched.isoformat(), "description": description}
    body = {"note": "SHA-256 of every data snapshot; loaders refuse a file that does not match.",
            "files": dict(sorted(files.items()))}
    manifest_path(path).write_text(json.dumps(body, indent=1) + "\n", encoding="utf-8",
                                   newline="\n")
    return digest


def verify(path: str | Path) -> str:
    """Check a snapshot against the manifest; return its hash or raise `SnapshotError`."""
    path = Path(path)
    entry = read_manifest(path.parent).get(path.name)
    if entry is None:
        raise SnapshotError(f"{path.name} is not listed in {MANIFEST_NAME}")
    digest = sha256(path)
    if digest != entry["sha256"]:
        raise SnapshotError(f"{path.name} does not match its manifest hash "
                            f"(expected {entry['sha256'][:12]}..., got {digest[:12]}...)")
    return digest
