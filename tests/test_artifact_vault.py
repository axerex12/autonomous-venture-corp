"""The repo is public: a paid product's files are stored encrypted or not at all, and come back unchanged."""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from avc.artifact_vault import KEY_ENV, lock, main, unlock
from avc.models import VentureRecord, VentureType
from avc.state import StateStore

KEY = "k" * 40
CODE = "const secretSauce = 42;"


def _store(root: Path) -> StateStore:
    store = StateStore(root / "state", root / "docs")
    for name, meta in (("ven_paid", {}), ("ven_free", {"demand_evidence": {"free_tool": {"title": "T"}}})):
        store.upsert_venture(VentureRecord(venture_id=name, title=name, venture_type=VentureType.DIGITAL_PRODUCT,
                                           metadata=meta))
        (store.venture_artifact_dir(name) / "js").mkdir()
        (store.artifacts_dir / name / "js" / "app.js").write_text(CODE, encoding="utf-8")
    (store.venture_artifact_dir("ven_unknown") / "a.js").write_text(CODE, encoding="utf-8")  # no record: may be paid
    return store


def _stored(store: StateStore) -> dict:
    return {p.name: p.read_bytes() for p in store.artifacts_dir.iterdir() if p.is_file()}


def test_files_come_back_unchanged_and_only_free_ones_are_readable(tmp_path: Path) -> None:
    store = _store(tmp_path / "a")
    assert lock(store, KEY) == []
    stored = _stored(store)
    assert set(stored) == {"ven_paid.zip.enc", "ven_unknown.zip.enc", "ven_free.zip"}
    assert not any(b"app.js" in data or b"PK" == data[:2] for name, data in stored.items() if name.endswith(".enc"))
    assert lock(store, KEY) == [] and _stored(store) == stored  # nothing changed: nothing new to commit

    fresh = StateStore(tmp_path / "b" / "state", tmp_path / "b" / "docs")
    for name, data in stored.items():
        (fresh.artifacts_dir / name).write_bytes(data)
    assert unlock(fresh, KEY) == 3
    assert (fresh.artifacts_dir / "ven_paid" / "js" / "app.js").read_text(encoding="utf-8") == CODE
    (fresh.artifacts_dir / "ven_paid" / "js" / "app.js").write_text("newer", encoding="utf-8")
    assert unlock(fresh, KEY) == 0  # work in progress is never overwritten
    lock(fresh, KEY)
    assert _stored(fresh)["ven_paid.zip.enc"] != stored["ven_paid.zip.enc"]


def test_without_the_right_key_nothing_paid_is_stored_or_opened(tmp_path: Path, monkeypatch, capsys) -> None:
    store = _store(tmp_path)
    assert lock(store, "") == ["ven_paid", "ven_unknown"] and set(_stored(store)) == {"ven_free.zip"}
    monkeypatch.setenv("AVC_ROOT_DIR", str(tmp_path))
    monkeypatch.setenv("AVC_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("AVC_DOCS_DIR", str(tmp_path / "docs"))
    monkeypatch.delenv(KEY_ENV, raising=False)
    assert main(["lock"]) == 1 and "::error::" in capsys.readouterr().out
    monkeypatch.setenv(KEY_ENV, "too short")
    with pytest.raises(SystemExit, match="shorter than 32"):
        main(["lock"])
    lock(store, KEY)
    other = StateStore(tmp_path / "other" / "state", tmp_path / "other" / "docs")
    (other.artifacts_dir / "ven_paid.zip.enc").write_bytes(_stored(store)["ven_paid.zip.enc"])
    for wrong, message in (("", "is not set"), ("x" * 40, "cannot be opened")):
        with pytest.raises(SystemExit, match=message):
            unlock(other, wrong)
    assert not (other.artifacts_dir / "ven_paid").exists()


def test_git_never_takes_a_plain_product_folder() -> None:
    root = Path(__file__).resolve().parents[1]
    ignored = subprocess.run(["git", "check-ignore", "state/artifacts/ven_x/bundle.zip", "state/artifacts/ven_x/js/app.js",
                              "state/artifacts/ven_x.zip.enc", "state/ventures.json"], cwd=root, capture_output=True, text=True)
    if ignored.returncode == 128:
        pytest.skip("not a git checkout")
    assert ignored.stdout.split() == ["state/artifacts/ven_x/bundle.zip", "state/artifacts/ven_x/js/app.js"]
