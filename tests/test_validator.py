"""Unit tests for src/avc/validator.py."""

from __future__ import annotations

import builtins
import shutil
from pathlib import Path
import sys
from types import ModuleType
import zipfile

import pytest

from avc.models import QAOutcome
from avc.validator import (
    ValidationResult,
    check_js_syntax,
    check_playwright_render,
    validate_artifact_dir,
    validate_bundle_zip,
)


def _write_valid_artifact_dir(root: Path, *, extra_html: str = "", extra_js: str = "") -> Path:
    root.mkdir(parents=True, exist_ok=True)
    html = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>Prospect Pipeline Tracker</title>
  <link rel="stylesheet" href="styles.css">
</head>
<body>
  <main>
    <h1>Prospect Pipeline Tracker</h1>
    <p>Manage outreach leads, log follow-ups, and export structured CSV reports offline.</p>
    <form id="lead-form">
      <input id="name-input" type="text" placeholder="Prospect Name" required>
      <textarea id="notes-input" placeholder="Enter notes or next steps..."></textarea>
      <button type="submit">Add Prospect</button>
      <button type="button" id="export-btn">Export CSV</button>
    </form>
    {extra_html}
    <script type="application/json" id="seed-data">{{"version": 1, "items": ["alpha", "beta"]}}</script>
  </main>
  <script src="app.js"></script>
</body>
</html>
"""
    css = """body {
  font-family: system-ui, -apple-system, sans-serif;
  background: #0f172a;
  color: #f8fafc;
  margin: 0;
  padding: 24px;
}
main {
  max-width: 760px;
  margin: 0 auto;
}
button {
  cursor: pointer;
  padding: 8px 14px;
}
"""
    js = f"""const STORAGE_KEY = "avc_prospect_pipeline_v1";

function loadProspects() {{
  try {{
    const raw = localStorage.getItem(STORAGE_KEY);
    return raw ? JSON.parse(raw) : [];
  }} catch (err) {{
    return [];
  }}
}}

function saveProspects(items) {{
  localStorage.setItem(STORAGE_KEY, JSON.stringify(items));
}}

function exportCsv(items) {{
  const rows = ["name,notes"].concat(
    items.map((item) => `"${{item.name}}","${{item.notes}}"`)
  );
  const blob = new Blob([rows.join("\\n")], {{ type: "text/csv" }});
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = "prospects.csv";
  link.click();
}}

document.addEventListener("DOMContentLoaded", () => {{
  const form = document.getElementById("lead-form");
  const exportBtn = document.getElementById("export-btn");
  let items = loadProspects();

  if (form) {{
    form.addEventListener("submit", (event) => {{
      event.preventDefault();
      const nameEl = document.getElementById("name-input");
      const notesEl = document.getElementById("notes-input");
      items.push({{ name: nameEl.value, notes: notesEl.value }});
      saveProspects(items);
    }});
  }}

  if (exportBtn) {{
    exportBtn.addEventListener("click", () => exportCsv(items));
  }}
}});
{extra_js}
"""
    guide = (
        "# Prospect Pipeline Tracker Guide\n\n"
        "This offline-first workspace helps solo founders track outbound prospects, "
        "record follow-up notes, persist state automatically in browser localStorage, "
        "and export clean CSV snapshots for CRM import or weekly pipeline reviews. "
        "Open index.html in any modern browser, add prospects with the form, and click Export CSV."
    )
    readme = "# Prospect Pipeline Tracker\n\nOpen index.html in your browser to start."

    (root / "index.html").write_text(html, encoding="utf-8")
    (root / "styles.css").write_text(css, encoding="utf-8")
    (root / "app.js").write_text(js, encoding="utf-8")
    (root / "guide.md").write_text(guide, encoding="utf-8")
    (root / "README.md").write_text(readme, encoding="utf-8")
    return root


def test_validation_result_defaults() -> None:
    res = ValidationResult(passed=True)
    assert res.passed is True
    assert res.errors == []
    assert res.warnings == []
    assert res.metrics == {}


def test_valid_artifact_dir_passes_and_allows_html_placeholder_attribute(
    tmp_path: Path,
) -> None:
    app_dir = _write_valid_artifact_dir(
        tmp_path / "app",
        extra_html='<input type="email" data-placeholder="TBD" placeholder="placeholder text inside attribute">',
    )
    res = validate_artifact_dir(app_dir, enable_playwright=False)

    assert res.passed is True, f"Unexpected errors: {res.errors}"
    assert res.errors == []
    assert res.metrics["file_count"] == 3
    assert res.metrics["total_code_bytes"] >= 1800
    assert res.metrics["guide_chars"] >= 300
    assert res.metrics["has_local_storage"] is True
    assert res.metrics["has_export"] is True
    assert res.metrics["has_interactivity"] is True
    assert res.metrics["js_syntax_checked"] is True
    assert res.metrics["playwright_checked"] is False


@pytest.mark.parametrize(
    "marker",
    [
        "TODO",
        "FIXME",
        "TBD",
        "Lorem ipsum dolor sit amet",
        "[insert price here]",
        "Coming Soon",
        "This is placeholder text for now",
        "Replace me with real copy",
    ],
)
def test_unfinished_markers_in_visible_text_are_flagged(
    tmp_path: Path, marker: str
) -> None:
    app_dir = _write_valid_artifact_dir(
        tmp_path / "bad_text",
        extra_html=f"<p>{marker}</p>",
    )
    res = validate_artifact_dir(app_dir, enable_playwright=False)
    assert res.passed is False
    assert any("unfinished marker" in err.lower() for err in res.errors)


def test_unfinished_markers_in_html_comment_and_js_and_css_are_flagged(
    tmp_path: Path,
) -> None:
    app_dir = _write_valid_artifact_dir(
        tmp_path / "bad_comments",
        extra_html="<!-- TODO: finish pricing table -->",
        extra_js="\n// FIXME: handle edge case\n",
    )
    (app_dir / "styles.css").write_text(
        (app_dir / "styles.css").read_text(encoding="utf-8") + "\n/* coming soon */\n",
        encoding="utf-8",
    )
    res = validate_artifact_dir(app_dir, enable_playwright=False)
    assert res.passed is False
    assert any("comment" in err.lower() for err in res.errors)
    assert any("app.js" in err for err in res.errors)
    assert any("styles.css" in err for err in res.errors)


def test_metadata_jsons_are_excluded_from_code_bytes(tmp_path: Path) -> None:
    app_dir = _write_valid_artifact_dir(tmp_path / "meta_excl")
    baseline = validate_artifact_dir(app_dir, enable_playwright=False)

    for meta_name in (
        "growth_kit.json",
        "spec.json",
        "lemonsqueezy_dryrun.json",
        "promo_posts.json",
        "devto_dryrun.json",
        "bluesky_dryrun.json",
    ):
        (app_dir / meta_name).write_text('{"huge": "' + ("x" * 5000) + '"}', encoding="utf-8")

    with_meta = validate_artifact_dir(app_dir, enable_playwright=False)
    assert with_meta.metrics["total_code_bytes"] == baseline.metrics["total_code_bytes"]
    assert with_meta.metrics["file_count"] == baseline.metrics["file_count"]

    (app_dir / "presets.json").write_text('{"presets": [1, 2, 3]}', encoding="utf-8")
    with_data_json = validate_artifact_dir(app_dir, enable_playwright=False)
    assert with_data_json.metrics["file_count"] == baseline.metrics["file_count"] + 1
    assert with_data_json.metrics["total_code_bytes"] > baseline.metrics["total_code_bytes"]


def test_richness_and_completeness_failures(tmp_path: Path) -> None:
    app_dir = tmp_path / "minimal"
    app_dir.mkdir()
    (app_dir / "index.html").write_text(
        "<html><body><p>Hello</p><script>const x = 1;</script></body></html>",
        encoding="utf-8",
    )
    res = validate_artifact_dir(
        app_dir,
        require_persistence=True,
        require_export=True,
        min_code_bytes=1800,
        min_guide_chars=300,
        require_docs=True,
        enable_playwright=False,
    )
    assert res.passed is False
    joined = "\n".join(res.errors)
    assert "below minimum 1800 bytes" in joined
    assert "guide.md" in joined
    assert "interactive JavaScript" in joined
    assert "localStorage" in joined
    assert "export mechanism" in joined


def test_optional_flags_allow_skipping_docs_persistence_and_export(
    tmp_path: Path,
) -> None:
    app_dir = _write_valid_artifact_dir(tmp_path / "relaxed")
    (app_dir / "guide.md").unlink()
    (app_dir / "app.js").write_text(
        "document.addEventListener('click', () => { console.log('clicked'); });",
        encoding="utf-8",
    )
    res = validate_artifact_dir(
        app_dir,
        require_persistence=False,
        require_export=False,
        min_code_bytes=200,
        require_docs=False,
        enable_playwright=False,
    )
    assert res.passed is True, f"Unexpected errors: {res.errors}"


def test_broken_local_asset_references_fail(tmp_path: Path) -> None:
    app_dir = _write_valid_artifact_dir(
        tmp_path / "broken_refs",
        extra_html='<script src="missing.js"></script><link rel="stylesheet" href="missing.css">',
    )
    res = validate_artifact_dir(app_dir, enable_playwright=False)
    assert res.passed is False
    assert any("missing.js" in err for err in res.errors)
    assert any("missing.css" in err for err in res.errors)


def test_check_js_syntax_with_node_and_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    assert check_js_syntax({"ok.js": "const a = 1; const fn = (x) => x + a;"}) == []

    bad_errors = check_js_syntax({"broken.js": "function oops( { return 1; }"})
    assert len(bad_errors) == 1
    assert "broken.js" in bad_errors[0]

    # Force balanced-delimiter fallback by hiding node
    monkeypatch.setattr("avc.validator.shutil.which", lambda _name: None)
    assert check_js_syntax({"ok.js": "const s = '(unclosed inside string'; const arr = [1, 2];"}) == []
    fallback_errors = check_js_syntax({"bad.js": "function f() { return [1, 2; }"})
    assert len(fallback_errors) == 1
    assert "bad.js" in fallback_errors[0]


def test_invalid_inline_js_fails_while_json_script_is_ignored(tmp_path: Path) -> None:
    app_dir = _write_valid_artifact_dir(
        tmp_path / "inline_js",
        extra_html='<script>const broken = (1 + 2;</script>',
    )
    res = validate_artifact_dir(app_dir, enable_playwright=False)
    assert res.passed is False
    assert any("inline" in err.lower() or "syntax error" in err.lower() for err in res.errors)


def test_playwright_missing_returns_warning_without_failing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app_dir = _write_valid_artifact_dir(tmp_path / "pw_missing")
    real_import = builtins.__import__

    def fake_import(name: str, *args: object, **kwargs: object) -> object:
        if name.startswith("playwright"):
            raise ImportError("No module named 'playwright'")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    errors, warnings, metrics = check_playwright_render(app_dir / "index.html")
    assert errors == []
    assert len(warnings) == 1
    assert metrics["playwright_checked"] is False
    assert metrics["playwright_outcome"] == QAOutcome.SKIPPED.value

    res = validate_artifact_dir(app_dir, enable_playwright=True)
    assert res.passed is True
    assert res.outcome == QAOutcome.PASSED
    assert res.mandatory_passed is True
    assert res.metrics["playwright_checked"] is False
    assert len(res.warnings) == 1
    pw_check = next(c for c in res.checks if c.name == "playwright_render")
    assert pw_check.outcome == QAOutcome.SKIPPED and pw_check.mandatory is False

    res_req = validate_artifact_dir(app_dir, enable_playwright=True, require_playwright=True)
    assert res_req.passed is False
    assert res_req.outcome == QAOutcome.FAILED
    assert res_req.mandatory_passed is False
    assert any("Mandatory Playwright" in e for e in res_req.errors)


def test_playwright_mocked_runtime_checks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app_dir = _write_valid_artifact_dir(tmp_path / "pw_mock")

    class _FakeLocator:
        def __init__(self, count_val: int) -> None:
            self._count = count_val

        def count(self) -> int:
            return self._count

    class _FakePage:
        def __init__(self, text: str, interactive_count: int, emit_errors: bool) -> None:
            self._handlers: dict[str, list[object]] = {}
            self._text = text
            self._interactive_count = interactive_count
            self._emit_errors = emit_errors

        def on(self, event: str, cb: object) -> None:
            self._handlers.setdefault(event, []).append(cb)

        def goto(self, _url: str, wait_until: str = "load") -> None:
            assert wait_until == "load"
            if self._emit_errors:
                for cb in self._handlers.get("pageerror", []):
                    cb(RuntimeError("boom"))  # type: ignore[operator]

        def evaluate(self, _expr: str) -> str:
            return self._text

        def locator(self, _selector: str) -> _FakeLocator:
            return _FakeLocator(self._interactive_count)

    class _FakeBrowser:
        def __init__(self, page: _FakePage) -> None:
            self._page = page

        def new_page(self) -> _FakePage:
            return self._page

        def close(self) -> None:
            pass

    class _FakeContext:
        def __init__(self, page: _FakePage) -> None:
            self.chromium = type(
                "_Chromium",
                (),
                {"launch": lambda _self, headless=True: _FakeBrowser(page)},
            )()

        def __enter__(self) -> _FakeContext:
            return self

        def __exit__(self, *_args: object) -> None:
            pass

    def install_fake_playwright(text: str, count: int, emit_errors: bool) -> None:
        pw_mod = ModuleType("playwright")
        sync_mod = ModuleType("playwright.sync_api")
        sync_mod.sync_playwright = lambda: _FakeContext(_FakePage(text, count, emit_errors))  # type: ignore[attr-defined]
        monkeypatch.setitem(sys.modules, "playwright", pw_mod)
        monkeypatch.setitem(sys.modules, "playwright.sync_api", sync_mod)

    install_fake_playwright("A" * 80, 3, False)
    errs, warns, metrics = check_playwright_render(app_dir / "index.html")
    assert errs == []
    assert warns == []
    assert metrics["playwright_checked"] is True
    assert metrics["rendered_text_chars"] == 80
    assert metrics["interactive_element_count"] == 3

    install_fake_playwright("short", 0, True)
    errs2, _warns2, metrics2 = check_playwright_render(app_dir / "index.html")
    assert metrics2["playwright_checked"] is True
    assert any("Runtime pageerror" in e for e in errs2)
    assert any("too short" in e for e in errs2)
    assert any("no interactive elements" in e for e in errs2)


def test_validate_bundle_zip_success_and_failures(tmp_path: Path) -> None:
    app_dir = _write_valid_artifact_dir(tmp_path / "src_app")
    good_zip = tmp_path / "bundle.zip"
    with zipfile.ZipFile(good_zip, "w") as zf:
        for file_path in app_dir.iterdir():
            zf.write(file_path, arcname=file_path.name)

    ok_res = validate_bundle_zip(good_zip, enable_playwright=False)
    assert ok_res.passed is True, f"Unexpected errors: {ok_res.errors}"

    missing_readme_zip = tmp_path / "missing_readme.zip"
    with zipfile.ZipFile(missing_readme_zip, "w") as zf:
        for file_path in app_dir.iterdir():
            if file_path.name != "README.md":
                zf.write(file_path, arcname=file_path.name)

    missing_res = validate_bundle_zip(missing_readme_zip, enable_playwright=False)
    assert missing_res.passed is False
    assert any("README.md" in err for err in missing_res.errors)

    corrupt_zip = tmp_path / "corrupt.zip"
    corrupt_zip.write_bytes(b"not a valid zip file")
    corrupt_res = validate_bundle_zip(corrupt_zip, enable_playwright=False)
    assert corrupt_res.passed is False
    assert any("corrupted" in err.lower() for err in corrupt_res.errors)


def _gate_errors(app_dir: Path) -> str:
    from avc.validator import validate_artifact_dir as validate
    return "\n".join(validate(app_dir, enable_playwright=False).errors)


def test_the_valid_fixture_passes_every_build_gate(tmp_path: Path) -> None:
    assert _gate_errors(_write_valid_artifact_dir(tmp_path / "ok")) == ""


def test_build_gates_catch_what_qa_kept_rejecting(tmp_path: Path) -> None:
    # 2026-12-14: patterns from the playbook's 13 QA rejections
    app_dir = _write_valid_artifact_dir(
        tmp_path / "bad", extra_html='<button id="ghost">Ghost</button>',
        extra_js='const panel = document.getElementById("nowhere");')
    (app_dir / "lib.js").write_text("export function f() { return 1; }\n", encoding="utf-8")
    (app_dir / "index.html").write_text((app_dir / "index.html").read_text(encoding="utf-8").replace(
        "</body>", '<script src="lib.js"></script></body>'), encoding="utf-8")
    (app_dir / "data.js").write_text("const DAYS = Array.from({length: 30}, (_, i) => ({ title: 'Module ' + i }));",
                                     encoding="utf-8")
    (app_dir / "core.py").write_text("def score(text):\n    pass\n", encoding="utf-8")
    (app_dir / "test_core.py").write_text("def test_score():\n    score('x')\n", encoding="utf-8")
    (app_dir / "guide.md").write_text((app_dir / "guide.md").read_text(encoding="utf-8")
                                      + "\nInstall the `extension/manifest.json` first.", encoding="utf-8")
    errors = _gate_errors(app_dir)
    for expected in ('<button id="ghost"> has no handler', "looks up #nowhere", "lib.js uses import/export",
                     "data.js generates its dataset", "core.py is a stub", "test_core.py has no assert",
                     "guide.md mentions extension/manifest.json"):
        assert expected in errors, expected


def test_read_only_saving_and_delegated_handlers(tmp_path: Path) -> None:
    app_dir = _write_valid_artifact_dir(tmp_path / "ro")
    js = (app_dir / "app.js").read_text(encoding="utf-8")
    (app_dir / "app.js").write_text(js.replace("localStorage.setItem", "console.log"), encoding="utf-8")
    assert "never writes it" in _gate_errors(app_dir)
    # one parent listener that reads event.target serves buttons the script never names
    app_dir = _write_valid_artifact_dir(tmp_path / "dlg", extra_html='<button id="ghost">Ghost</button>',
                                        extra_js="document.addEventListener('click', (e) => console.log(e.target));")
    assert "has no handler" not in _gate_errors(app_dir)


def test_the_word_todo_on_a_page_is_no_unfinished_marker(tmp_path: Path) -> None:
    todo_app = _write_valid_artifact_dir(tmp_path / "todo_app", extra_html="<h2>My Todo list</h2>",
                                         extra_js="\nconst todoItems = []; // one entry per todo\n")
    assert validate_artifact_dir(todo_app, enable_playwright=False).passed
    for i, marker in enumerate(["// todo: finish this", "// Todo implement export", "/* TODO list export is missing */",
                                "/**\n * todo: finish\n */", "// step 1\n// todo"]):
        unfinished = _write_valid_artifact_dir(tmp_path / f"unfinished{i}", extra_js=f"\n{marker}\n")
        assert not validate_artifact_dir(unfinished, enable_playwright=False).passed, marker


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_a_syntax_error_reaches_the_repair_step_with_line_and_message() -> None:
    [error] = check_js_syntax({"app.js": "const ok = 1;\nconst x = ;\n"})
    assert error == "JS syntax error in app.js: line 2: SyntaxError: Unexpected token ';' in `const x = ;`"
