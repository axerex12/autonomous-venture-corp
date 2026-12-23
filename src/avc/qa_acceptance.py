"""vNext Batch 4: execute ProductSpec capability acceptance tests against real outputs.

Deterministic execution, not LLM assertion. Each capability_acceptance_tests
entry is run in the product's real environment where one is available:

- web (digital/wildcard/micro-SaaS UI): Playwright journey when available,
  otherwise the product's own JS executed in Node against a DOM shim
  (fill known inputs, click, assert expected observable result, reload for
  persistence). Browser unavailability is recorded explicitly; when the
  owner requires Playwright (require_browser) it fails closed.
- chrome_extension: manifest/permissions + popup/background executed with a
  chrome.* stub (Playwright --load-extension when available).
- obsidian_plugin: main.js loaded in a temp vault with an obsidian API stub,
  registered commands executed, stored data checked.
- n8n_workflow: workflow graph validated and representative nodes executed
  (trigger/set/code/if/merge simulation), output asserted.
- mcp_server/cli_tool: entrypoint invoked as a subprocess (MCP JSON-RPC
  initialize/tools-list/tools-call; CLI with known input), output asserted.
- micro_saas: worker.js fetch handler invoked in Node, or app.py exercised
  via its ASGI/WSGI app in a subprocess; deployment state stays honest
  (local runtime only, never "deployed").
- short_video: media probed (ffprobe when present, else container parse),
  captions/script checked against expected result.

An entry that cannot be executed, or whose expected result is not observable
in the executed output, FAILS. Static presence (syntax/render/size/controls)
never counts as an acceptance pass.
"""

from __future__ import annotations

import ast
import json
import math
import operator
import os
import re
from datetime import datetime, timezone
from urllib.parse import quote, unquote, urlsplit
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from avc.qa_journey import find_button, normalise, walk

_STOP = {
    "the", "and", "for", "with", "that", "this", "then", "than", "into",
    "from", "when", "after", "before", "should", "will", "shows", "show",
    "display", "displays", "displayed", "result", "results", "output",
    "user", "users", "click", "clicks", "enter", "enters", "input",
    "value", "values", "page", "screen", "visible", "appears", "appear",
    "correct", "correctly", "successfully", "able", "using", "used",
}
_QUOTED = re.compile(r"['\"`]([^'\"`]{2,120})['\"`]")
_NUMBER = re.compile(r"-?\d+(?:\.\d+)?")
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").lower()).strip()


def _plain_numbers(text: str) -> str:
    """'$2,000.50' and '$2000.5' are the same amount: how a page writes a number is not a defect."""
    text = re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", _norm(text))
    return re.sub(r"(?<![\d.])(\d+)\.(\d*?)0+(?![\d.]*\d)", lambda m: m[1] + (f".{m[2]}" if m[2] else ""), text)


def _tokens(text: str) -> List[str]:
    return [t for t in re.findall(r"[a-z0-9]+", _norm(text)) if len(t) > 2 and t not in _STOP]


def extract_inputs(test_text: str) -> List[str]:
    """Known inputs named in the acceptance test: quoted strings, emails, numbers."""
    inputs: List[str] = []
    for m in _EMAIL.findall(test_text or ""):
        if m not in inputs:
            inputs.append(m)
    for m in _QUOTED.findall(test_text or ""):
        m = m.strip()
        if m and m not in inputs and len(m) <= 80:
            inputs.append(m)
    if not inputs:
        for m in _NUMBER.findall(test_text or ""):
            if m not in inputs:
                inputs.append(m)
    return inputs[:4]


_THEN = re.compile(r"\b(?:then|after|afterwards|next(?! to)|finally|later|followed by)\b|->|\u2192", re.I)


def expected_observable(expected: str) -> Dict[str, Any]:
    # "shows '42', not 'NaN'": the text after "not" is no result to wait for
    text = re.sub(r"\b(?:not|never|instead of|no longer)\s+['\"`][^'\"`]*['\"`]", " ", expected or "")
    quoted = [q.strip() for q in _QUOTED.findall(text) if q.strip()]
    numbers = _NUMBER.findall(_plain_numbers(text))
    # "'Playing' then 'Paused'": an order word between two texts means the second may replace the first
    groups: List[List[str]] = [[]]
    end = 0
    for m in _QUOTED.finditer(text):
        if groups[-1] and _THEN.search(text[end:m.start()]):
            groups.append([])
        groups[-1] += [m.group(1).strip()] if m.group(1).strip() else []
        end = m.end()
    return {"quoted": quoted, "groups": groups, "numbers": numbers, "tokens": _tokens(text)}


_PLACEHOLDER = re.compile(r"[\[{<][A-Za-z][A-Za-z _#-]+[\]}>]|:\s*(?:\.\.\.|\u2026)|(?:[$#:]\s?|\b(?i:floor|level|score|round|day|step|"
                          r"wave|stage|room|turn|total|count|points?|streak)\s+)[XYN]\b")


def can_be_observed(expected: str) -> bool:
    """False when no product can pass this: a placeholder in the quoted text ('Floor X'), or nothing quoted or counted."""
    obs = expected_observable(expected)
    return bool(obs["quoted"] or obs["numbers"]) and not any(_PLACEHOLDER.search(q) for q in obs["quoted"])


_ARITHMETIC = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
               ast.FloorDiv: operator.floordiv, ast.Mod: operator.mod, ast.Pow: operator.pow}


def work_out(calculation: str) -> Optional[float]:
    """The value of plain arithmetic a model wrote, or None for anything else. Nothing in it is ever run as code."""
    def value(node: ast.AST) -> Any:
        if isinstance(node, ast.Constant) and type(node.value) in (int, float):
            return node.value
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
            return -value(node.operand)
        if isinstance(node, ast.BinOp) and type(node.op) in _ARITHMETIC:
            left, right = value(node.left), value(node.right)
            if isinstance(node.op, ast.Pow) and (abs(left) > 1e6 or abs(right) > 1000):
                raise ValueError("too large")
            return _ARITHMETIC[type(node.op)](left, right)
        raise ValueError("not plain arithmetic")

    if len(calculation) > 200:
        return None
    try:
        result = float(value(ast.parse(calculation.strip(), mode="eval").body))
    except (SyntaxError, ValueError, TypeError, ArithmeticError, RecursionError):
        return None
    return result if math.isfinite(result) else None


def corrected_expectation(expected: str, calculation: str) -> str:
    """The expected result with its one number replaced when the test's own calculation gives another one: a model's
    arithmetic slip would reject every correct product. Left alone when it is not clear which number is meant."""
    value = work_out(calculation)
    text = normalise(expected)  # same length: the apostrophe in "Bob's" is no quote
    number = re.compile(r"(?<![\w.\-\u2212])\d+(?:,\d{3})*(?:\.\d+)?(?!\.?\w)")  # neither -50 nor the 1.5 of "1.5M"
    if not value or value < 0:  # a loss can be written as -50, 50 below or (50)
        return expected

    def right(written: str) -> bool:
        """The same amount, also when rounded to any side or written as a percentage."""
        step = 10.0 ** -len(written.partition(".")[2])
        return any(abs(float(written.replace(",", "")) - v) < step for v in (value, value * 100))

    spans = [(m.start(1) + n.start(), n.group()) for m in list(_QUOTED.finditer(text)) or [re.match(r"(?s)(.*)", text)]
             for n in number.finditer(m.group(1))]
    if len(spans) != 1 or any(right(n.group()) for n in number.finditer(text)):
        return expected
    start, written = spans[0]
    if not value / 2 <= float(written.replace(",", "")) <= value * 2:  # no slip but another number, as in "Top 5 clients"
        return expected
    digits = max(len(written.partition(".")[2]), 0 if value == int(value) else 2)
    return expected[:start] + f"{value:{',' if ',' in written else ''}.{digits}f}" + expected[start + len(written):]


def assertion_met(expected: str, before: str, after: str, looks: Sequence[str] = ()) -> Tuple[bool, str]:
    """Every expected text or value must be observable in executed output, and
    at least one must be new: static text already present before the workflow
    ran proves nothing.
    `looks`: the output after each earlier step. "'Playing' then 'Paused'" is one status line that changes: a text
    with "then" behind it may come from an earlier look, in that order. Texts without an order word must be there
    together, the last ones at the end."""
    obs = expected_observable(expected)
    after_n, before_n = _plain_numbers(after), _plain_numbers(before)
    if obs["quoted"]:
        def _phrase(text: str, q: str) -> bool:
            return re.search(r"(?<![a-z0-9])" + re.escape(_plain_numbers(q)) + r"(?![a-z0-9]|\.\d)", text) is not None
        seen, at, missing = [*map(_plain_numbers, looks), after_n], 0, []
        for n, group in enumerate(obs["groups"], 1):
            start = len(seen) - 1 if n == len(obs["groups"]) else at
            found = next((i for i in range(start, len(seen)) if all(_phrase(seen[i], q) for q in group)), None)
            if found is None:
                missing += [q for q in group if not _phrase(after_n, q)]
            else:
                at = found
        if missing:
            return False, f"expected text not observed in output: {missing}"
        new = [q for q in obs["quoted"] if not _phrase(before_n, q)]
        if new:
            return True, f"expected text observed after workflow: {new[0]!r}"
        return False, "expected text was already present before the workflow ran (static text, not a result)"
    if obs["numbers"]:
        def _has(text: str, n: str) -> bool:
            return re.search(r"(?<![\d.])" + re.escape(n) + r"(?!\d|\.\d)", text) is not None
        missing = [n for n in obs["numbers"] if not _has(after_n, n)]
        new = [n for n in obs["numbers"] if _has(after_n, n) and not _has(before_n, n)]
        if not missing and new:
            return True, f"expected value(s) observed after workflow: {obs['numbers']}"
        if missing:
            return False, f"expected value(s) not observed in output: {missing}"
        return False, "expected value was already present before the workflow ran (static text, not a result)"
    toks = obs["tokens"]
    if not toks:
        return False, "expected_result names no observable text/value to assert"
    def _word(text: str, t: str) -> bool:
        return re.search(r"\b" + re.escape(t) + r"\b", text) is not None
    present = [t for t in toks if _word(after_n, t)]
    fresh = [t for t in present if not _word(before_n, t)]
    if len(present) >= max(1, int(len(toks) * 0.6)) and fresh:
        return True, f"expected outcome tokens observed after workflow: {fresh[:6]}"
    return False, f"expected outcome not observed (matched {present} of {toks})"


def _entry(capability: str, status: str, engine: str, detail: str, evidence: str = "") -> Dict[str, Any]:
    return {
        "capability": capability, "status": status, "engine": engine,
        "detail": detail, "evidence": evidence[:600],
    }


# ------------------------------------------------- Batch 5: ecosystem packs
# Every ecosystem AVC can build (agents.EcosystemPackBlueprint Literal) and
# the target environment its acceptance tests actually execute in. The
# advertised deliverable and the tested environment are recorded together
# so a pack can never be promoted/advertised as something other than what
# was verified. Anything outside this registry is explicitly
# unsupported-blocked, never structural-passed.
SUPPORTED_ECOSYSTEMS: Tuple[str, ...] = (
    "chrome_extension", "obsidian_plugin", "n8n_workflow", "mcp_server", "cli_tool",
)

ECOSYSTEM_ENVIRONMENTS: Dict[str, Dict[str, str]] = {
    "chrome_extension": {
        "advertised_deliverable": "Chrome MV3 extension (manifest.json + popup/service worker in bundle.zip)",
        "tested_environment": (
            "popup/service worker executed against a persistent chrome.* stub "
            "(Node DOM journey, or Playwright page journey when a browser is "
            "available); not loaded into a real Chrome profile"),
    },
    "obsidian_plugin": {
        "advertised_deliverable": "Obsidian plugin (manifest.json + main.js for a vault's .obsidian/plugins)",
        "tested_environment": (
            "main.js loaded in a temporary test vault against an obsidian API "
            "stub; registered commands executed and saved data checked"),
    },
    "n8n_workflow": {
        "advertised_deliverable": "n8n workflow JSON (nodes + connections, importable into n8n)",
        "tested_environment": (
            "workflow graph validated and representative trigger/set/code/if/"
            "merge nodes executed in a local simulation; nodes outside that "
            "set fail closed as unexecutable"),
    },
    "mcp_server": {
        "advertised_deliverable": "MCP server (stdio JSON-RPC entrypoint in bundle.zip)",
        "tested_environment": (
            "entrypoint invoked as a subprocess; MCP initialize/tools-list/"
            "tools-call exercised over stdio and the call result asserted"),
    },
    "cli_tool": {
        "advertised_deliverable": "CLI tool (executable Python/JS entrypoint in bundle.zip)",
        "tested_environment": (
            "entrypoint invoked as a subprocess with the acceptance test's "
            "known input and its output asserted"),
    },
}


def normalize_ecosystem(target_ecosystem: Any) -> str:
    return str(target_ecosystem or "").strip().lower()


def ecosystem_environment_record(
    target_ecosystem: Any,
    *,
    status: str,
    reason: str = "",
    engines: Optional[Sequence[str]] = None,
    browser_unavailable: bool = False,
    owner_policy: bool = False,
) -> Dict[str, Any]:
    """The recorded verdict binding advertised deliverable to tested env.

    status: verified | failed | unavailable | unsupported |
    structural_only_unverified | waived_owner_policy. Only ``verified``
    (or an explicit documented owner-policy waiver) is promotable."""
    eco = normalize_ecosystem(target_ecosystem)
    env = ECOSYSTEM_ENVIRONMENTS.get(eco, {})
    return {
        "target_ecosystem": eco,
        "supported": eco in SUPPORTED_ECOSYSTEMS,
        "status": status,
        "blocked": status not in ("verified", "waived_owner_policy"),
        "reason": reason,
        "advertised_deliverable": env.get(
            "advertised_deliverable",
            f"unsupported ecosystem {eco!r} (no deliverable may be advertised)"),
        "tested_environment": env.get(
            "tested_environment",
            "none: no target-environment runner exists for this ecosystem"),
        "engines": sorted({str(e) for e in (engines or []) if e}),
        "browser_unavailable": bool(browser_unavailable),
        "owner_policy": bool(owner_policy),
        "recorded_at": datetime.now(timezone.utc).isoformat(),
    }


def ecosystem_promotion_gap(
    metadata: Optional[Dict[str, Any]],
    target_ecosystem: Any = None,
    *,
    acceptance_required: bool = True,
) -> str:
    """Why an ecosystem pack may not be promoted/published ('' = may).

    Structural checks alone never promote: promotion needs a recorded
    target-environment verification for the exact advertised ecosystem
    (with passing acceptance), or an explicit documented owner-policy
    waiver carrying its reason. A generic acceptance-disabled setting
    without that recorded waiver is not enough."""
    meta = metadata or {}
    eco = normalize_ecosystem(
        target_ecosystem if target_ecosystem is not None
        else meta.get("target_ecosystem"))
    if eco not in SUPPORTED_ECOSYSTEMS:
        return (f"unsupported target ecosystem {eco!r}: explicitly "
                f"unsupported-blocked (supported: {', '.join(SUPPORTED_ECOSYSTEMS)})")
    record = meta.get("ecosystem_verification")
    if not isinstance(record, dict):
        acc = meta.get("acceptance_qa")
        record = acc.get("target_environment") if isinstance(acc, dict) else None
    if not isinstance(record, dict) or not record:
        return (f"no target-environment verification recorded for {eco}; "
                "structural checks alone do not promote an ecosystem pack")
    if normalize_ecosystem(record.get("target_ecosystem")) != eco:
        return (f"advertised ecosystem {eco!r} does not match the tested "
                f"environment {record.get('target_ecosystem')!r}")
    status = str(record.get("status") or "")
    if status == "waived_owner_policy":
        if acceptance_required:
            # A waiver recorded while acceptance was disabled must not
            # satisfy a later mandatory-acceptance policy.
            return ("target-environment verification waived by owner policy, but "
                    "acceptance is mandatory (acceptance_required=True): waiver "
                    "does not satisfy mandatory acceptance; re-verify in the "
                    "target environment or explicitly disable mandatory acceptance")
        if record.get("owner_policy") is True and str(record.get("reason") or "").strip():
            return ""
        return "owner-policy waiver lacks its documented policy flag/reason"
    if status != "verified":
        reason = str(record.get("reason") or "target-environment verification did not pass")
        return f"target-environment verification for {eco} is {status or 'missing'}: {reason}"
    if acceptance_required:
        acc = meta.get("acceptance_qa")
        if isinstance(acc, dict) and acc.get("passed") is not True:
            return "target-environment record is verified but acceptance_qa did not pass"
        if not isinstance(acc, dict) and record.get("acceptance_passed") is not True:
            return "verified record carries no passing acceptance evidence"
    return ""


_ENV_ALLOWLIST = ("PATH", "LANG", "LC_ALL", "SYSTEMROOT", "WINDIR", "PATHEXT")


def _run(cmd: List[str], *, cwd: Path, timeout: int, stdin: str = "") -> Tuple[int, str, str]:
    # SECURITY: generated code is untrusted. Never pass the parent environment
    # (live payment/LLM/Telegram tokens in Actions) to acceptance subprocesses;
    # strict allowlist + temp HOME/TMPDIR only.
    env = {k: os.environ[k] for k in _ENV_ALLOWLIST if k in os.environ}
    # TemporaryDirectory: the temp HOME is removed on every exit path
    # (mkdtemp leaked an avc-qa-home-* dir per acceptance subprocess).
    with tempfile.TemporaryDirectory(prefix="avc-qa-home-") as tmp_home:
        env.update({"HOME": tmp_home, "TMPDIR": tmp_home, "TEMP": tmp_home, "TMP": tmp_home,
                    "NO_COLOR": "1", "CI": "1", "AVC_ACCEPTANCE_QA": "1",
                    "PYTHONNOUSERSITE": "1", "PYTHONDONTWRITEBYTECODE": "1"})
        try:
            proc = subprocess.run(cmd, cwd=str(cwd), timeout=timeout, input=stdin,
                                  capture_output=True, text=True, env=env)
            return proc.returncode, proc.stdout or "", proc.stderr or ""
        except subprocess.TimeoutExpired as exc:
            return 124, (exc.stdout or b"").decode() if isinstance(exc.stdout, bytes) else (exc.stdout or ""), "timeout"
        except OSError as exc:
            return 127, "", str(exc)


# ---------------------------------------------------------------- web journey

_NODE_WEB_HARNESS = r"""
const fs=require('fs'),path=require('path'),vm=require('vm');
const root=process.argv[2], steps=JSON.parse(process.argv[3]||'[]'),
      boundary=path.resolve(process.argv[4]||root);
const html=fs.readFileSync(path.join(root,'index.html'),'utf8');
// Element/label parsing must never see script/style source: a literal
// innerHTML='<span>..</span>' inside a script is not a DOM element and
// must not pollute the before snapshot. Raw html is used ONLY to extract
// script tags (document order) below.
const cleanedHtml=html.replace(/<script[\s\S]*?<\/script>/gi,' ')
 .replace(/<style[\s\S]*?<\/style>/gi,' ');
function makeEl(tag,attrs,text){const el={tagName:tag.toUpperCase(),id:attrs.id||'',className:attrs.class||'',
 type:attrs.type||'',name:attrs.name||'',value:attrs.value||'',checked:false,disabled:false,
 _text:text||'',_html:'',children:[],style:{},dataset:{},_listeners:{},_attrs:attrs,
 get textContent(){return this._text+(this.children||[]).map(c=>c.textContent||'').join(' ')},
 set textContent(v){this._text=String(v);this._html=''},
 get innerHTML(){return this._html||this._text}, set innerHTML(v){this._html=String(v);
   this._text=String(v).replace(/<[^>]*>/g,' ')},
 get innerText(){return this.textContent}, set innerText(v){this.textContent=v},
 addEventListener(t,f){(this._listeners[t]=this._listeners[t]||[]).push(f)},
 removeEventListener(){}, setAttribute(k,v){this._attrs[k]=v;if(k==='id')this.id=v},
 getAttribute(k){return this._attrs[k]??null}, appendChild(c){this.children.push(c);return c},
 removeChild(c){this.children=this.children.filter(x=>x!==c)}, remove(){},
 querySelector(s){return queryAll(s,this)[0]||null}, querySelectorAll(s){return queryAll(s,this)},
 closest(){return null}, focus(){}, blur(){}, click(){fire(this,'click')},
 classList:{add(){},remove(){},toggle(){},contains(){return false}},
 dispatchEvent(e){fire(this,e.type||'click');return true}};
 return el}
let elements=[];
function parseHtml(){elements=[];const re=/<([a-zA-Z][\w-]*)\b([^>]*)>([^<]*)/g;let m;
 while((m=re.exec(cleanedHtml))){const attrs={};const are=/([\w-]+)(?:\s*=\s*"([^"]*)"|\s*=\s*'([^']*)'|\s*=\s*([^\s>]+))?/g;let a;
  while((a=are.exec(m[2]))){attrs[a[1].toLowerCase()]=a[2]??a[3]??a[4]??''}
  const el=makeEl(m[1],attrs,(m[3]||'').trim());elements.push(el);
  el._inline={};for(const k in attrs){if(/^on[a-z]+$/.test(k))el._inline[k.slice(2)]=attrs[k]}
  if(attrs.onclick) el._onclick=attrs.onclick;}}
function matches(el,s){s=s.trim();if(s.startsWith('#'))return el.id===s.slice(1);
 if(s.startsWith('.'))return (el.className||'').split(/\s+/).includes(s.slice(1));
 const mm=s.match(/^([a-zA-Z][\w-]*)?(?:#([\w-]+))?(?:\.([\w-]+))?$/);if(!mm)return false;
 if(mm[1]&&el.tagName!==mm[1].toUpperCase())return false;
 if(mm[2]&&el.id!==mm[2])return false;
 if(mm[3]&&!(el.className||'').split(/\s+/).includes(mm[3]))return false;return true}
function queryAll(s,scope){const parts=s.split(',').map(x=>x.trim());
 return elements.filter(el=>parts.some(p=>matches(el,p.split(/\s+/).pop())))}
function fire(el,type){const ev={type,target:el,currentTarget:el,preventDefault(){},stopPropagation(){}};
 for(const f of (el._listeners[type]||[])){try{f.call(el,ev)}catch(e){errors.push(String(e&&e.message||e))}}
 if(type==='click'&&el._attrs&&el._attrs.onclick){/* already listener */}}
let errors=[],alerts=[],downloads=[];
const storageData={};
// chrome.storage backing lives OUTSIDE loadScripts (like localStorage
// above) so a popup reload re-runs the stub against the same store:
// set() in one journey phase must be visible to get() after reload.
const chromeStorageData={local:{},sync:{},session:{}};
const localStorage={getItem:k=>k in storageData?storageData[k]:null,
 setItem:(k,v)=>{storageData[k]=String(v)},removeItem:k=>{delete storageData[k]},
 clear:()=>{for(const k in storageData)delete storageData[k]}};
function snapshot(){const visibleStorage={};
 for(const k in storageData){if(!k.startsWith('__qa_'))visibleStorage[k]=storageData[k]}
 return elements.filter(e=>!['SCRIPT','STYLE'].includes(e.tagName))
 .map(e=>[e.textContent,e.value].join(' ')).join('\n')
 +'\nSTORAGE:'+JSON.stringify(visibleStorage)+'\nALERTS:'+alerts.join(' ')
 +'\nDOWNLOADS:'+downloads.join(' ')}
function loadScripts(){parseHtml();
 const document={getElementById:id=>elements.find(e=>e.id===id)||null,
  querySelector:s=>queryAll(s)[0]||null,querySelectorAll:s=>queryAll(s),
  createElement:t=>{const e=makeEl(t,{},'');elements.push(e);return e},
  body:makeEl('body',{},cleanedHtml.replace(/<[^>]*>/g,' ')),head:makeEl('head',{},''),
  documentElement:makeEl('html',{},''),addEventListener(t,f){(docListeners[t]=docListeners[t]||[]).push(f)},
  forms:[],title:''};
 elements.push(document.body);
 const docListeners={};
 const window={document,localStorage,sessionStorage:localStorage,console,
  location:{href:'http://127.0.0.1/index.html',reload(){}},navigator:{userAgent:'avc-qa'},
  alert:m=>alerts.push(String(m)),confirm:()=>true,prompt:()=>'',
  setTimeout:(f)=>{try{f()}catch(e){errors.push(String(e&&e.message||e))}return 0},
  setInterval:()=>0,clearTimeout(){},clearInterval(){},
  Blob:class{constructor(parts){this.parts=parts;downloads.push((parts||[]).join(' '))}},
  URL:{createObjectURL:()=>'blob:qa',revokeObjectURL(){}},
  fetch:()=>Promise.reject(new Error('network disabled in acceptance QA')),
  addEventListener(t,f){(docListeners[t]=docListeners[t]||[]).push(f)},
  Event:class{constructor(t){this.type=t}},CustomEvent:class{constructor(t,o){this.type=t;this.detail=o&&o.detail}},
  HTMLElement:class{},requestAnimationFrame:f=>f()};
 window.window=window;window.self=window;window.globalThis=window;
 window.__qaChromeStorageData=chromeStorageData;
 const ctx=vm.createContext(Object.assign(window,{document,localStorage,console,
   __qaChromeStorageData:chromeStorageData,
   setTimeout:window.setTimeout,setInterval:window.setInterval,Blob:window.Blob,URL:window.URL,
   fetch:window.fetch,alert:window.alert,Event:window.Event,CustomEvent:window.CustomEvent,
   navigator:window.navigator,location:window.location}));
 // Execute script tags in DOCUMENT ORDER (single matchAll): an inline
 // chrome.* stub in <head> must run before an external popup.js, exactly
 // as in a browser. External-first ordering crashed MV3 popups whose
 // top-level code touches chrome.storage. Relative srcs resolve against
 // root (the popup's own directory for chrome checks).
 for(const m of html.matchAll(/<script\b([^>]*)>([\s\S]*?)<\/script>/gi)){
  const srcM=m[1].match(/\bsrc\s*=\s*["']([^"']+)["']/i);
  if(srcM){const src=srcM[1];if(/^(https?:)?\/\//.test(src)||/^data:/.test(src))continue;
   // Relative srcs resolve against the entry dir (../shared.js reaches
   // the artifact root) but never outside the artifact boundary.
   const p=src.startsWith('/')?path.resolve(boundary,src.replace(/^\//,''))
     :path.resolve(root,src);
   if(p!==boundary&&!p.startsWith(boundary+path.sep))
    errors.push(src+': script escapes artifact boundary');
   else if(fs.existsSync(p)){try{vm.runInContext(fs.readFileSync(p,'utf8'),ctx,{filename:src})}
    catch(e){errors.push(src+': '+(e&&e.message||e))}}
   else errors.push(src+': script file not found')}
  else if(m[2].trim()){try{vm.runInContext(m[2],ctx)}catch(e){errors.push(String(e&&e.message||e))}}}
 // Inline handlers APPEND to addEventListener handlers (never clobber)
 // and run with `this`=element and the real event object bound.
 for(const el of elements){for(const type in (el._inline||{})){
   const code=el._inline[type];
   (el._listeners[type]=el._listeners[type]||[]).push(function(event){
     ctx.__qaThis=this;ctx.__qaEvent=event;
     return vm.runInContext('(function(event){'+code+'\n}).call(__qaThis,__qaEvent)',ctx)})}}
 for(const t of ['DOMContentLoaded','load']){for(const f of (docListeners[t]||[])){
  try{f({type:t,target:document})}catch(e){errors.push(String(e&&e.message||e))}}}
 return document}
// Async flush: MV3 promise-style chrome.* (and any top-level .then)
// resolves before a real user could click; the harness must yield to
// the microtask/macrotask queue after load and after interactions.
const CLICKS=['click','mousedown','pointerdown'];
const flush=async()=>{for(let i=0;i<5;i++)await new Promise(r=>setImmediate(r))};
(async()=>{
loadScripts();await flush();
const before=snapshot();
const labels={};for(const m of cleanedHtml.matchAll(/<label[^>]*for=["']([^"']+)["'][^>]*>([^<]*)<\/label>/g))labels[m[1]]=m[2];
for(const m of cleanedHtml.matchAll(/<label[^>]*>([^<]*)<(?:input|select|textarea)[^>]*\bid=["']([^"']+)["']/g))labels[m[2]]=m[1];
for(const m of cleanedHtml.matchAll(/<label[^>]*>([^<]*)<(?:input|select|textarea)[^>]*\bname=["']([^"']+)["']/g))labels[m[2]]=m[1];
const kindOf=e=>(e.type||'').toLowerCase();
const fields=()=>elements.filter(e=>['INPUT','TEXTAREA','SELECT'].includes(e.tagName)
 &&!['button','submit','hidden','checkbox','radio','file','image','reset'].includes(kindOf(e)));
const buttons=()=>elements.filter(e=>['BUTTON','A'].includes(e.tagName)
 ||(e.tagName==='INPUT'&&['submit','button','checkbox','radio'].includes(kindOf(e))));
// shortcut: every option on the page is offered to every select; the shim has no tree to tell them apart
const options=()=>elements.filter(e=>e.tagName==='OPTION').map(e=>[e.value||e.textContent.trim(),e.textContent.trim()]);
const nameOf=e=>labels[e.id]||labels[e.name]||'';
// what a user can click that is no button: a timeline, a board, a canvas
const areas=()=>elements.filter(e=>CLICKS.some(t=>(e._listeners[t]||[]).length)
 &&!['BUTTON','A','INPUT','SELECT','TEXTAREA','FORM','BODY','HTML'].includes(e.tagName));
const describe=()=>({fields:fields().map(f=>({names:[nameOf(f),f._attrs['aria-label']||'',f._attrs.placeholder||'',
  f.id+' '+f.name],kind:f.tagName==='SELECT'?'select':kindOf(f)==='number'?'number':'text',
  options:f.tagName==='SELECT'?options():[]})),
 buttons:buttons().map(b=>({name:b.textContent.trim()||(kindOf(b)==='checkbox'||kindOf(b)==='radio'?nameOf(b):b.value)
  ||b._attrs['aria-label']||b.id,
  kind:b.tagName==='A'?'link':['checkbox','radio'].includes(kindOf(b))?'toggle':'button'}))
  .concat(areas().map(e=>({name:[e._attrs['aria-label']||'',e.id,e.tagName==='CANVAS'?'canvas':'',
   e.textContent.trim().slice(0,60)].join(' '),kind:'area'})))});
const looks=[];
for(const step of steps){
 for(const [i,v] of step.fill||[]){const f=fields()[i];if(f){f.value=v;fire(f,'input');fire(f,'change')}}
 const targets=buttons().concat(areas());
 for(const i of step.click||[]){const b=targets[i];if(!b)continue;
  if(['checkbox','radio'].includes(kindOf(b))){b.checked=!b.checked;fire(b,'click');fire(b,'change')}else fire(b,'click')}
 if(step.click||step.key)for(const f of elements.filter(e=>e.tagName==='FORM'))fire(f,'submit');
 await flush();looks.push(snapshot())}
await flush();
const after=snapshot(), page=describe();
// reload: scripts re-run, localStorage persists
loadScripts();await flush();
const afterReload=snapshot();
const again=process.argv[5]&&buttons().find(b=>(b.textContent.trim()||b.value).toLowerCase()===process.argv[5].toLowerCase());
if(again){fire(again,'click');await flush()}
console.log(JSON.stringify({before,after,afterReload,afterLoad:again?snapshot():null,looks,errors,storage:storageData,page}));
})().catch(e=>{console.log(JSON.stringify({before:'',after:'',afterReload:'',
 errors:[String(e&&e.message||e)],storage:storageData,page:{fields:[],buttons:[]}}))});
"""


def _web_journey_node(root: Path, test_text: str, blank_all: bool, timeout: int,
                      *, script_boundary: Optional[Path] = None, load_button: str = "") -> Optional[Dict[str, Any]]:
    node = shutil.which("node")
    if not node or not (root / "index.html").is_file():
        return None
    steps: List[Dict[str, Any]] = []
    with tempfile.TemporaryDirectory() as tmp:
        harness = Path(tmp) / "harness.js"
        harness.write_text(_NODE_WEB_HARNESS, encoding="utf-8")

        def replay() -> Dict[str, Any]:
            """The shim page does not outlive its process, so each look at it repeats the steps so far."""
            rc, out, err = _run([node, str(harness), str(root), json.dumps(steps), str(script_boundary or root),
                                 load_button],
                                cwd=root, timeout=timeout)
            if rc != 0:
                raise RuntimeError(f"node journey failed rc={rc}: {(err or out)[:300]}")
            try:
                return json.loads(out.strip().splitlines()[-1])
            except (ValueError, IndexError):
                raise RuntimeError(f"node journey produced no result: {out[:300]}") from None

        try:
            notes = walk(test_text, lambda: replay()["page"], steps.append, blank_all=blank_all)
            return {**replay(), "notes": notes}
        except RuntimeError as exc:
            return {"error": str(exc)}


def _resolve_served_path(serve_root: Path, url_path: str) -> Optional[Path]:
    """Map a request URL to a file under serve_root, or None on traversal.

    Percent-encoding, backslashes, NULs, absolute paths and ``..`` segments
    that would escape the artifact root are all rejected; a ``..`` that
    stays inside (popup/../shared.js) resolves normally."""
    raw = unquote(urlsplit(url_path or "/").path or "/")
    if "\x00" in raw or "\\" in raw:
        return None
    root = Path(serve_root).resolve()
    candidate = (root / raw.lstrip("/")).resolve()
    if candidate != root and root not in candidate.parents:
        return None
    return candidate


def _playwright_serve_plan(entry_dir: Path, serve_root: Optional[Path] = None,
                           entry_name: str = "index.html") -> Tuple[Path, str]:
    """(directory to serve, URL path of the entry page).

    The artifact root is served — not the entry's own directory — so a
    popup at ui/popup.html referencing ../shared.js resolves exactly as
    it would inside the installed extension. Serving only the entry dir
    (the old behaviour) 404'd every parent-relative asset."""
    entry = Path(entry_dir).resolve()
    root = Path(serve_root).resolve() if serve_root else entry
    if entry != root and root not in entry.parents:
        raise ValueError(f"entry dir {entry} is outside serve root {root}")
    rel = (entry / entry_name).relative_to(root).as_posix()
    return root, "/" + quote(rel)


def _serve_directory(serve_root: Path):  # noqa: ANN202 - context manager
    """HTTP server rooted at serve_root with traversal-proof resolution."""
    import contextlib
    import functools
    import http.server
    import socketserver
    import threading

    root = Path(serve_root).resolve()

    class _Quiet(socketserver.ThreadingMixIn, http.server.HTTPServer):
        daemon_threads = True

    class _Handler(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *args):  # noqa: ANN002
            pass

        def translate_path(self, path: str) -> str:  # noqa: D102
            resolved = _resolve_served_path(root, path)
            if resolved is None:
                return str(root / "__qa_forbidden__")  # never exists -> 404
            return str(resolved)

    @contextlib.contextmanager
    def _ctx():
        httpd = _Quiet(("127.0.0.1", 0),
                       functools.partial(_Handler, directory=str(root)))
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            yield httpd.server_address[1]
        finally:
            httpd.shutdown()
            httpd.server_close()

    return _ctx()


# Marks every visible field and button, and reports them the way qa_journey.py reads a page.
_DESCRIBE_JS = r"""() => {
 const visible=e=>e.getClientRects().length>0&&getComputedStyle(e).visibility!=='hidden';
 const own=l=>{const c=l.cloneNode(true);c.querySelectorAll('input,select,textarea,button').forEach(x=>x.remove());
  return c.textContent.trim()};
 const label=e=>[...(e.labels||[])].map(own).join(' ');
 const all=s=>[...document.querySelectorAll(s)].filter(visible);
 document.querySelectorAll('[data-avc-qa]').forEach(e=>e.removeAttribute('data-avc-qa'));
 const skip=['button','submit','hidden','checkbox','radio','file','image','reset','color'];
 const fields=all('input,textarea,select').filter(e=>!skip.includes(e.type)&&!e.readOnly&&!e.disabled);
 const buttons=all('button,a,input[type=submit],input[type=button],input[type=checkbox],input[type=radio],'
  +'[role=button],[role=tab]');
 // what a user can click that is no button: a timeline, a canvas ("area"), or a cell of a board that listens as a
 // whole ("inner")
 const words=e=>[...e.childNodes].filter(n=>n.nodeType===3).map(n=>n.data.trim()).filter(Boolean).join(' ');
 const hears=e=>window.__qaClickable?.has(e)||e.onclick||e.onmousedown||e.onpointerdown;
 const other=all('body *').filter(e=>e.tagName!=='FORM'
  &&!e.closest('button,a,input,select,textarea,label,[role=button],[role=tab]'));
 const areas=other.filter(e=>e.tagName==='CANVAS'||hears(e)), direct=new Set(areas);
 const page=[window,document,document.documentElement,document.body].some(hears);
 areas.push(...other.filter(e=>!direct.has(e)&&words(e)&&words(e).length<60
  &&(page||[...direct].some(a=>a.contains(e)))));
 return {fields:fields.map((e,i)=>{e.setAttribute('data-avc-qa','f'+i);const p=e.previousElementSibling;
   return {names:[label(e),e.getAttribute('aria-label')||'',e.placeholder||'',(e.id||'')+' '+(e.name||''),
     p&&!label(e)&&p.textContent.length<60?p.textContent:''],
    kind:e.tagName==='SELECT'?'select':['number','range'].includes(e.type)?'number':'text',
    options:e.tagName==='SELECT'?[...e.options].map(o=>[o.value,o.text]):[]}}),
  buttons:buttons.map((e,i)=>{e.setAttribute('data-avc-qa','b'+i);const t=['checkbox','radio'].includes(e.type);
   return {name:(t?label(e):e.innerText||e.value||'').trim()||e.getAttribute('aria-label')||e.title||e.id||'',
    kind:t?'toggle':e.tagName==='A'?'link':'button'}}).concat(areas.map((e,i)=>{
   e.setAttribute('data-avc-qa','b'+(buttons.length+i));const p=e.previousElementSibling;
   return direct.has(e)?{name:[e.getAttribute('aria-label')||'',e.id,e.tagName==='CANVAS'?'canvas':'',
     words(e).slice(0,60),p&&p.textContent.length<60?p.textContent:''].join(' '),kind:'area'}
    :{name:words(e),kind:'inner'}}))}}"""
# Read-only boxes count as output; a box the runner typed in does not, or every echo of the input would pass.
# innerText runs neighbours together ("Quote42"), so each visible piece of text is listed on its own as well.
_VISIBLE_TEXT_JS = r"""() => (document.body?document.body.innerText:'')+'\n'
 +[...document.querySelectorAll('body *')].filter(e=>!['SCRIPT','STYLE'].includes(e.tagName)&&e.getClientRects().length
   &&getComputedStyle(e).visibility!=='hidden').map(e=>[...e.childNodes].filter(n=>n.nodeType===3)
   .map(n=>n.data.trim()).filter(Boolean).join(' ')).filter(Boolean).join('\n')+'\n'
 +[...document.querySelectorAll('input[readonly],input[disabled],textarea:not([data-avc-typed])')]
  .filter(e=>e.getClientRects().length>0).map(e=>e.value).join('\n')
 +'\nSTORAGE:'+JSON.stringify(Object.fromEntries(Object.entries(localStorage).filter(([k])=>!k.startsWith('__qa_'))))"""


def _web_journey_playwright(root: Path, test_text: str, blank_all: bool,
                            timeout: int, *, serve_root: Optional[Path] = None,
                            entry_name: str = "index.html", expected: str = "",
                            load_button: str = "") -> Optional[Dict[str, Any]]:
    """Real browser journey; None when Playwright/browser unavailable.
    `load_button`: clicked once more on the reloaded page, to see whether saved data really comes back."""
    try:
        from playwright.sync_api import sync_playwright  # type: ignore[import-not-found]
    except ImportError:
        return None
    try:
        serve_dir, entry_url = _playwright_serve_plan(root, serve_root, entry_name)
    except ValueError as exc:
        return {"error": f"playwright serving plan invalid: {exc}"}
    server = _serve_directory(serve_dir)
    port = server.__enter__()
    errors: List[str] = []
    try:
        with sync_playwright() as p:
            try:
                browser = p.chromium.launch(headless=True)
            except Exception:
                return None
            try:
                page = browser.new_page(accept_downloads=True)
                page.set_default_timeout(min(timeout, 30) * 1000)
                page.on("pageerror", lambda e: errors.append(str(e)))
                downloads: List[str] = []
                alerts: List[str] = []
                failed: List[str] = []
                page.on("download", lambda d: downloads.append(d.suggested_filename))

                def on_dialog(dialog: Any) -> None:
                    alerts.append(dialog.message)
                    dialog.accept()

                page.on("dialog", on_dialog)
                page.add_init_script(
                    "{window.__qaDownloads=[];const _B=window.Blob;"
                    "window.Blob=function(parts,opts){window.__qaDownloads.push((parts||[]).join(' '));"
                    "return new _B(parts,opts)};"
                    "window.__qaClickable=new WeakSet();const _L=EventTarget.prototype.addEventListener;"
                    "EventTarget.prototype.addEventListener=function(t,...a){"
                    "if(['click','mousedown','pointerdown'].includes(t))window.__qaClickable.add(this);"
                    "return _L.call(this,t,...a)}}")
                page.goto(f"http://127.0.0.1:{port}{entry_url}", wait_until="load")
                page.wait_for_timeout(1000)  # text that comes up by itself is no result of the steps
                before = page.evaluate(_VISIBLE_TEXT_JS)
                in_steps = len(expected_observable(expected)["quoted"]) > 1

                def look() -> str:
                    return (page.evaluate(_VISIBLE_TEXT_JS) + "\nALERTS:" + " ".join(alerts) + "\nDOWNLOADS:"
                            + str(page.evaluate("() => (window.__qaDownloads || []).join(' ')")) + " "
                            + " ".join(downloads))

                looks = [look()]

                def element(mark: str) -> Any:
                    found = page.locator(f'[data-avc-qa="{mark}"]')
                    if not found.count():  # the page redrew itself: mark it again, same order
                        page.evaluate(_DESCRIBE_JS)
                    return found

                def act(step: Dict[str, Any]) -> None:
                    for i, value in step.get("fill") or []:
                        try:
                            box = element(f"f{i}")
                            if box.evaluate("e => e.tagName") == "SELECT":
                                box.select_option(value, timeout=2000)
                            else:
                                box.evaluate("e => e.setAttribute('data-avc-typed','1')")
                                box.fill(value, timeout=2000)
                        except Exception as exc:  # noqa: BLE001 - the expected result decides
                            failed.append(f"could not fill field {i + 1} with {value!r}: {str(exc).splitlines()[0]}")
                    for i in step.get("click") or []:
                        try:
                            element(f"b{i}").click(timeout=2000)
                        except Exception as exc:  # noqa: BLE001 - e.g. covered by a dialog; the result decides
                            failed.append(f"could not click button {i + 1}: {str(exc).splitlines()[0]}")
                    if step.get("key"):
                        page.keyboard.press(step["key"])
                    page.wait_for_timeout(100)
                    if in_steps:
                        now = look()
                        for _ in range(4 if step else 0):  # a message may take a moment, and the next step replaces it
                            if now != looks[-1]:
                                break
                            page.wait_for_timeout(100)
                            now = look()
                        looks.append(now)

                notes = walk(test_text, lambda: page.evaluate(_DESCRIBE_JS), act, blank_all=blank_all, patience=20)
                for _ in range(15):  # an animation may take a moment before the result shows
                    page.wait_for_timeout(200)
                    after = look()
                    if assertion_met(expected, before, after, looks)[0]:
                        break
                page.reload(wait_until="load")
                page.wait_for_timeout(200)
                reloaded, loaded = page.evaluate(_VISIBLE_TEXT_JS), None
                again = find_button(load_button, page.evaluate(_DESCRIBE_JS)["buttons"]) if load_button else None
                if again is not None:
                    act({"click": [again]})
                    page.wait_for_timeout(1000)
                    loaded = look()
                return {"before": before, "after": after, "afterReload": reloaded, "afterLoad": loaded, "looks": looks,
                        "errors": errors, "notes": notes + failed, "engine": "playwright"}
            finally:
                browser.close()
    except Exception as exc:  # noqa: BLE001
        return {"error": f"playwright journey failed: {exc}"}
    finally:
        server.__exit__(None, None, None)


_PERSIST = re.compile(r"\b(persist|reload|refresh|reopen|(?:local|session)?storage|remember|(?:is|are|stays?) saved"
                      r"|(?:keep|stor|restor)\w* saved|between (?:visits|sessions)|next (?:time|visit))", re.I)


def _load_button(steps: str) -> str:
    """The button the test uses to bring saved data back: 'Load', 'Open drawing', 'Restore'."""
    names = [q for q in _QUOTED.findall(normalise(steps)) if re.search(r"\b(?:(?:re)?(?:load|open)|restore)\b", q, re.I)]
    return names[-1] if names else ""


def _kept_after_reload(expected: str, steps: str, journey: Dict[str, Any]) -> bool:
    """For a promise to keep data whose messages ('Saved') are gone on the reloaded page. The last texts must be there,
    or come up when the test's own 'Load' button is clicked there while the browser holds what was saved."""
    before, after, reloaded = (journey.get(k) or "" for k in ("before", "after", "afterReload"))

    def stored(text: str) -> str:  # shortcut: localStorage only, add IndexedDB when a product saves there
        return text.rpartition("\nSTORAGE:")[2].split("\n")[0]

    final = reloaded
    if journey.get("afterLoad") is not None:
        final = journey["afterLoad"] if stored(reloaded) not in ("{}", stored(before)) else ""
    elif not _PERSIST.search(_QUOTED.sub(" ", f"{steps} {expected}")):
        return False  # only the promise speaks of keeping: every text must be on the reloaded page
    last = " ".join(f"'{q}'" for q in expected_observable(expected)["groups"][-1])
    return (bool(last) and assertion_met(last, before, final)[0]
            and assertion_met(expected, before, final, [*(journey.get("looks") or []), after])[0])


def _check_web(root: Path, entry: Dict[str, str], *, require_browser: bool,
               timeout: int, meta: Dict[str, Any],
               serve_root: Optional[Path] = None) -> Dict[str, Any]:
    steps = entry.get("acceptance_test", "")
    test_text = f"{steps} {entry.get('capability','')}"
    # used only when the test gives no value to type: "submit empty input", "rejects missing fields"
    blank_all = bool(re.search(r"\b(invalid|empty|blank|missing|error|reject)", test_text, re.I))
    persist = bool(_PERSIST.search(test_text))
    load_button = _load_button(steps) if persist else ""
    journey = _web_journey_playwright(root, steps, blank_all, timeout, serve_root=serve_root or root,
                                      expected=entry.get("expected_result", ""), load_button=load_button)
    engine = "playwright_journey"
    if journey is None:
        meta["browser_unavailable"] = True
        if require_browser:
            return _entry(entry["capability"], "failed", "playwright_journey",
                          "mandatory browser journey could not run: Playwright/browser unavailable")
        journey = _web_journey_node(root, steps, blank_all, timeout, script_boundary=serve_root or root,
                                    load_button=load_button)
        engine = "node_dom_journey"
    if not journey:
        return _entry(entry["capability"], "failed", engine,
                      "no executable web journey (index.html or node missing)")
    if journey.get("error"):
        return _entry(entry["capability"], "failed", engine, journey["error"])
    if journey.get("errors"):
        return _entry(entry["capability"], "failed", engine,
                      f"runtime errors during workflow: {journey['errors'][:3]}",
                      journey.get("after", ""))
    after = journey.get("afterReload") if persist else journey.get("after", "")
    expected = entry.get("expected_result", "")
    ok, detail = assertion_met(expected, journey.get("before", ""), after or "",
                               () if persist else journey.get("looks") or ())
    if persist:
        if not ok and _kept_after_reload(expected, steps, journey):
            ok, detail = True, "expected texts observed, and the saved data comes back"
        detail += " (verified after reload)" if ok else " (looked after a page reload)"
    if not ok and journey.get("notes"):
        detail += "; " + "; ".join(journey["notes"][:3])
    return _entry(entry["capability"], "passed" if ok else "failed", engine, detail, after or "")


# ------------------------------------------------------------------- CLI / MCP

def _find_entry(root: Path, names: Sequence[str]) -> Optional[Path]:
    for name in names:
        p = root / name
        if p.is_file():
            return p
    for p in sorted(root.rglob("*.py")):
        if p.name.startswith("test_") or "__pycache__" in p.parts:
            continue
        text = p.read_text(encoding="utf-8", errors="ignore")
        if "__main__" in text or "def main(" in text:
            return p
    return None


def _check_cli(root: Path, entry: Dict[str, str], *, timeout: int, mcp: bool) -> Dict[str, Any]:
    inputs = extract_inputs(entry.get("acceptance_test", ""))
    py_entry = _find_entry(root, ["cli.py", "main.py", "server.py", "app.py", "__main__.py"])
    js_entry = None
    pkg = root / "package.json"
    if pkg.is_file():
        try:
            data = json.loads(pkg.read_text(encoding="utf-8", errors="ignore"))
            main = data.get("main") or (data.get("bin") or {})
            if isinstance(main, dict):
                main = next(iter(main.values()), "")
            if main and (root / str(main)).is_file():
                js_entry = root / str(main)
        except ValueError:
            pass
    if js_entry is None:
        for name in ("index.js", "server.js", "cli.js", "main.js"):
            if (root / name).is_file():
                js_entry = root / name
                break
    if py_entry is None and js_entry is None:
        return _entry(entry["capability"], "failed", "cli_invoke",
                      "no executable CLI/MCP entrypoint found to invoke")
    cmd = [sys.executable, str(py_entry)] if py_entry else [shutil.which("node") or "node", str(js_entry)]
    if mcp:
        reqs = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize",
             "params": {"protocolVersion": "2024-11-05", "capabilities": {},
                        "clientInfo": {"name": "avc-qa", "version": "1"}}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
        ]
        rc, out, err = _run(cmd, cwd=root, timeout=timeout,
                            stdin="\n".join(json.dumps(r) for r in reqs) + "\n")
        tools: List[str] = []
        for line in out.splitlines():
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            for tool in ((msg.get("result") or {}).get("tools") or []):
                if isinstance(tool, dict) and tool.get("name"):
                    tools.append(str(tool["name"]))
        if not tools:
            return _entry(entry["capability"], "failed", "mcp_invoke",
                          f"MCP server returned no tools (rc={rc}): {(err or out)[:300]}", out)
        arg = inputs[0] if inputs else "test"
        call = {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                "params": {"name": tools[0], "arguments": {"input": arg, "text": arg, "query": arg}}}
        rc, out2, err2 = _run(cmd, cwd=root, timeout=timeout,
                              stdin="\n".join(json.dumps(r) for r in reqs + [call]) + "\n")
        # Only the id==3 tools/call response counts; initialize/tools-list
        # output (incl. tool names) must not satisfy the assertion.
        call_result = None
        for line in out2.splitlines():
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if isinstance(msg, dict) and msg.get("id") == 3:
                call_result = msg
        if call_result is None:
            return _entry(entry["capability"], "failed", "mcp_invoke",
                          "MCP server returned no id=3 tools/call response", out2)
        if call_result.get("error") or (call_result.get("result") or {}).get("isError"):
            return _entry(entry["capability"], "failed", "mcp_invoke",
                          f"tools/call errored: {json.dumps(call_result)[:300]}", out2)
        result_text = json.dumps(call_result.get("result") or {})
        ok, detail = assertion_met(entry.get("expected_result", ""), "", result_text)
        return _entry(entry["capability"], "passed" if ok else "failed", "mcp_invoke",
                      f"tools={tools}; {detail}", result_text)
    args = inputs or ["--help"]
    rc, out, err = _run(cmd + args, cwd=root, timeout=timeout)
    combined = out + "\n" + err
    if rc != 0 and not out.strip():
        return _entry(entry["capability"], "failed", "cli_invoke",
                      f"CLI invocation failed rc={rc}: {err[:300]}", combined)
    ok, detail = assertion_met(entry.get("expected_result", ""), "", combined)
    return _entry(entry["capability"], "passed" if ok else "failed", "cli_invoke",
                  f"ran {Path(cmd[1]).name} {args} rc={rc}; {detail}", combined)


# ------------------------------------------------------------------- Obsidian

_OBSIDIAN_HARNESS = r"""
const fs=require('fs'),path=require('path'),Module=require('module');
const root=process.argv[2], vault=process.argv[3], input=process.argv[4]||'test';
let notices=[],commands=[],saved=null,files={};
class Plugin{constructor(app,manifest){this.app=app;this.manifest=manifest}
 addCommand(c){commands.push(c)} addSettingTab(){} registerEvent(){}
 async loadData(){return saved} async saveData(d){saved=d;
  fs.writeFileSync(path.join(vault,'data.json'),JSON.stringify(d))}}
class Notice{constructor(m){notices.push(String(m))}}
class Modal{constructor(app){this.app=app;this.contentEl={setText(){},createEl:()=>({})}}open(){}close(){}}
class PluginSettingTab{constructor(app,plugin){this.app=app;this.plugin=plugin;this.containerEl={empty(){},createEl:()=>({})}}}
class Setting{constructor(el){}setName(){return this}setDesc(){return this}
 addText(f){f({setValue(){return this},onChange(){return this}});return this}
 addToggle(f){f({setValue(){return this},onChange(){return this}});return this}}
const obsidian={Plugin,Notice,Modal,PluginSettingTab,Setting,
 MarkdownView:class{},TFile:class{},TFolder:class{},normalizePath:p=>p,
 requestUrl:async()=>{throw new Error('network disabled in acceptance QA')}};
const origLoad=Module._load;
Module._load=function(req,...a){if(req==='obsidian')return obsidian;return origLoad.call(this,req,...a)};
const app={vault:{getFiles:()=>[],getMarkdownFiles:()=>[],
  read:async f=>files[f.path]||'',modify:async(f,c)=>{files[f.path]=c},
  create:async(p,c)=>{files[p]=c;return{path:p}},adapter:{exists:async()=>false}},
 workspace:{getActiveFile:()=>({path:'note.md',basename:'note'}),
  getActiveViewOfType:()=>({editor:{getValue:()=>input,getSelection:()=>input,
   replaceSelection:t=>{files['note.md']=(files['note.md']||'')+t},
   setValue:t=>{files['note.md']=t}}}),on:()=>({})},
 metadataCache:{getFileCache:()=>null}};
(async()=>{let errors=[];
 try{const exported=require(path.join(root,'main.js'));
  const Cls=exported.default||exported;
  const plugin=new Cls(app,{id:'qa',name:'qa',version:'1'});
  await plugin.onload();
  for(const c of commands){try{
    if(c.callback)await c.callback();
    else if(c.editorCallback)await c.editorCallback(
      app.workspace.getActiveViewOfType().editor,{file:{path:'note.md'}});
    else if(c.checkCallback)c.checkCallback(false);
   }catch(e){errors.push(c.id+': '+(e&&e.message||e))}}
 }catch(e){errors.push(String(e&&e.message||e))}
 const data=fs.existsSync(path.join(vault,'data.json'))
   ?fs.readFileSync(path.join(vault,'data.json'),'utf8'):'';
 console.log(JSON.stringify({commands:commands.map(c=>c.id),notices,
  saved:JSON.stringify(saved),files,errors,data}));
})();
"""


def _check_obsidian(root: Path, entry: Dict[str, str], *, timeout: int) -> Dict[str, Any]:
    node = shutil.which("node")
    if not node or not (root / "main.js").is_file():
        return _entry(entry["capability"], "failed", "obsidian_vault",
                      "obsidian plugin main.js or node missing; cannot load in test vault")
    inputs = extract_inputs(entry.get("acceptance_test", ""))
    with tempfile.TemporaryDirectory() as tmp:
        vault = Path(tmp) / "vault"
        (vault / ".obsidian" / "plugins").mkdir(parents=True)
        harness = Path(tmp) / "harness.js"
        harness.write_text(_OBSIDIAN_HARNESS, encoding="utf-8")
        rc, out, err = _run([node, str(harness), str(root), str(vault),
                             inputs[0] if inputs else "test"], cwd=root, timeout=timeout)
    if rc != 0:
        return _entry(entry["capability"], "failed", "obsidian_vault",
                      f"plugin load failed rc={rc}: {(err or out)[:300]}", out)
    try:
        res = json.loads(out.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return _entry(entry["capability"], "failed", "obsidian_vault", f"no harness result: {out[:300]}")
    if res.get("errors"):
        return _entry(entry["capability"], "failed", "obsidian_vault",
                      f"plugin/command errors: {res['errors'][:3]}", out)
    if not res.get("commands"):
        return _entry(entry["capability"], "failed", "obsidian_vault",
                      "plugin registered no commands in test vault", out)
    # Command IDs are registration metadata, not workflow output: exclude.
    observed = " ".join([str(res.get("notices")), str(res.get("saved")),
                         json.dumps(res.get("files") or {}), str(res.get("data") or "")])
    ok, detail = assertion_met(entry.get("expected_result", ""), "", observed)
    return _entry(entry["capability"], "passed" if ok else "failed", "obsidian_vault",
                  f"commands={res.get('commands')}; {detail}", observed)


# --------------------------------------------------------------------- Chrome

# Persistent chrome.storage stub (Gemini round-6 non-blocker): the old stub
# answered every get() with {} and dropped every set(), so a popup whose
# whole job is save/restore could never pass — and a broken one looked the
# same. This stub keeps a real backing store per area (local/sync/session)
# with MV3 semantics: Promise when no callback, get(null|string|array|
# defaults-object), set/remove/clear, onChanged. The caller supplies the
# backing object + save hook so it survives journey reloads (Node harness
# object, or localStorage under Playwright).
_CHROME_STORAGE_JS = r"""
const __qaClone=v=>v===undefined?undefined:JSON.parse(JSON.stringify(v));
function __qaMakeStorage(backing,save){const listeners=[];
 function area(name){const store=backing[name]||(backing[name]={});
  const done=(v,cb)=>{if(cb){cb(v);return undefined}return Promise.resolve(v)};
  const fire=changes=>{if(Object.keys(changes).length)
   for(const f of listeners){try{f(__qaClone(changes),name)}catch(e){}}};
  return{
   get:(keys,cb)=>{if(typeof keys==='function'){cb=keys;keys=null}let out={};
    if(keys==null)out=__qaClone(store);
    else if(typeof keys==='string'){if(keys in store)out[keys]=__qaClone(store[keys])}
    else if(Array.isArray(keys)){for(const k of keys)if(k in store)out[k]=__qaClone(store[k])}
    else{for(const k in keys)out[k]=k in store?__qaClone(store[k]):keys[k]}
    return done(out,cb)},
   set:(items,cb)=>{const changes={};
    for(const k in items){changes[k]={oldValue:__qaClone(store[k]),
     newValue:__qaClone(items[k])};store[k]=__qaClone(items[k])}
    save();fire(changes);return done(undefined,cb)},
   remove:(keys,cb)=>{const changes={};
    for(const k of [].concat(keys)){if(k in store){
     changes[k]={oldValue:__qaClone(store[k])};delete store[k]}}
    save();fire(changes);return done(undefined,cb)},
   clear:(cb)=>{const changes={};
    for(const k in store){changes[k]={oldValue:__qaClone(store[k])};delete store[k]}
    save();fire(changes);return done(undefined,cb)},
   getBytesInUse:(keys,cb)=>{if(typeof keys==='function')cb=keys;
    return done(JSON.stringify(store).length,cb)},
   getKeys:(cb)=>done(Object.keys(store),cb),
   QUOTA_BYTES:10485760,
   onChanged:{addListener:f=>listeners.push(f),removeListener(){}}}}
 return{local:area('local'),sync:area('sync'),session:area('session'),
  onChanged:{addListener:f=>listeners.push(f),removeListener(){}}}}
"""


def _within_root(root: Path, raw: str) -> bool:
    """Manifest path resolves to a file inside root (traversal rejected)."""
    if not raw or "\\" in raw or raw.startswith(("/", "~")):
        return False
    try:
        target = (root / raw).resolve()
        target.relative_to(root.resolve())
    except (ValueError, OSError):
        return False
    return target.is_file()


def _check_chrome(root: Path, entry: Dict[str, str], *, require_browser: bool,
                  timeout: int, meta: Dict[str, Any]) -> Dict[str, Any]:
    manifest_path = root / "manifest.json"
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return _entry(entry["capability"], "failed", "chrome_extension",
                      "manifest.json missing/invalid; extension cannot load")
    perms = list(manifest.get("permissions") or []) + list(manifest.get("host_permissions") or [])
    meta["extension_permissions"] = perms
    dangerous = [p for p in perms if p in ("<all_urls>", "debugger", "management")]
    if dangerous and not re.search(r"all sites|every page|debug", entry.get("capability", ""), re.I):
        return _entry(entry["capability"], "failed", "chrome_extension",
                      f"over-broad permissions not justified by capability: {dangerous}")
    popup = ((manifest.get("action") or {}).get("default_popup") or "").strip()
    if popup and _within_root(root, popup):
        # Target popup.html directly (never index.html) with chrome.* stubs
        # injected before popup scripts run.
        with tempfile.TemporaryDirectory() as tmp:
            tmp_root = Path(tmp)
            for item in root.rglob("*"):
                # Whole artifact (minus bundle/previews): parent-relative
                # assets (../shared.js, ../icon.svg) must resolve when the
                # artifact root is served, as in the installed extension.
                if not item.is_file() or item.name == "bundle.zip":
                    continue
                if item.relative_to(root).parts[:1] == (".avc_previews",):
                    continue
                dest = tmp_root / item.relative_to(root)
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(item, dest)
            popup_html = (root / popup).read_text(encoding="utf-8", errors="ignore")
            # MV3 APIs return Promises when no callback is passed; stubs
            # must do the same or `await chrome.storage.local.get(...)`
            # at popup top level crashes/misbehaves. Storage backing:
            # harness-injected object (Node, survives loadScripts reload)
            # or localStorage (Playwright, survives page reload); the
            # __qa_ key is filtered out of journey snapshots.
            stub = ("<script>window.__qaDownloads=[];"
                    "const __cb=(v,cb)=>{if(cb){cb(v);return undefined}return Promise.resolve(v)};"
                    + _CHROME_STORAGE_JS +
                    "let __qaBacking=window.__qaChromeStorageData||null;"
                    "if(!__qaBacking){try{__qaBacking=JSON.parse("
                    "localStorage.getItem('__qa_chrome_storage__')||'null')}catch(e){}}"
                    "if(!__qaBacking||typeof __qaBacking!=='object')"
                    "__qaBacking={local:{},sync:{},session:{}};"
                    "window.__qaChromeStorageData=__qaBacking;"
                    "const __qaSave=()=>{try{localStorage.setItem("
                    "'__qa_chrome_storage__',JSON.stringify(__qaBacking))}catch(e){}};"
                    "window.chrome={"
                    "runtime:{sendMessage:(m,cb)=>__cb({ok:true},cb),"
                    "onMessage:{addListener(){}},getURL:p=>p,id:'avc-qa',lastError:null},"
                    "storage:__qaMakeStorage(__qaBacking,__qaSave),"
                    "tabs:{query:(q,cb)=>__cb([{id:1,url:'http://127.0.0.1/'}],cb),"
                    "sendMessage:(id,m,cb)=>__cb({ok:true},cb)},"
                    "action:{setBadgeText(){},onClicked:{addListener(){}}},"
                    "scripting:{executeScript:async()=>[]}};</script>")
            if "<head" in popup_html.lower():
                popup_html = re.sub(r"(<head[^>]*>)", r"\1" + stub, popup_html, count=1, flags=re.I)
            else:
                popup_html = stub + popup_html
            # Entry page lives in the popup's own directory, but the
            # artifact root is served/bounded: ../shared.js resolves to
            # the root (Playwright + Node), ../../ escapes are rejected.
            popup_dir = tmp_root / Path(popup).parent
            popup_dir.mkdir(parents=True, exist_ok=True)
            (popup_dir / "index.html").write_text(popup_html, encoding="utf-8")
            res = _check_web(popup_dir, entry, require_browser=require_browser,
                             timeout=timeout, meta=meta, serve_root=tmp_root)
            res["engine"] = "chrome_popup_" + res["engine"]
            res["detail"] += f"; permissions={perms}"
            return res
    sw = ((manifest.get("background") or {}).get("service_worker") or "").strip()
    if sw and _within_root(root, sw):
        node = shutil.which("node")
        if not node:
            return _entry(entry["capability"], "failed", "chrome_extension",
                          "node missing; cannot execute service worker")
        harness = (
            _CHROME_STORAGE_JS +
            "let listeners={};global.chrome={runtime:{onInstalled:{addListener:f=>listeners.installed=f},"
            "onMessage:{addListener:f=>listeners.message=f},sendMessage:()=>{}},"
            "storage:__qaMakeStorage({local:{},sync:{},session:{}},()=>{}),"
            "tabs:{query:(q,cb)=>cb?cb([]):Promise.resolve([])},"
            "action:{onClicked:{addListener:f=>listeners.clicked=f}}};"
            f"require({json.dumps(str((root / sw).resolve()))});"
            "if(listeners.installed)listeners.installed();"
            "let resp=null;if(listeners.message)listeners.message({type:'qa',input:process.argv[1]}, {}, r=>resp=r);"
            "setTimeout(()=>console.log(JSON.stringify({listeners:Object.keys(listeners),resp})),50);"
        )
        inputs = extract_inputs(entry.get("acceptance_test", ""))
        rc, out, err = _run([node, "-e", harness, inputs[0] if inputs else "test"],
                            cwd=root, timeout=timeout)
        if rc != 0:
            return _entry(entry["capability"], "failed", "chrome_extension",
                          f"service worker execution failed: {(err or out)[:300]}", out)
        ok, detail = assertion_met(entry.get("expected_result", ""), "", out)
        return _entry(entry["capability"], "passed" if ok else "failed", "chrome_extension",
                      f"permissions={perms}; {detail}", out)
    return _entry(entry["capability"], "failed", "chrome_extension",
                  "extension has no popup or service worker to exercise")


# ------------------------------------------------------------------------ n8n

def _check_n8n(root: Path, entry: Dict[str, str], *, timeout: int) -> Dict[str, Any]:
    workflow = None
    for p in sorted(root.rglob("*.json")):
        try:
            data = json.loads(p.read_text(encoding="utf-8", errors="ignore"))
        except ValueError:
            continue
        if isinstance(data, dict) and isinstance(data.get("nodes"), list) and data["nodes"]:
            workflow = data
            break
    if workflow is None:
        return _entry(entry["capability"], "failed", "n8n_execute", "no n8n workflow JSON found")
    nodes = {str(n.get("name")): n for n in workflow["nodes"] if isinstance(n, dict)}
    conns = workflow.get("connections") or {}
    for src, spec in conns.items():
        if src not in nodes:
            return _entry(entry["capability"], "failed", "n8n_execute",
                          f"connection from unknown node {src!r}")
        for branch in ((spec or {}).get("main") or []):
            for link in branch or []:
                if isinstance(link, dict) and str(link.get("node")) not in nodes:
                    return _entry(entry["capability"], "failed", "n8n_execute",
                                  f"connection to unknown node {link.get('node')!r}")
    inputs = extract_inputs(entry.get("acceptance_test", ""))
    payload: Dict[str, Any] = {"input": inputs[0] if inputs else "test", "text": inputs[0] if inputs else "test"}
    executed: List[str] = []
    unsupported: List[str] = []
    # Topological-ish execution following connections from trigger-like nodes.
    order: List[str] = []
    seen: set = set()

    def visit(name: str) -> None:
        if name in seen or name not in nodes:
            return
        seen.add(name)
        order.append(name)
        for branch in ((conns.get(name) or {}).get("main") or []):
            for link in branch or []:
                if isinstance(link, dict):
                    visit(str(link.get("node")))

    triggers = [n for n, node in nodes.items()
                if "trigger" in str(node.get("type", "")).lower() or n not in
                {str(l.get("node")) for s in conns.values() for b in ((s or {}).get("main") or []) for l in (b or []) if isinstance(l, dict)}]
    for t in triggers or list(nodes):
        visit(t)
    node_bin = shutil.which("node")
    for name in order:
        node = nodes[name]
        ntype = str(node.get("type", ""))
        params = node.get("parameters") or {}
        executed.append(name)
        if "set" in ntype.lower() or ntype.endswith(".set"):
            for assign in ((params.get("assignments") or {}).get("assignments") or []):
                if isinstance(assign, dict) and assign.get("name"):
                    payload[str(assign["name"])] = assign.get("value")
            for key, val in (params.get("values") or {}).items():
                payload[str(key)] = val
        elif "code" in ntype.lower() or "function" in ntype.lower():
            code = str(params.get("jsCode") or params.get("functionCode") or "")
            if code and node_bin:
                script = ("const $json=" + json.dumps(payload) + ";const $input={first:()=>({json:$json}),"
                          "all:()=>[{json:$json}]};let out;try{out=(function(){" + code +
                          "})()}catch(e){console.log(JSON.stringify({error:String(e)}));process.exit(0)}"
                          "console.log(JSON.stringify(out&&out[0]&&out[0].json?out[0].json:(out||$json)))")
                rc, out, err = _run([node_bin, "-e", script], cwd=root, timeout=timeout)
                try:
                    result = json.loads(out.strip().splitlines()[-1])
                    if isinstance(result, dict) and not result.get("error"):
                        payload.update(result)
                    elif isinstance(result, dict):
                        return _entry(entry["capability"], "failed", "n8n_execute",
                                      f"code node {name!r} errored: {result.get('error')}")
                except (ValueError, IndexError):
                    return _entry(entry["capability"], "failed", "n8n_execute",
                                  f"code node {name!r} produced no output: {(err or out)[:200]}")
            elif code:
                unsupported.append(name)
        elif any(k in ntype.lower() for k in ("trigger", "webhook", "manual", "if", "merge", "noop", "sticky")):
            continue
        else:
            unsupported.append(f"{name} ({ntype})")
    if unsupported:
        return _entry(entry["capability"], "failed", "n8n_execute",
                      f"workflow nodes cannot be executed in QA environment: {unsupported}")
    observed = json.dumps(payload)
    ok, detail = assertion_met(entry.get("expected_result", ""), "", observed)
    return _entry(entry["capability"], "passed" if ok else "failed", "n8n_execute",
                  f"executed nodes={executed}; {detail}", observed)


# ------------------------------------------------------------------ micro-SaaS

_WORKER_HARNESS = r"""
const fs=require('fs'),path=require('path');
const root=process.argv[2], input=process.argv[3]||'test';
let handler=null;
global.addEventListener=(t,f)=>{if(t==='fetch')handler=f};
const code=fs.readFileSync(path.join(root,'worker.js'),'utf8');
let exported=null;
try{exported=eval(code.replace(/export\s+default/,'module.exports=')
  .replace(/export\s*\{[^}]*\}/g,''))}catch(e){}
if(!handler&&exported&&exported.fetch)handler=exported.fetch;
if(!handler&&typeof module.exports==='object'&&module.exports.fetch)handler=module.exports.fetch;
(async()=>{if(!handler){console.log(JSON.stringify({error:'no fetch handler'}));return}
 try{let before='',beforeStatus=0;
  try{const beforeRes=await handler(new Request('http://127.0.0.1/'),{},{waitUntil(){}});
   beforeStatus=beforeRes.status;before=await beforeRes.text()}catch(e){before=''}
  const before_status=beforeStatus;
  const req=new Request('http://127.0.0.1/?input='+encodeURIComponent(input),
    {method:'POST',body:JSON.stringify({input,text:input}),
     headers:{'content-type':'application/json'}});
  const res=await handler(req,{},{waitUntil(){}});
  const text=await res.text();
  console.log(JSON.stringify({before_status,before:before.slice(0,4000),
    status:res.status,body:text.slice(0,4000)}));
 }catch(e){console.log(JSON.stringify({error:String(e&&e.message||e)}))}})();
"""

_APP_HARNESS = r"""
import json, sys
sys.path.insert(0, sys.argv[1])
inp = sys.argv[2] if len(sys.argv) > 2 else "test"
try:
    import app as appmod
except Exception as exc:
    print(json.dumps({"error": f"import failed: {exc}"})); raise SystemExit
app = getattr(appmod, "app", None) or getattr(appmod, "application", None)
if app is None:
    print(json.dumps({"error": "no app/application object in app.py"})); raise SystemExit
try:
    from fastapi.testclient import TestClient
    client = TestClient(app, raise_server_exceptions=False)
    r = client.get("/")
    r2 = client.post("/", json={"input": inp, "text": inp})
    print(json.dumps({"before_status": r.status_code, "before": r.text[:4000],
                      "status": r2.status_code, "body": r2.text[:4000]}))
except ImportError:
    try:
        client = app.test_client()  # Flask
        r = client.get("/")
        r2 = client.post("/", json={"input": inp, "text": inp})
        print(json.dumps({"before_status": r.status_code,
                          "before": r.get_data(as_text=True)[:4000],
                          "status": r2.status_code,
                          "body": r2.get_data(as_text=True)[:4000]}))
    except Exception as exc:
        print(json.dumps({"error": f"no test client available: {exc}"}))
"""


def _check_micro_saas(root: Path, entry: Dict[str, str], *, require_browser: bool,
                      timeout: int, meta: Dict[str, Any]) -> Dict[str, Any]:
    meta["deployment_state"] = "not_deployed_local_runtime_only"
    inputs = extract_inputs(entry.get("acceptance_test", ""))
    arg = inputs[0] if inputs else "test"
    if (root / "worker.js").is_file():
        node = shutil.which("node")
        if not node:
            return _entry(entry["capability"], "failed", "worker_runtime",
                          "node missing; cannot invoke worker fetch handler")
        with tempfile.TemporaryDirectory() as tmp:
            harness = Path(tmp) / "harness.js"
            harness.write_text(_WORKER_HARNESS, encoding="utf-8")
            rc, out, err = _run([node, str(harness), str(root), arg], cwd=root, timeout=timeout)
        try:
            res = json.loads(out.strip().splitlines()[-1])
        except (ValueError, IndexError):
            return _entry(entry["capability"], "failed", "worker_runtime",
                          f"worker invocation produced no result rc={rc}: {(err or out)[:300]}", out)
        if res.get("error"):
            return _entry(entry["capability"], "failed", "worker_runtime",
                          f"worker fetch handler error: {res['error']}", out)
        if int(res.get("status") or 0) >= 400:
            return _entry(entry["capability"], "failed", "worker_runtime",
                          f"worker workflow POST returned HTTP {res.get('status')} "
                          f"(landing GET {res.get('before_status')})", str(res.get("body")))
        ok, detail = assertion_met(entry.get("expected_result", ""),
                                   str(res.get("before") or ""), str(res.get("body") or ""))
        return _entry(entry["capability"], "passed" if ok else "failed", "worker_runtime",
                      f"local runtime only (not deployed); HTTP {res.get('status')}; {detail}",
                      str(res.get("body") or ""))
    if (root / "app.py").is_file():
        with tempfile.TemporaryDirectory() as tmp:
            harness = Path(tmp) / "harness.py"
            harness.write_text(_APP_HARNESS, encoding="utf-8")
            rc, out, err = _run([sys.executable, str(harness), str(root), arg],
                                cwd=root, timeout=timeout)
        try:
            res = json.loads(out.strip().splitlines()[-1])
        except (ValueError, IndexError):
            return _entry(entry["capability"], "failed", "saas_runtime",
                          f"app exercise produced no result rc={rc}: {(err or out)[:300]}", out)
        if res.get("error"):
            return _entry(entry["capability"], "failed", "saas_runtime",
                          f"app could not be exercised locally: {res['error']}", out)
        if int(res.get("status") or 0) >= 400:
            return _entry(entry["capability"], "failed", "saas_runtime",
                          f"app workflow POST returned HTTP {res.get('status')} "
                          f"(landing GET {res.get('before_status')})", str(res.get("body")))
        ok, detail = assertion_met(entry.get("expected_result", ""),
                                   str(res.get("before") or ""), str(res.get("body") or ""))
        return _entry(entry["capability"], "passed" if ok else "failed", "saas_runtime",
                      f"local runtime only (not deployed); HTTP {res.get('status')}; {detail}",
                      str(res.get("body") or ""))
    if (root / "index.html").is_file():
        res = _check_web(root, entry, require_browser=require_browser, timeout=timeout, meta=meta)
        res["detail"] += "; local runtime only (not deployed)"
        return res
    return _entry(entry["capability"], "failed", "saas_runtime",
                  "no worker.js/app.py/index.html to exercise; not deployed")


# ----------------------------------------------------------------- short video

def _check_short_video(root: Path, entry: Dict[str, str], *, timeout: int) -> Dict[str, Any]:
    media = [p for p in sorted(root.rglob("*"))
             if p.is_file() and p.suffix.lower() in (".mp4", ".mov", ".webm", ".mkv")]
    if not media:
        return _entry(entry["capability"], "failed", "media_probe",
                      "no rendered media file to probe")
    target = media[0]
    probe_detail = ""
    ffprobe = shutil.which("ffprobe")
    if ffprobe:
        rc, out, err = _run([ffprobe, "-v", "error", "-show_entries",
                             "format=duration:stream=codec_type,width,height",
                             "-of", "json", str(target)], cwd=root, timeout=timeout)
        if rc != 0:
            return _entry(entry["capability"], "failed", "media_probe",
                          f"ffprobe failed: {(err or out)[:200]}")
        try:
            data = json.loads(out)
            duration = float((data.get("format") or {}).get("duration") or 0)
            streams = data.get("streams") or []
        except (ValueError, TypeError):
            return _entry(entry["capability"], "failed", "media_probe", "ffprobe output unparsable")
        if duration <= 0 or not any(s.get("codec_type") == "video" for s in streams):
            return _entry(entry["capability"], "failed", "media_probe",
                          f"media has no playable video stream/duration={duration}")
        probe_detail = f"duration={duration:.1f}s streams={[s.get('codec_type') for s in streams]}"
    else:
        head = target.read_bytes()[:64]
        if target.suffix.lower() == ".mp4" and b"ftyp" not in head:
            return _entry(entry["capability"], "failed", "media_probe",
                          "mp4 container header missing (ftyp); not playable")
        if target.stat().st_size < 1024:
            return _entry(entry["capability"], "failed", "media_probe", "media file implausibly small")
        probe_detail = "container header ok (ffprobe unavailable)"
    captions = ""
    for p in sorted(root.rglob("*")):
        if not p.is_file():
            continue
        name = p.name.lower()
        is_caption = p.suffix.lower() in (".srt", ".vtt") or (
            p.suffix.lower() in (".txt", ".md")
            and any(k in name for k in ("transcript", "caption", "subtitle")))
        if is_caption:  # never README/guide/docs
            captions += p.read_text(encoding="utf-8", errors="ignore") + "\n"
    ok, detail = assertion_met(entry.get("expected_result", ""), "", captions + " " + probe_detail)
    return _entry(entry["capability"], "passed" if ok else "failed", "media_probe",
                  f"{probe_detail}; {detail}", captions)


# ---------------------------------------------------------------------- policy

MANDATORY_POLICY: Dict[str, List[str]] = {
    "digital_product": ["acceptance_execution", "web_journey"],
    "wildcard_experiment": ["acceptance_execution", "web_journey"],
    "micro_saas": ["acceptance_execution", "local_runtime_exercise", "honest_deployment_state"],
    "ecosystem_pack": ["acceptance_execution", "target_environment_execution"],
    "short_video": ["acceptance_execution", "media_probe"],
}


def run_acceptance_tests(
    artifact_dir: Path,
    spec: Any,
    *,
    venture_type: str = "digital_product",
    target_ecosystem: str = "",
    require_browser: bool = False,
    timeout: int = 30,
) -> Dict[str, Any]:
    """Execute every capability acceptance test; mandatory, fail-closed."""
    root = Path(artifact_dir)
    spec_dict = spec.model_dump() if hasattr(spec, "model_dump") else (spec or {})
    entries_in = list(spec_dict.get("capability_acceptance_tests") or [])
    meta: Dict[str, Any] = {}
    results: List[Dict[str, Any]] = []
    def _finish(passed: bool, errors: List[str]) -> Dict[str, Any]:
        out: Dict[str, Any] = {
            "passed": passed, "mandatory": True,
            "policy": MANDATORY_POLICY.get(venture_type, ["acceptance_execution"]),
            "entries": results, "errors": errors, "environment": meta,
            "browser_unavailable": bool(meta.get("browser_unavailable")),
        }
        if venture_type == "ecosystem_pack":
            # Batch 5: bind the verdict to the advertised deliverable.
            # Structural pass + env fail/unavailable/unsupported = blocked
            # with the recorded reason; only "verified" promotes.
            eco = normalize_ecosystem(target_ecosystem)
            if eco not in SUPPORTED_ECOSYSTEMS:
                status = "unsupported"
                reason = (f"target ecosystem {eco!r} is explicitly unsupported-blocked; "
                          f"supported: {', '.join(SUPPORTED_ECOSYSTEMS)}")
            elif passed:
                status, reason = "verified", ""
            elif any(re.search(r"unavailable|missing; cannot|no executable|"
                               r"cannot load|cannot invoke|cannot execute",
                               r["detail"]) for r in results) or not results:
                status = "unavailable"
                reason = "; ".join(errors) or "target environment unavailable"
            else:
                status = "failed"
                reason = "; ".join(errors)
            record = ecosystem_environment_record(
                eco, status=status, reason=reason,
                engines=[r["engine"] for r in results],
                browser_unavailable=bool(meta.get("browser_unavailable")))
            record["acceptance_passed"] = bool(passed)
            out["target_environment"] = record
            meta["target_environment"] = record
        return out

    if not root.is_dir():
        return _finish(False, [f"artifact dir missing: {root}"])
    if not entries_in:
        return _finish(False, ["no capability_acceptance_tests to execute; "
                               "core workflow unverified"])
    for raw in entries_in:
        entry = {k: str((raw or {}).get(k) or "") for k in
                 ("capability", "acceptance_test", "expected_result", "verification_method")}
        if not entry["capability"] or not entry["acceptance_test"] or not entry["expected_result"]:
            results.append(_entry(entry["capability"] or "(unnamed)", "failed", "spec",
                                  "incomplete capability acceptance entry"))
            continue
        try:
            if venture_type == "short_video":
                res = _check_short_video(root, entry, timeout=timeout)
            elif venture_type == "micro_saas":
                res = _check_micro_saas(root, entry, require_browser=require_browser,
                                        timeout=timeout, meta=meta)
            elif venture_type == "ecosystem_pack":
                eco = (target_ecosystem or "").strip().lower()
                if eco == "obsidian_plugin":
                    res = _check_obsidian(root, entry, timeout=timeout)
                elif eco == "chrome_extension":
                    res = _check_chrome(root, entry, require_browser=require_browser,
                                        timeout=timeout, meta=meta)
                elif eco == "n8n_workflow":
                    res = _check_n8n(root, entry, timeout=timeout)
                elif eco in ("mcp_server", "cli_tool"):
                    res = _check_cli(root, entry, timeout=timeout, mcp=(eco == "mcp_server"))
                else:
                    res = _entry(entry["capability"], "failed", "target_environment",
                                 f"unsupported target ecosystem {eco!r}: explicitly "
                                 f"unsupported-blocked (supported: "
                                 f"{', '.join(SUPPORTED_ECOSYSTEMS)})")
            else:
                res = _check_web(root, entry, require_browser=require_browser,
                                 timeout=timeout, meta=meta)
        except Exception as exc:  # noqa: BLE001 - QA must fail closed, not crash sprint
            res = _entry(entry["capability"], "failed", "acceptance_runner",
                         f"acceptance execution error: {type(exc).__name__}: {exc}")
        results.append(res)
    errors = [f"Acceptance failed [{r['capability']}]: {r['detail']}"
              for r in results if r["status"] != "passed"]
    return _finish(not errors and bool(results), errors)


def verify_ecosystem_target_environment(
    artifact_dir: Path,
    spec: Any,
    target_ecosystem: str,
    *,
    require_browser: bool = False,
    timeout: int = 30,
) -> Dict[str, Any]:
    """Batch 5 entry point: execute the pack in its target environment.

    Returns the ecosystem_environment_record (advertised deliverable +
    tested environment + blocked/reason) with the full acceptance result
    attached. Callers record this verbatim in venture metadata/approval;
    promotion checks it via ecosystem_promotion_gap."""
    acc = run_acceptance_tests(
        artifact_dir, spec, venture_type="ecosystem_pack",
        target_ecosystem=target_ecosystem,
        require_browser=require_browser, timeout=timeout)
    record = dict(acc["target_environment"])
    record["acceptance"] = acc
    return record
