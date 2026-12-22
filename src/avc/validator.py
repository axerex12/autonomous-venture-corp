"""Deterministic static, JS-syntax, and headless-render validation for venture artifacts."""

from __future__ import annotations

import ast
import functools
from html.parser import HTMLParser
import http.server
from pathlib import Path
import re
import shutil
import socketserver
import subprocess
import tempfile
import threading
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse
import zipfile

from pydantic import BaseModel, Field

from avc.models import QACheckResult, QAOutcome

EXCLUDED_METADATA_JSONS = frozenset(
    {
        "growth_kit.json",
        "spec.json",
        "launch_kit.json",
        "lemonsqueezy_dryrun.json",
        "polar_dryrun.json",
        "stripe_dryrun.json",
        "publish_state_polar.json",
        "publish_state_stripe.json",
        "publish_state_lemonsqueezy.json",
        "modal_dryrun.json",
        "promo_posts.json",
        "promo_render_spec.json",
        "devto_dryrun.json",
        "bluesky_dryrun.json",
        "hashnode_dryrun.json",
        "indexnow_dryrun.json",
    }
)

UNFINISHED_MARKER_PATTERNS: Tuple[Tuple[str, re.Pattern[str]], ...] = (
    # the word "Todo" on a page is normal English; the marker is in capitals or starts a comment
    ("TODO", re.compile(r"\bTODO\b(?! list| app)|(?im:(?:(?<!:)//|/\*|<!--|^\s*\*\s)\s*todo\b)")),
    ("FIXME", re.compile(r"\bFIXME\b", re.IGNORECASE)),
    ("TBD", re.compile(r"\bTBD\b", re.IGNORECASE)),
    ("lorem ipsum", re.compile(r"lorem\s+ipsum", re.IGNORECASE)),
    ("[insert ...]", re.compile(r"\[insert\s+[^\]]+\]", re.IGNORECASE)),
    ("coming soon", re.compile(r"\bcoming\s+soon\b", re.IGNORECASE)),
    ("placeholder text", re.compile(r"\bplaceholder\s+text\b", re.IGNORECASE)),
    ("replace me", re.compile(r"\breplace\s+me\b", re.IGNORECASE)),
)

INTERACTIVE_JS_PATTERN = re.compile(
    r"(addEventListener\b|\bonclick\b|\bfunction\b|=>)",
    re.IGNORECASE,
)
LOCAL_STORAGE_PATTERN = re.compile(r"\blocalStorage\b")
EXPORT_PATTERN = re.compile(
    r"(\bBlob\b|\bdownload\b|\bcreateObjectURL\b|text/csv|application/json)"
)
REAL_HTML_ELEMENT_TAGS = frozenset(
    {
        "body",
        "main",
        "section",
        "article",
        "header",
        "footer",
        "nav",
        "aside",
        "div",
        "form",
        "table",
        "button",
        "input",
        "select",
        "textarea",
        "h1",
        "h2",
        "p",
        "ul",
        "ol",
        "canvas",
        "svg",
    }
)


class ValidationResult(BaseModel):
    """Structured result of static + dynamic artifact validation."""

    passed: bool
    outcome: QAOutcome = QAOutcome.PASSED
    mandatory_passed: bool = True
    errors: List[str] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)
    metrics: Dict[str, Any] = Field(default_factory=dict)
    checks: List[QACheckResult] = Field(default_factory=list)


class _ArtifactHTMLParser(HTMLParser):
    """HTMLParser subclass separating visible text, comments, and inline scripts from tag attributes."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.visible_text_parts: List[str] = []
        self.comments: List[str] = []
        self.inline_scripts: List[Tuple[str, str]] = []
        self.inline_styles: List[str] = []
        self.script_srcs: List[str] = []
        self.stylesheet_hrefs: List[str] = []
        self.tags_seen: set[str] = set()
        self.ids: set[str] = set()
        self.buttons: List[Dict[str, str]] = []
        self.module_srcs: set[str] = set()

        self._in_script = False
        self._script_type = ""
        self._script_buf: List[str] = []
        self._in_style = False
        self._style_buf: List[str] = []

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        lower_tag = tag.lower()
        self.tags_seen.add(lower_tag)
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        if attr_map.get("id", "").strip():
            self.ids.add(attr_map["id"].strip())
        if lower_tag == "button":
            self.buttons.append(attr_map)

        if lower_tag == "script":
            src = attr_map.get("src", "").strip()
            if src:
                self.script_srcs.append(src)
                if attr_map.get("type", "").strip().lower() == "module":
                    self.module_srcs.add(src)
            else:
                self._in_script = True
                self._script_type = attr_map.get("type", "").strip().lower()
                self._script_buf = []
        elif lower_tag == "style":
            self._in_style = True
            self._style_buf = []
        elif lower_tag == "link":
            rel = attr_map.get("rel", "").lower().split()
            href = attr_map.get("href", "").strip()
            if "stylesheet" in rel and href:
                self.stylesheet_hrefs.append(href)

    def handle_endtag(self, tag: str) -> None:
        lower_tag = tag.lower()
        if lower_tag == "script" and self._in_script:
            content = "".join(self._script_buf)
            if content.strip():
                self.inline_scripts.append((self._script_type, content))
            self._in_script = False
            self._script_type = ""
            self._script_buf = []
        elif lower_tag == "style" and self._in_style:
            content = "".join(self._style_buf)
            if content.strip():
                self.inline_styles.append(content)
            self._in_style = False
            self._style_buf = []

    def handle_data(self, data: str) -> None:
        if self._in_script:
            self._script_buf.append(data)
        elif self._in_style:
            self._style_buf.append(data)
        else:
            self.visible_text_parts.append(data)

    def handle_comment(self, data: str) -> None:
        self.comments.append(data)

    @property
    def visible_text(self) -> str:
        return " ".join(part.strip() for part in self.visible_text_parts if part.strip())


def _find_unfinished_markers(text: str, location: str) -> List[str]:
    """Scan a text segment for genuine unfinished placeholder/TODO markers."""
    if not text:
        return []
    found: List[str] = []
    for label, pattern in UNFINISHED_MARKER_PATTERNS:
        if pattern.search(text):
            found.append(f"{location} contains unfinished marker '{label}'.")
    return found


def _is_external_ref(ref: str) -> bool:
    """Return True if a script/stylesheet reference is external or non-file URI."""
    lower = ref.strip().lower()
    if not lower or lower.startswith("//"):
        return True
    parsed = urlparse(lower)
    return parsed.scheme in {"http", "https", "data", "blob", "mailto", "javascript"}


def _resolve_local_ref(artifact_dir: Path, ref: str) -> Optional[Path]:
    """Resolve a local relative asset reference inside artifact_dir, or None if invalid."""
    clean = ref.split("#", 1)[0].split("?", 1)[0].strip()
    if not clean:
        return None
    root = artifact_dir.resolve()
    target = (root / clean).resolve()
    try:
        target.relative_to(root)
    except ValueError:
        return None
    return target


def _balanced_delimiter_check(source_name: str, code: str) -> List[str]:
    """Fallback JS syntax sanity check for balanced (), {}, [] ignoring strings and comments."""
    pairs = {"(": ")", "{": "}", "[": "]"}
    closing = {")": "(", "}": "{", "]": "["}
    stack: List[Tuple[str, int]] = []

    i = 0
    n = len(code)
    line = 1
    in_line_comment = False
    in_block_comment = False
    quote_char = ""
    escaped = False

    while i < n:
        ch = code[i]
        nxt = code[i + 1] if i + 1 < n else ""

        if ch == "\n":
            line += 1
            in_line_comment = False
            escaped = False
            i += 1
            continue

        if in_line_comment:
            i += 1
            continue

        if in_block_comment:
            if ch == "*" and nxt == "/":
                in_block_comment = False
                i += 2
            else:
                i += 1
            continue

        if quote_char:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == quote_char:
                quote_char = ""
            i += 1
            continue

        if ch == "/" and nxt == "/":
            in_line_comment = True
            i += 2
            continue
        if ch == "/" and nxt == "*":
            in_block_comment = True
            i += 2
            continue
        if ch in {"'", '"', "`"}:
            quote_char = ch
            i += 1
            continue

        if ch in pairs:
            stack.append((ch, line))
        elif ch in closing:
            if not stack or stack[-1][0] != closing[ch]:
                return [
                    f"JS syntax error in {source_name} (line {line}): unmatched '{ch}'."
                ]
            stack.pop()

        i += 1

    if stack:
        open_ch, open_line = stack[-1]
        return [
            f"JS syntax error in {source_name} (line {open_line}): unclosed '{open_ch}'."
        ]
    return []


def check_js_syntax(js_sources: Dict[str, str]) -> List[str]:
    """Validate JS syntax for each source using `node --check` or balanced-delimiter fallback."""
    if not js_sources:
        return []

    errors: List[str] = []
    node_bin = shutil.which("node")

    if node_bin:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_root = Path(tmp_dir)
            for idx, (name, code) in enumerate(js_sources.items()):
                if not code.strip():
                    continue
                tmp_file = tmp_root / f"check_{idx}.js"
                tmp_file.write_text(code, encoding="utf-8")
                try:
                    proc = subprocess.run(
                        [node_bin, "--check", str(tmp_file)],
                        capture_output=True,
                        text=True,
                        timeout=10,
                    )
                    if proc.returncode != 0:
                        detail = (proc.stderr or proc.stdout or "syntax error").strip()
                        # node prints "file:line", the source line, a marker line, then the message
                        lines = detail.splitlines() or ["syntax error"]
                        at = re.search(r":(\d+)$", lines[0])
                        message = next((x for x in lines if "Error:" in x), lines[0])
                        errors.append(f"JS syntax error in {name}: " + (
                            f"line {at.group(1)}: {message} in `{lines[1].strip()[:160]}`"
                            if at and len(lines) > 1 else message))
                except subprocess.TimeoutExpired:
                    errors.append(f"JS syntax check timed out for {name}.")
                except OSError:
                    errors.extend(_balanced_delimiter_check(name, code))
        return errors

    for name, code in js_sources.items():
        if code.strip():
            errors.extend(_balanced_delimiter_check(name, code))
    return errors


def check_playwright_render(
    index_html_path: Path,
    *,
    screenshot_dir: Optional[Path] = None,
    sandbox: Optional[Any] = None,
    require_playwright: Optional[bool] = None,
) -> Tuple[List[str], List[str], Dict[str, Any]]:
    """Render index.html in headless Chromium (or isolated sandbox) to catch runtime errors, focus loss, and empty renders."""
    effective_mandatory = True if (require_playwright is True or (require_playwright is None and sandbox is not None)) else False
    if sandbox is not None:
        try:
            res = sandbox.run_web_check(index_html_path.parent, mandatory=effective_mandatory)
        except TypeError:
            res = sandbox.run_web_check(index_html_path.parent)
        metrics: Dict[str, Any] = dict(res.metrics)
        metrics["screenshots"] = list(res.screenshots)
        metrics["sandbox_backend"] = getattr(sandbox, "name", "sandbox")
        res_outcome = getattr(res, "outcome", QAOutcome.PASSED if res.passed else QAOutcome.FAILED)
        if isinstance(res_outcome, str):
            try:
                res_outcome = QAOutcome(res_outcome)
            except ValueError:
                res_outcome = QAOutcome.PASSED if res.passed else QAOutcome.FAILED
        errors: List[str] = list(res.errors)
        warnings: List[str] = list(res.warnings)
        if res_outcome == QAOutcome.FAILED or (effective_mandatory and res_outcome != QAOutcome.PASSED):
            if not errors:
                errors.append(
                    f"Mandatory sandbox render check {res_outcome.value.lower()} ({metrics['sandbox_backend']})."
                )
            res_outcome = QAOutcome.FAILED
        metrics["playwright_outcome"] = res_outcome.value
        metrics["playwright_mandatory"] = effective_mandatory
        return errors, warnings, metrics

    errors = []
    warnings = []
    metrics = {
        "playwright_checked": False,
        "playwright_mandatory": effective_mandatory,
        "playwright_outcome": QAOutcome.SKIPPED.value,
    }

    try:
        from playwright.sync_api import sync_playwright  # type: ignore[import-not-found]
    except ImportError:
        msg = "Playwright is not installed; headless browser render check did not run."
        if effective_mandatory:
            errors.append(f"Mandatory Playwright check failed: {msg}")
            metrics["playwright_outcome"] = QAOutcome.FAILED.value
        else:
            warnings.append("Playwright is not installed; skipped headless browser render check.")
            metrics["playwright_outcome"] = QAOutcome.SKIPPED.value
        return errors, warnings, metrics

    if not index_html_path.exists():
        errors.append(f"Cannot render missing file: {index_html_path}")
        return errors, warnings, metrics

    page_errors: List[str] = []
    console_errors: List[str] = []
    failed_local_requests: List[str] = []

    class _QuietHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
        daemon_threads = True

    class _QuietHandler(http.server.SimpleHTTPRequestHandler):
        def log_message(self, format, *args) -> None:  # noqa: A002
            pass

    handler = functools.partial(_QuietHandler, directory=str(index_html_path.parent))
    httpd = _QuietHTTPServer(("127.0.0.1", 0), handler)
    port = httpd.server_address[1]
    srv_thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    srv_thread.start()

    try:
        with sync_playwright() as p:
            try:
                browser = p.chromium.launch(headless=True)
            except Exception as exc:  # noqa: BLE001
                msg = f"Playwright browser unavailable ({exc}); headless render check did not run."
                if effective_mandatory:
                    errors.append(f"Mandatory Playwright check failed: {msg}")
                    metrics["playwright_outcome"] = QAOutcome.FAILED.value
                else:
                    warnings.append(f"Playwright browser unavailable ({exc}); skipped headless render check.")
                    metrics["playwright_outcome"] = QAOutcome.SKIPPED.value
                return errors, warnings, metrics

            try:
                page = browser.new_page()
                if hasattr(page, "set_viewport_size"):
                    page.set_viewport_size({"width": 1280, "height": 800})
                page.on("pageerror", lambda err: page_errors.append(str(err)))
                page.on(
                    "console",
                    lambda msg: (
                        console_errors.append(msg.text)
                        if msg.type == "error"
                        else None
                    ),
                )
                page.on(
                    "requestfailed",
                    lambda req: (
                        failed_local_requests.append(req.url)
                        if req.url.startswith(("file://", f"http://127.0.0.1:{port}"))
                        else None
                    ),
                )

                page.goto(f"http://127.0.0.1:{port}/{index_html_path.name}", wait_until="load")
                body_text = page.evaluate(
                    "() => (document.body && document.body.innerText ? document.body.innerText.trim() : '')"
                )
                interactive_count = page.locator(
                    "button, input, select, textarea"
                ).count()
                metrics["playwright_checked"] = True
                metrics["rendered_text_chars"] = len(body_text)
                metrics["interactive_element_count"] = interactive_count

                if screenshot_dir is not None and hasattr(page, "screenshot"):
                    Path(screenshot_dir).mkdir(parents=True, exist_ok=True)
                    desktop_shot = Path(screenshot_dir) / "preview_desktop.png"
                    page.screenshot(path=str(desktop_shot), full_page=True)
                    metrics["screenshots"] = [str(desktop_shot)]

                # Interactive smoke exercise: fill inputs (checking focus retention), change selects, click buttons
                actions_run = 0
                inputs = page.locator("input:visible")
                for idx in range(min(2, inputs.count())):
                    try:
                        inp = inputs.nth(idx)
                        itype = (inp.get_attribute("type") or "text").lower()
                        if itype in ("text", "search", "email", "url", ""):
                            if idx == 0:
                                typed_in = inp.element_handle()  # `inp` would find a recreated field again
                                inp.focus()
                                inp.fill("test", timeout=1200)
                                connected = typed_in.evaluate("el => el.isConnected")
                                if not connected:
                                    metrics["focus_retained"] = False
                                    errors.append("Input element detached/recreated during typing (focus loss bug).")
                            else:
                                inp.fill("test", timeout=1200)
                            actions_run += 1
                        elif itype == "number":
                            inp.fill("42", timeout=1200)
                            actions_run += 1
                    except Exception:
                        pass

                selects = page.locator("select:visible")
                if selects.count() > 0:
                    try:
                        sel = selects.first
                        if sel.locator("option").count() > 1:
                            sel.select_option(index=1, timeout=1200)
                            actions_run += 1
                    except Exception:
                        pass

                buttons = page.locator("button:visible")
                for idx in range(min(3, buttons.count())):
                    try:
                        buttons.nth(idx).click(timeout=1200)
                        actions_run += 1
                    except Exception:
                        pass

                try:
                    page.wait_for_timeout(100)
                except Exception:
                    pass
                metrics["interaction_smoke_tested"] = True
                metrics["interaction_actions_run"] = actions_run

                for err in page_errors:
                    errors.append(f"Runtime pageerror: {err}")
                for err in console_errors:
                    errors.append(f"Console error: {err}")
                for url in failed_local_requests:
                    errors.append(f"Failed local request: {url}")
                if len(body_text) < 50:
                    errors.append(
                        f"Rendered body text too short ({len(body_text)} chars < 50)."
                    )
                if interactive_count < 1:
                    errors.append(
                        "Rendered page has no interactive elements (button, input, select, textarea)."
                    )
            finally:
                browser.close()
    except Exception as exc:  # noqa: BLE001
        msg = f"Playwright render check failed to run ({exc})."
        if effective_mandatory:
            errors.append(f"Mandatory Playwright check failed: {msg}")
            metrics["playwright_outcome"] = QAOutcome.FAILED.value
        else:
            warnings.append(f"Playwright render check failed to run ({exc}); skipped headless check.")
            metrics["playwright_outcome"] = QAOutcome.SKIPPED.value
        metrics["playwright_checked"] = False
    finally:
        httpd.shutdown()
        httpd.server_close()

    if metrics.get("playwright_checked"):
        metrics["playwright_outcome"] = QAOutcome.FAILED.value if errors else QAOutcome.PASSED.value
    return errors, warnings, metrics


# The checks below catch what QA kept rejecting by hand (13 of 25 playbook lessons, 2026-12-14): ESM in plain scripts,
# controls with no handler, read-only "saving", stub Python, index-generated datasets, promised files that are missing.
# shortcut: regex over source text, not a JS parser; they only flag patterns QA rejected. Use a real JS AST if
# they start rejecting working builds.
_ESM_RE = re.compile(r"(?m)^\s*(?:import\s+[\w{*'\"]|export\s+(?:default|const|let|var|function|class|async|\{))")
_ID_LOOKUP_RE = re.compile(r"""getElementById\(\s*['"]([\w-]+)['"]\s*\)|querySelector(?:All)?\(\s*['"]#([\w-]+)['"]""")
_INDEX_DATASET_RE = re.compile(r"Array\.from\(\s*\{\s*length\s*:\s*(\d+)")
_GUIDE_PATH_RE = re.compile(r"`([\w.-]+(?:/[\w.-]+)+\.(?:js|json|py|html|css|ts|yaml|yml|toml|md))`")
MIN_PY_MODULE_BYTES = 500


def _is_stub_python(code: str) -> bool:
    """No function or class, or every function body is only pass / ... / a docstring."""
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return False  # a syntax error is its own problem; the tests will show it
    funcs = [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
    classes = [n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)]
    empty = lambda f: all(isinstance(b, ast.Pass) or (isinstance(b, ast.Expr) and isinstance(b.value, ast.Constant))  # noqa: E731
                          for b in f.body)
    return (not funcs and not classes) or (bool(funcs) and all(map(empty, funcs)))


def check_build_gates(artifact_dir: Path, html_raw: str, parser: "_ArtifactHTMLParser",
                      js_sources: Dict[str, str]) -> List[str]:
    errors: List[str] = []
    all_js = "\n".join(js_sources.values())
    module_names = {Path(s).name for s in parser.module_srcs}
    inline_modules = {f"index.html:<script#{n}>" for n, (kind, _) in enumerate(parser.inline_scripts, 1) if kind == "module"}
    for name, code in js_sources.items():
        if Path(name).name in module_names or name in inline_modules:
            continue
        if not name.startswith("index.html:") and name not in {s.lstrip("./") for s in parser.script_srcs}:
            continue  # a .js file no page loads as a plain script
        if _ESM_RE.search(code):
            errors.append(f"{name} uses import/export but is loaded as a plain <script>: add type=\"module\" or "
                          "remove the ES module syntax.")
    # one listener on a parent (event delegation) can serve buttons the script never names
    delegated = bool(re.search(r"""(?:document|body|window)\.addEventListener\(\s*['"]click|closest\(|\.target\.(?:id|matches|dataset)""", all_js))
    for button in [] if delegated else parser.buttons:
        bid = button.get("id", "").strip()
        if bid and "onclick" not in button and not re.search(rf"""['"#]{re.escape(bid)}['"]""", all_js):
            errors.append(f"<button id=\"{bid}\"> has no handler: no onclick and no script refers to it.")
    for match in _ID_LOOKUP_RE.finditer(all_js):
        wanted = match.group(1) or match.group(2)
        if wanted not in parser.ids and not re.search(rf"""id\s*[=:]\s*\\?['"`]{re.escape(wanted)}""", all_js):
            errors.append(f"Script looks up #{wanted}, but no element has that id.")
    if "localStorage.getItem" in all_js and "localStorage.setItem" not in all_js:
        errors.append("Script reads localStorage but never writes it: saving does not work.")
    for name, code in js_sources.items():
        if Path(name).name.lower().startswith("data"):
            for match in _INDEX_DATASET_RE.finditer(code):
                if int(match.group(1)) >= 10:
                    errors.append(f"{name} generates its dataset with Array.from({{length: {match.group(1)}}}): "
                                  "write real, distinct entries.")
    for py in sorted(artifact_dir.rglob("*.py")):
        rel = py.relative_to(artifact_dir).as_posix()
        if rel.startswith(".avc_previews/"):
            continue
        code = py.read_text(encoding="utf-8", errors="ignore")
        if py.name.startswith("test_"):
            if "assert" not in code:
                errors.append(f"{rel} has no assert: it tests nothing.")
        elif py.name != "__init__.py" and (len(code.encode()) < MIN_PY_MODULE_BYTES or _is_stub_python(code)):
            errors.append(f"{rel} is a stub ({len(code.encode())} bytes, no real function bodies).")
    for doc in ("guide.md", "README.md"):
        if (artifact_dir / doc).is_file():
            for ref in dict.fromkeys(_GUIDE_PATH_RE.findall((artifact_dir / doc).read_text(encoding="utf-8", errors="ignore"))):
                if not (artifact_dir / ref).is_file():
                    errors.append(f"{doc} mentions {ref}, which is not in the build.")
    return errors


def _collect_web_assets(artifact_dir: Path) -> List[Path]:
    """Collect local web assets (index.html, *.css, *.js, *.json excluding metadata JSONs and previews)."""
    assets: List[Path] = []
    for path in sorted(artifact_dir.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(artifact_dir).as_posix()
        if rel.startswith(".avc_previews/"):
            continue
        name = path.name
        suffix = path.suffix.lower()
        if path == artifact_dir / "index.html":
            assets.append(path)
        elif suffix in {".css", ".js"}:
            assets.append(path)
        elif suffix == ".json" and name not in EXCLUDED_METADATA_JSONS:
            assets.append(path)
    return assets


def validate_artifact_dir(
    artifact_dir: Path,
    *,
    require_persistence: bool = True,
    require_export: bool = True,
    min_code_bytes: int = 1800,
    min_guide_chars: int = 300,
    require_docs: bool = True,
    enable_playwright: bool = True,
    require_playwright: Optional[bool] = None,
    sandbox: Optional[Any] = None,
) -> ValidationResult:
    """Validate an unzipped venture artifact directory for richness, syntax, and renderability."""
    artifact_dir = Path(artifact_dir)
    errors: List[str] = []
    warnings: List[str] = []
    checks: List[QACheckResult] = []
    metrics: Dict[str, Any] = {
        "total_code_bytes": 0,
        "file_count": 0,
        "guide_chars": 0,
        "has_local_storage": False,
        "has_export": False,
        "has_interactivity": False,
        "js_syntax_checked": False,
        "playwright_checked": False,
    }

    if not artifact_dir.exists() or not artifact_dir.is_dir():
        err = f"Artifact directory does not exist: {artifact_dir}"
        return ValidationResult(
            passed=False,
            outcome=QAOutcome.FAILED,
            mandatory_passed=False,
            errors=[err],
            metrics=metrics,
            checks=[QACheckResult(name="artifact_structure", outcome=QAOutcome.FAILED, mandatory=True, detail=err)],
        )

    index_path = artifact_dir / "index.html"
    if not index_path.exists():
        err = "Missing required file: index.html"
        return ValidationResult(
            passed=False,
            outcome=QAOutcome.FAILED,
            mandatory_passed=False,
            errors=[err],
            metrics=metrics,
            checks=[QACheckResult(name="artifact_structure", outcome=QAOutcome.FAILED, mandatory=True, detail=err)],
        )

    html_raw = index_path.read_text(encoding="utf-8", errors="ignore")
    html_lower = html_raw.lower()
    struct_errors: List[str] = []
    if "<html" not in html_lower and "<!doctype html" not in html_lower:
        struct_errors.append("index.html does not appear to be valid HTML (<html or <!doctype html missing).")

    parser = _ArtifactHTMLParser()
    parser.feed(html_raw)
    parser.close()

    if "<body" not in html_lower and not (parser.tags_seen & REAL_HTML_ELEMENT_TAGS):
        struct_errors.append("index.html is missing <body> or real HTML elements.")
    errors.extend(struct_errors)
    checks.append(
        QACheckResult(
            name="artifact_structure",
            outcome=QAOutcome.FAILED if struct_errors else QAOutcome.PASSED,
            mandatory=True,
            detail="; ".join(struct_errors),
        )
    )

    assets = _collect_web_assets(artifact_dir)
    metrics["file_count"] = len(assets)
    metrics["total_code_bytes"] = sum(
        len(p.read_bytes()) for p in assets if p.exists()
    )

    size_errors: List[str] = []
    if metrics["total_code_bytes"] < min_code_bytes:
        size_errors.append(
            f"Total web asset code size ({metrics['total_code_bytes']} bytes) is below minimum {min_code_bytes} bytes."
        )
    errors.extend(size_errors)
    checks.append(
        QACheckResult(
            name="code_size",
            outcome=QAOutcome.FAILED if size_errors else QAOutcome.PASSED,
            mandatory=True,
            detail="; ".join(size_errors),
        )
    )

    guide_path = artifact_dir / "guide.md"
    if guide_path.exists():
        guide_text = guide_path.read_text(encoding="utf-8", errors="ignore").strip()
        metrics["guide_chars"] = len(guide_text)
    else:
        guide_text = ""
        metrics["guide_chars"] = 0

    doc_errors: List[str] = []
    if require_docs:
        if not guide_path.exists():
            doc_errors.append("Missing required documentation file: guide.md")
        elif metrics["guide_chars"] < min_guide_chars:
            doc_errors.append(
                f"guide.md length ({metrics['guide_chars']} chars) is below minimum {min_guide_chars} chars."
            )
    errors.extend(doc_errors)
    checks.append(
        QACheckResult(
            name="documentation",
            outcome=(QAOutcome.FAILED if doc_errors else QAOutcome.PASSED) if require_docs else QAOutcome.SKIPPED,
            mandatory=require_docs,
            detail="; ".join(doc_errors),
        )
    )

    # Check unfinished markers in HTML visible text, comments, inline scripts/styles, and external JS/CSS
    marker_errors: List[str] = []
    marker_errors.extend(_find_unfinished_markers(parser.visible_text, "index.html visible text"))
    for idx, comment in enumerate(parser.comments, start=1):
        marker_errors.extend(_find_unfinished_markers(comment, f"index.html comment #{idx}"))
    for idx, (_, script_code) in enumerate(parser.inline_scripts, start=1):
        marker_errors.extend(_find_unfinished_markers(script_code, f"index.html inline <script> #{idx}"))
    for idx, style_code in enumerate(parser.inline_styles, start=1):
        marker_errors.extend(_find_unfinished_markers(style_code, f"index.html inline <style> #{idx}"))

    # Verify local <script src="..."> and <link rel="stylesheet" href="..."> resolve
    ref_errors: List[str] = []
    for src in parser.script_srcs:
        if not _is_external_ref(src):
            resolved = _resolve_local_ref(artifact_dir, src)
            if resolved is None or not resolved.is_file():
                ref_errors.append(f"Broken local script reference in index.html: {src}")

    for href in parser.stylesheet_hrefs:
        if not _is_external_ref(href):
            resolved = _resolve_local_ref(artifact_dir, href)
            if resolved is None or not resolved.is_file():
                ref_errors.append(f"Broken local stylesheet reference in index.html: {href}")

    # Collect JS sources (inline non-JSON scripts + external .js files)
    js_sources: Dict[str, str] = {}
    for idx, (script_type, script_code) in enumerate(parser.inline_scripts, start=1):
        if "json" in script_type:
            continue
        js_sources[f"index.html:<script#{idx}>"] = script_code

    for asset in assets:
        if asset == index_path:
            continue
        rel_name = asset.relative_to(artifact_dir).as_posix()
        content = asset.read_text(encoding="utf-8", errors="ignore")
        if asset.suffix.lower() == ".js":
            js_sources[rel_name] = content
            marker_errors.extend(_find_unfinished_markers(content, rel_name))
        elif asset.suffix.lower() == ".css":
            marker_errors.extend(_find_unfinished_markers(content, rel_name))

    errors.extend(marker_errors)
    checks.append(
        QACheckResult(
            name="unfinished_markers",
            outcome=QAOutcome.FAILED if marker_errors else QAOutcome.PASSED,
            mandatory=True,
            detail="; ".join(marker_errors),
        )
    )
    errors.extend(ref_errors)
    checks.append(
        QACheckResult(
            name="asset_references",
            outcome=QAOutcome.FAILED if ref_errors else QAOutcome.PASSED,
            mandatory=True,
            detail="; ".join(ref_errors),
        )
    )

    all_js_text = "\n".join(js_sources.values())
    combined_html_js = f"{html_raw}\n{all_js_text}"

    has_interactivity = bool(INTERACTIVE_JS_PATTERN.search(all_js_text)) or bool(
        re.search(r"\bonclick\s*=", html_raw, re.IGNORECASE)
    )
    has_local_storage = bool(LOCAL_STORAGE_PATTERN.search(all_js_text))
    has_export = bool(EXPORT_PATTERN.search(combined_html_js))

    metrics["has_interactivity"] = has_interactivity
    metrics["has_local_storage"] = has_local_storage
    metrics["has_export"] = has_export
    metrics["has_demo_mode_hook"] = "AVC_DEMO_MODE" in all_js_text

    if not has_interactivity:
        err = "No interactive JavaScript detected (expected addEventListener, onclick, function, or =>)."
        errors.append(err)
        checks.append(QACheckResult(name="interactivity", outcome=QAOutcome.FAILED, mandatory=True, detail=err))
    else:
        checks.append(QACheckResult(name="interactivity", outcome=QAOutcome.PASSED, mandatory=True))

    if require_persistence:
        if not has_local_storage:
            err = "No localStorage persistence detected."
            errors.append(err)
            checks.append(QACheckResult(name="persistence", outcome=QAOutcome.FAILED, mandatory=True, detail=err))
        else:
            checks.append(QACheckResult(name="persistence", outcome=QAOutcome.PASSED, mandatory=True))
    else:
        checks.append(QACheckResult(name="persistence", outcome=QAOutcome.SKIPPED, mandatory=False))

    if require_export:
        if not has_export:
            err = "No client-side export mechanism detected (Blob, download, createObjectURL, text/csv, or application/json)."
            errors.append(err)
            checks.append(QACheckResult(name="export", outcome=QAOutcome.FAILED, mandatory=True, detail=err))
        else:
            checks.append(QACheckResult(name="export", outcome=QAOutcome.PASSED, mandatory=True))
    else:
        checks.append(QACheckResult(name="export", outcome=QAOutcome.SKIPPED, mandatory=False))

    if js_sources:
        js_errors = check_js_syntax(js_sources)
        errors.extend(js_errors)
        metrics["js_syntax_checked"] = True
        checks.append(
            QACheckResult(
                name="js_syntax",
                outcome=QAOutcome.FAILED if js_errors else QAOutcome.PASSED,
                mandatory=True,
                detail="; ".join(js_errors),
            )
        )
    else:
        checks.append(QACheckResult(name="js_syntax", outcome=QAOutcome.SKIPPED, mandatory=False))

    gate_errors = check_build_gates(artifact_dir, html_raw, parser, js_sources)
    errors.extend(gate_errors)
    checks.append(
        QACheckResult(
            name="build_gates",
            outcome=QAOutcome.FAILED if gate_errors else QAOutcome.PASSED,
            mandatory=True,
            detail="; ".join(gate_errors),
        )
    )

    effective_pw_mandatory = (
        True if (require_playwright is True or (require_playwright is None and sandbox is not None)) else False
    )
    if enable_playwright:
        pw_errors, pw_warnings, pw_metrics = check_playwright_render(
            index_path,
            screenshot_dir=artifact_dir / ".avc_previews",
            sandbox=sandbox,
            require_playwright=require_playwright,
        )
        errors.extend(pw_errors)
        warnings.extend(pw_warnings)
        metrics.update(pw_metrics)
        pw_outcome_raw = str(pw_metrics.get("playwright_outcome") or "")
        try:
            pw_outcome = QAOutcome(pw_outcome_raw)
        except ValueError:
            pw_outcome = QAOutcome.FAILED if pw_errors else (QAOutcome.PASSED if pw_metrics.get("playwright_checked") else QAOutcome.SKIPPED)
        if effective_pw_mandatory and pw_outcome != QAOutcome.PASSED:
            pw_outcome = QAOutcome.FAILED
            if not pw_errors:
                err = "Mandatory Playwright render check did not pass."
                errors.append(err)
                pw_errors.append(err)
        checks.append(
            QACheckResult(
                name="playwright_render",
                outcome=pw_outcome,
                mandatory=effective_pw_mandatory,
                detail="; ".join(pw_errors or pw_warnings),
            )
        )
    else:
        if require_playwright is True:
            err = "Mandatory Playwright render check was disabled."
            errors.append(err)
            checks.append(
                QACheckResult(name="playwright_render", outcome=QAOutcome.FAILED, mandatory=True, detail=err)
            )
        else:
            checks.append(
                QACheckResult(
                    name="playwright_render",
                    outcome=QAOutcome.SKIPPED,
                    mandatory=False,
                    detail="Playwright check disabled.",
                )
            )

    mandatory_passed = all(c.outcome == QAOutcome.PASSED for c in checks if c.mandatory)
    passed = len(errors) == 0 and mandatory_passed
    return ValidationResult(
        passed=passed,
        outcome=QAOutcome.PASSED if passed else QAOutcome.FAILED,
        mandatory_passed=mandatory_passed,
        errors=errors,
        warnings=warnings,
        metrics=metrics,
        checks=checks,
    )


def validate_bundle_zip(
    bundle_path: Path,
    *,
    require_persistence: bool = True,
    require_export: bool = True,
    min_code_bytes: int = 1800,
    min_guide_chars: int = 300,
    enable_playwright: bool = True,
    require_playwright: Optional[bool] = None,
    sandbox: Optional[Any] = None,
) -> ValidationResult:
    """Validate a venture bundle.zip by verifying integrity, required files, and artifact dir."""
    bundle_path = Path(bundle_path)
    if not bundle_path.exists() or bundle_path.stat().st_size == 0:
        err = f"Bundle file missing or empty: {bundle_path}"
        return ValidationResult(
            passed=False,
            outcome=QAOutcome.FAILED,
            mandatory_passed=False,
            errors=[err],
            checks=[QACheckResult(name="bundle_zip", outcome=QAOutcome.FAILED, mandatory=True, detail=err)],
        )

    try:
        with zipfile.ZipFile(bundle_path, "r") as zf:
            bad_member = zf.testzip()
            if bad_member is not None:
                err = f"Corrupted member in bundle.zip: {bad_member}"
                return ValidationResult(
                    passed=False,
                    outcome=QAOutcome.FAILED,
                    mandatory_passed=False,
                    errors=[err],
                    checks=[QACheckResult(name="bundle_zip", outcome=QAOutcome.FAILED, mandatory=True, detail=err)],
                )
            names = set(zf.namelist())
            missing_errors: List[str] = []
            for required in ("index.html", "guide.md", "README.md"):
                if required not in names:
                    missing_errors.append(f"Bundle missing required file: {required}")

            with tempfile.TemporaryDirectory() as tmp_dir:
                zf.extractall(tmp_dir)
                result = validate_artifact_dir(
                    Path(tmp_dir),
                    require_persistence=require_persistence,
                    require_export=require_export,
                    min_code_bytes=min_code_bytes,
                    min_guide_chars=min_guide_chars,
                    require_docs=True,
                    enable_playwright=enable_playwright,
                    require_playwright=require_playwright,
                    sandbox=sandbox,
                )
    except zipfile.BadZipFile:
        err = "bundle.zip is corrupted."
        return ValidationResult(
            passed=False,
            outcome=QAOutcome.FAILED,
            mandatory_passed=False,
            errors=[err],
            checks=[QACheckResult(name="bundle_zip", outcome=QAOutcome.FAILED, mandatory=True, detail=err)],
        )

    combined_errors = missing_errors + [
        err for err in result.errors if err not in missing_errors
    ]
    bundle_check = QACheckResult(
        name="bundle_zip",
        outcome=QAOutcome.FAILED if missing_errors else QAOutcome.PASSED,
        mandatory=True,
        detail="; ".join(missing_errors),
    )
    checks = [bundle_check] + list(result.checks)
    mandatory_passed = all(c.outcome == QAOutcome.PASSED for c in checks if c.mandatory)
    passed = len(combined_errors) == 0 and mandatory_passed
    return ValidationResult(
        passed=passed,
        outcome=QAOutcome.PASSED if passed else QAOutcome.FAILED,
        mandatory_passed=mandatory_passed,
        errors=combined_errors,
        warnings=result.warnings,
        metrics=result.metrics,
        checks=checks,
    )
