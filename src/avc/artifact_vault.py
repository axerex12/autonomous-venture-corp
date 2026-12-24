"""Keeps product files out of public view: the repository that carries them between sprints is public.

Git ignores the plain folders state/artifacts/<project>/. Before the commit `lock` stores each one as a single file:
encrypted, or, without a key, as a plain zip when exactly these files are out for free anyway. `unlock` puts the folders back.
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

from avc.book import Book
from avc.config import Settings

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


def _opened(cipher: Fernet, locked: Path) -> Optional[bytes]:
    try:
        return cipher.decrypt(locked.read_bytes())
    except InvalidToken:  # stored with a key from before; the folder beside it is the newer copy
        return None


def closed(state: Path, secret: str) -> List[str]:
    """The stored files this key does not open; one of them is enough to stop every live sprint."""
    cipher = _cipher(secret)
    return [p.name for p in sorted((Path(state) / "artifacts").glob("*.zip.enc")) if cipher is None or _opened(cipher, p) is None]


def lock(state: Path, secret: str) -> List[str]:
    """Store every project folder; returns the ones that could not be stored because the key is missing."""
    cipher, unsaved, vault = _cipher(secret), [], Path(state) / "artifacts"
    # without a key, only what everybody can already download is stored, readable. A changed version of a free thing is not that:
    # it can be the start of something paid, and what is once in the public repository stays in its history
    book = Book(state)
    public = {p.slug for p in book.projects if p.status == "listed" and p.price_cents <= 0 and p.sold_at <= 0 and not p.shop.get("product") and p.digest == book.digest(p)}
    for folder in sorted(p for p in vault.glob("*") if p.is_dir() and not p.name.startswith(".") and any(p.iterdir())):
        data, plain, locked = _zip(folder), vault / f"{folder.name}.zip", vault / f"{folder.name}.zip.enc"
        if cipher is None and folder.name in public:
            plain.write_bytes(data)
            locked.unlink(missing_ok=True)
        elif cipher is None:
            unsaved.append(folder.name)
        else:
            if not locked.exists() or _opened(cipher, locked) != data:
                locked.write_bytes(cipher.encrypt(data))
            plain.unlink(missing_ok=True)
    return unsaved


def unlock(state: Path, secret: str) -> int:
    """Put the stored folders back. A folder that is already there is newer than its stored copy and stays."""
    cipher, restored, vault = _cipher(secret), 0, Path(state) / "artifacts"
    for stored in sorted(vault.glob("*.zip*")):
        folder = vault / stored.name.split(".zip")[0]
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
    state, secret = Settings().state, os.environ.get(KEY_ENV, "")
    if argv == ["unlock"]:
        print(f"{unlock(state, secret)} project folder(s) restored.")
        return 0
    unsaved = lock(state, secret)
    if unsaved:
        print(f"::error::Not saved, because {KEY_ENV} is missing: {', '.join(unsaved)}")
    return 1 if unsaved else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
