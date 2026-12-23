"""Keeps product files out of public view: the repo that carries them between cloud sprints is public.
Not covered: the try-out page of a paid browser app (docs/products/<slug>/demo) holds the whole app behind a switch.

Git ignores the plain folders state/artifacts/<venture>/. Before the commit `lock` stores each one as a single file:
encrypted for anything that is or may be for sale, a plain zip for a free tool. `unlock` puts the folders back.
Usage: python -m avc.artifact_vault lock|unlock  (key: AVC_ARTIFACT_KEY, any random text of 32 characters or more)
"""

from __future__ import annotations

import base64
import hashlib
import io
import os
import sys
import zipfile
from pathlib import Path
from typing import List, Optional

from cryptography.fernet import Fernet, InvalidToken

from avc.checkout_integrity import is_free_choice, is_free_tool
from avc.config import Settings
from avc.state import StateStore

KEY_ENV = "AVC_ARTIFACT_KEY"


def _cipher(secret: str) -> Optional[Fernet]:
    secret = secret.strip()
    if not secret:
        return None
    if len(secret) < 32:
        raise SystemExit(f"{KEY_ENV} is shorter than 32 characters; use a random one.")
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(secret.encode()).digest()))


def _zip(folder: Path) -> bytes:
    """The same files always give the same bytes, so an unchanged product adds nothing to the commit."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        for item in sorted(p for p in folder.rglob("*") if p.is_file()):
            zf.writestr(zipfile.ZipInfo(item.relative_to(folder).as_posix()), item.read_bytes(), zipfile.ZIP_DEFLATED)
    return buffer.getvalue()


def lock(store: StateStore, secret: str) -> List[str]:
    """Store every product folder; returns the ventures that could not be stored because the key is missing."""
    cipher, unsaved = _cipher(secret), []
    # a free choice stays private, also at price 0: the owner has not agreed to publish it yet
    free = {v.venture_id for v in store.load_ventures() if is_free_tool(v.metadata) and not is_free_choice(v.metadata)}
    for folder in sorted(p for p in store.artifacts_dir.iterdir() if p.is_dir() and any(p.iterdir())):
        data = _zip(folder)
        plain, locked = (store.artifacts_dir / f"{folder.name}{end}" for end in (".zip", ".zip.enc"))
        if folder.name in free:
            plain.write_bytes(data)
        elif cipher is None:
            unsaved.append(folder.name)
        elif not locked.exists() or cipher.decrypt(locked.read_bytes()) != data:
            locked.write_bytes(cipher.encrypt(data))
    return unsaved


def unlock(store: StateStore, secret: str) -> int:
    """Put the stored folders back. A folder that is already there is newer than its stored copy and stays."""
    cipher, restored = _cipher(secret), 0
    for stored in sorted(store.artifacts_dir.glob("*.zip*")):
        folder = store.artifacts_dir / stored.name.split(".zip")[0]
        if folder.is_dir() and any(folder.iterdir()):
            continue
        data = stored.read_bytes()
        if stored.name.endswith(".enc"):
            if cipher is None:
                raise SystemExit(f"{stored.name} is encrypted and {KEY_ENV} is not set.")
            try:
                data = cipher.decrypt(data)
            except InvalidToken:
                raise SystemExit(f"{stored.name} cannot be opened with this {KEY_ENV}.") from None
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            zf.extractall(folder)
        restored += 1
    return restored


def main(argv: List[str]) -> int:
    if argv not in (["lock"], ["unlock"]):
        print(__doc__)
        return 2
    settings = Settings()
    store = StateStore(settings.resolved_state_dir, settings.resolved_docs_dir)
    secret = os.environ.get(KEY_ENV, "")
    if argv == ["unlock"]:
        print(f"{unlock(store, secret)} product folder(s) restored.")
        return 0
    unsaved = lock(store, secret)
    if unsaved:
        print(f"::error::Not saved, because {KEY_ENV} is missing: {', '.join(unsaved)}")
    return 1 if unsaved else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
