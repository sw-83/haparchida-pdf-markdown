# SPDX-License-Identifier: AGPL-3.0-only
"""
Asset store with SHA-256 deduplication
--------------------------------------
Images and SVGs are written to `<document folder>/assets/`. A byte-identical file
(for example a logo repeated on every page) is stored once and linked many times.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Dict

# Registry per assets folder: {sha256: file name}
_REGISTRY_BY_DIR: Dict[str, Dict[str, str]] = {}


def reset_registry() -> None:
    """Clear the hash registry before processing a new document."""
    _REGISTRY_BY_DIR.clear()


def _dir_registry(assets_dir: str) -> Dict[str, str]:
    norm_dir = str(Path(assets_dir).resolve())
    if norm_dir not in _REGISTRY_BY_DIR:
        reg: Dict[str, str] = {}
        if os.path.isdir(norm_dir):
            for fname in sorted(os.listdir(norm_dir)):
                fpath = os.path.join(norm_dir, fname)
                if os.path.isfile(fpath):
                    try:
                        with open(fpath, "rb") as fh:
                            digest = hashlib.sha256(fh.read()).hexdigest()
                        reg.setdefault(digest, fname)
                    except OSError:
                        pass
        _REGISTRY_BY_DIR[norm_dir] = reg
    return _REGISTRY_BY_DIR[norm_dir]


def register_asset(data: bytes, target_dir: str, proposed_filename: str) -> str:
    """Save `data` to `target_dir/assets/` unless an identical file already exists.

    Returns the file name to link (the existing one for a duplicate).
    """
    assets_dir = os.path.join(target_dir, "assets")
    os.makedirs(assets_dir, exist_ok=True)

    registry = _dir_registry(assets_dir)
    digest = hashlib.sha256(data).hexdigest()

    if digest in registry:
        existing_file = registry[digest]
        if os.path.exists(os.path.join(assets_dir, existing_file)):
            return existing_file

    target_path = os.path.join(assets_dir, proposed_filename)
    if os.path.exists(target_path):
        with open(target_path, "rb") as fh:
            existing_hash = hashlib.sha256(fh.read()).hexdigest()
        if existing_hash == digest:
            registry[digest] = proposed_filename
            return proposed_filename
        base, ext = os.path.splitext(proposed_filename)
        proposed_filename = f"{base}_{digest[:6]}{ext}"
        target_path = os.path.join(assets_dir, proposed_filename)

    with open(target_path, "wb") as fh:
        fh.write(data)

    registry[digest] = proposed_filename
    return proposed_filename
