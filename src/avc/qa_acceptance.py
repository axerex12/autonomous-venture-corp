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

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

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


def extract_labeled_inputs(test_text: str) -> List[Dict[str, str]]:
    """'bank balance 12000 and monthly expenses 3000' -> labelled known inputs
    so journeys fill the right fields instead of positional guesses."""
    out: List[Dict[str, str]] = []
    for m in re.finditer(r"([a-z][a-z ]{2,40}?)\s+(?:of\s+|is\s+|=\s*)?['\"]?(-?\d+(?:\.\d+)?)['\"]?", (test_text or "").lower()):
        label = " ".join(w for w in m.group(1).split() if w not in ("enter", "input", "set", "and", "with", "the"))
        if label and not any(o["label"] == label for o in out):
            out.append({"label": label, "value": m.group(2)})
    return out[:6]


def expected_observable(expected: str) -> Dict[str, Any]:
    quoted = [q.strip() for q in _QUOTED.findall(expected or "") if q.strip()]
    numbers = _NUMBER.findall(expected or "")
    return {"quoted": quoted, "numbers": numbers, "tokens": _tokens(expected)}


def assertion_met(expected: str, before: str, after: str) -> Tuple[bool, str]:
    """Expected result must be observable in executed output, and (for
    input-driven workflows) must not merely be static text already present
    before the workflow ran."""
    obs = expected_observable(expected)
    after_n, before_n = _norm(after), _norm(before)
    if obs["quoted"]:
        def _phrase(text: str, q: str) -> bool:
            return re.search(r"(?<![a-z0-9])" + re.escape(_norm(q)) + r"(?![a-z0-9])", text) is not None
        hit = [q for q in obs["quoted"] if _phrase(after_n, q)]
        if hit and any(not _phrase(before_n, q) for q in hit):
            return True, f"expected text observed after workflow: {hit[0]!r}"
        if hit:
            return False, "expected text was already present before the workflow ran (static text, not a result)"
        return False, f"expected text not observed in output: {obs['quoted']}"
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
const root=process.argv[2], inputs=JSON.parse(process.argv[3]||'[]'),
      invalid=process.argv[4]==='1';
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
const localStorage={getItem:k=>k in storageData?storageData[k]:null,
 setItem:(k,v)=>{storageData[k]=String(v)},removeItem:k=>{delete storageData[k]},
 clear:()=>{for(const k in storageData)delete storageData[k]}};
function snapshot(){return elements.filter(e=>!['SCRIPT','STYLE'].includes(e.tagName))
 .map(e=>[e.textContent,e.value].join(' ')).join('\n')
 +'\nSTORAGE:'+JSON.stringify(storageData)+'\nALERTS:'+alerts.join(' ')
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
 const ctx=vm.createContext(Object.assign(window,{document,localStorage,console,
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
   const p=path.resolve(root,src.replace(/^\//,''));
   if(fs.existsSync(p)){try{vm.runInContext(fs.readFileSync(p,'utf8'),ctx,{filename:src})}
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
const flush=async()=>{for(let i=0;i<5;i++)await new Promise(r=>setImmediate(r))};
(async()=>{
loadScripts();await flush();
const before=snapshot();
const fields=elements.filter(e=>['INPUT','TEXTAREA','SELECT'].includes(e.tagName)
 &&!['button','submit','hidden','checkbox','radio','file'].includes((e.type||'').toLowerCase()));
const labels={};for(const m of cleanedHtml.matchAll(/<label[^>]*for=["']([^"']+)["'][^>]*>([^<]*)<\/label>/g))labels[m[1]]=m[2];
for(const m of cleanedHtml.matchAll(/<label[^>]*>([^<]*)<input[^>]*\bid=["']([^"']+)["']/g))labels[m[2]]=m[1];
for(const m of cleanedHtml.matchAll(/<label[^>]*>([^<]*)<input[^>]*\bname=["']([^"']+)["']/g))labels[m[2]]=m[1];
let plainIdx=0;
function fieldValue(f,i){if(invalid)return '';
 const plain=inputs.filter(x=>typeof x==='string');
 const labelled=inputs.filter(x=>x&&typeof x==='object');
 const hay=[f.id,f.name,f._attrs.placeholder,labels[f.id]||'',labels[f.name]||''].join(' ').toLowerCase();
 for(const li of labelled){const words=li.label.split(/\s+/).filter(w=>w.length>2);
  if(words.some(w=>hay.includes(w)))return li.value}
 if(plainIdx<plain.length)return plain[plainIdx++];
 return f.value?f.value:(plain.length&&!labelled.length?plain[0]:'test')}
fields.forEach((f,i)=>{let v=fieldValue(f,i);
 if(f.tagName==='SELECT'){const opts=elements.filter(e=>e.tagName==='OPTION')
   .map(e=>e.value||e.textContent.trim());
  if(opts.length&&!opts.includes(v))v=opts.find(o=>o.toLowerCase().includes(String(v).toLowerCase()))||f.value||opts[0]}
 f.value=v;fire(f,'input');fire(f,'change')});
const buttons=elements.filter(e=>e.tagName==='BUTTON'||(e.tagName==='INPUT'&&['submit','button'].includes((e.type||'').toLowerCase())));
for(const b of buttons.slice(0,6)){fire(b,'click')}
for(const f of elements.filter(e=>e.tagName==='FORM')){fire(f,'submit')}
await flush();
const after=snapshot();
// reload: scripts re-run, localStorage persists
loadScripts();await flush();
const afterReload=snapshot();
console.log(JSON.stringify({before,after,afterReload,errors,storage:storageData,
 fields:fields.length,buttons:buttons.length}));
})().catch(e=>{console.log(JSON.stringify({before:'',after:'',afterReload:'',
 errors:[String(e&&e.message||e)],storage:storageData,fields:0,buttons:0}))});
"""


def _web_journey_node(root: Path, inputs: List[str], invalid: bool, timeout: int) -> Optional[Dict[str, Any]]:
    node = shutil.which("node")
    if not node or not (root / "index.html").is_file():
        return None
    with tempfile.TemporaryDirectory() as tmp:
        harness = Path(tmp) / "harness.js"
        harness.write_text(_NODE_WEB_HARNESS, encoding="utf-8")
        rc, out, err = _run([node, str(harness), str(root), json.dumps(inputs),
                             "1" if invalid else "0"], cwd=root, timeout=timeout)
    if rc != 0:
        return {"error": f"node journey failed rc={rc}: {(err or out)[:300]}"}
    try:
        return json.loads(out.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return {"error": f"node journey produced no result: {out[:300]}"}


def _web_journey_playwright(root: Path, inputs: List[str], invalid: bool,
                            timeout: int) -> Optional[Dict[str, Any]]:
    """Real browser journey; None when Playwright/browser unavailable."""
    try:
        from playwright.sync_api import sync_playwright  # type: ignore[import-not-found]
    except ImportError:
        return None
    import functools
    import http.server
    import socketserver
    import threading

    class _Quiet(socketserver.ThreadingMixIn, http.server.HTTPServer):
        daemon_threads = True

    class _Handler(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *args):  # noqa: ANN002
            pass

    httpd = _Quiet(("127.0.0.1", 0), functools.partial(_Handler, directory=str(root)))
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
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
                page.on("download", lambda d: downloads.append(d.suggested_filename))
                page.add_init_script(
                    "window.__qaDownloads=[];const _B=window.Blob;"
                    "window.Blob=function(parts,opts){window.__qaDownloads.push((parts||[]).join(' '));"
                    "return new _B(parts,opts)};")
                page.goto(f"http://127.0.0.1:{port}/index.html", wait_until="load")
                before = page.evaluate("() => document.body ? document.body.innerText : ''")
                fields = page.locator("input:visible, textarea:visible, select:visible")
                plain = [x for x in inputs if isinstance(x, str)]
                labelled = [x for x in inputs if isinstance(x, dict)]
                plain_idx = 0
                for i in range(min(fields.count(), 8)):
                    try:
                        ftype = (fields.nth(i).get_attribute("type") or "text").lower()
                        if ftype in ("button", "submit", "hidden", "checkbox",
                                     "radio", "file", "image", "reset"):
                            continue  # non-fillable
                        label_text = fields.nth(i).evaluate(
                            "el => { const ls = el.labels ? [...el.labels].map(l=>l.innerText) : [];"
                            " const wrap = el.closest('label'); if (wrap) ls.push(wrap.innerText);"
                            " return ls.join(' '); }")
                        hay = " ".join([str(fields.nth(i).get_attribute(a) or "")
                                        for a in ("id", "name", "placeholder", "aria-label")]
                                       + [str(label_text or "")]).lower()
                        matched = next((li["value"] for li in labelled
                                        if any(w in hay for w in li["label"].split() if len(w) > 2)), None)
                        tag = fields.nth(i).evaluate("el => el.tagName")
                        if tag == "SELECT":
                            # fill() throws on <select>; select_option is the
                            # real user action (by value, then label).
                            if not invalid:
                                want = matched
                                if want is None and plain_idx < len(plain):
                                    want = plain[plain_idx]; plain_idx += 1
                                if want is not None:
                                    try:
                                        fields.nth(i).select_option(want)
                                    except Exception:
                                        fields.nth(i).select_option(label=want)
                        elif invalid:
                            fields.nth(i).fill("")
                        elif matched is not None:
                            fields.nth(i).fill(matched)
                        elif plain_idx < len(plain):
                            fields.nth(i).fill(plain[plain_idx]); plain_idx += 1
                        # else: unmatched -> preserve field default, never labelled[0]
                    except Exception:
                        pass
                buttons = page.locator("button:visible, input[type=submit]:visible")
                for i in range(min(buttons.count(), 6)):
                    try:
                        buttons.nth(i).click(timeout=2000)
                    except Exception as exc:
                        errors.append(f"click failed: {exc}")
                page.wait_for_timeout(200)
                after = page.evaluate(
                    "() => (document.body ? document.body.innerText : '') + '\\nSTORAGE:'"
                    " + JSON.stringify(localStorage) + '\\nDOWNLOADS:'"
                    " + (window.__qaDownloads || []).join(' ')") + " " + " ".join(downloads)
                page.reload(wait_until="load")
                page.wait_for_timeout(200)
                after_reload = page.evaluate(
                    "() => (document.body ? document.body.innerText : '') + '\\nSTORAGE:' + JSON.stringify(localStorage)")
                return {"before": before, "after": after, "afterReload": after_reload,
                        "errors": errors, "engine": "playwright"}
            finally:
                browser.close()
    except Exception as exc:  # noqa: BLE001
        return {"error": f"playwright journey failed: {exc}"}
    finally:
        httpd.shutdown()
        httpd.server_close()


def _check_web(root: Path, entry: Dict[str, str], *, require_browser: bool,
               timeout: int, meta: Dict[str, Any]) -> Dict[str, Any]:
    test_text = f"{entry.get('acceptance_test','')} {entry.get('capability','')}"
    invalid = bool(re.search(r"\b(invalid|empty|blank|missing|error|reject)", test_text, re.I))
    persist = bool(re.search(r"\b(persist|reload|refresh|saved|storage|remember)", test_text, re.I))
    labelled = extract_labeled_inputs(entry.get("acceptance_test", ""))
    plain = [x for x in extract_inputs(entry.get("acceptance_test", ""))
             if not any(x == li["value"] for li in labelled)]
    inputs = labelled + plain  # mixed string+number inputs both reach the journey
    journey = _web_journey_playwright(root, inputs, invalid, timeout)
    engine = "playwright_journey"
    if journey is None:
        meta["browser_unavailable"] = True
        if require_browser:
            return _entry(entry["capability"], "failed", "playwright_journey",
                          "mandatory browser journey could not run: Playwright/browser unavailable")
        journey = _web_journey_node(root, inputs, invalid, timeout)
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
    ok, detail = assertion_met(entry.get("expected_result", ""), journey.get("before", ""), after or "")
    if ok and persist:
        detail += " (verified after reload)"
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
    if popup and (root / popup).is_file():
        # Target popup.html directly (never index.html) with chrome.* stubs
        # injected before popup scripts run.
        with tempfile.TemporaryDirectory() as tmp:
            tmp_root = Path(tmp)
            for item in root.rglob("*"):
                if item.is_file() and item.suffix.lower() in (".html", ".js", ".css", ".json"):
                    dest = tmp_root / item.relative_to(root)
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(item, dest)
            popup_html = (root / popup).read_text(encoding="utf-8", errors="ignore")
            # MV3 APIs return Promises when no callback is passed; stubs
            # must do the same or `await chrome.storage.local.get(...)`
            # at popup top level crashes/misbehaves.
            stub = ("<script>window.__qaDownloads=[];"
                    "const __cb=(v,cb)=>{if(cb){cb(v);return undefined}return Promise.resolve(v)};"
                    "window.chrome={"
                    "runtime:{sendMessage:(m,cb)=>__cb({ok:true},cb),"
                    "onMessage:{addListener(){}},getURL:p=>p,id:'avc-qa',lastError:null},"
                    "storage:{local:{get:(k,cb)=>__cb({},cb),set:(v,cb)=>__cb(undefined,cb),"
                    "remove:(k,cb)=>__cb(undefined,cb),clear:cb=>__cb(undefined,cb)},"
                    "sync:{get:(k,cb)=>__cb({},cb),set:(v,cb)=>__cb(undefined,cb),"
                    "remove:(k,cb)=>__cb(undefined,cb)}},"
                    "tabs:{query:(q,cb)=>__cb([{id:1,url:'http://127.0.0.1/'}],cb),"
                    "sendMessage:(id,m,cb)=>__cb({ok:true},cb)},"
                    "action:{setBadgeText(){},onClicked:{addListener(){}}},"
                    "scripting:{executeScript:async()=>[]}};</script>")
            if "<head" in popup_html.lower():
                popup_html = re.sub(r"(<head[^>]*>)", r"\1" + stub, popup_html, count=1, flags=re.I)
            else:
                popup_html = stub + popup_html
            # Run the journey from the popup's own directory so relative
            # script srcs (popup.js, ../shared.js) resolve as in-browser.
            popup_dir = tmp_root / Path(popup).parent
            popup_dir.mkdir(parents=True, exist_ok=True)
            (popup_dir / "index.html").write_text(popup_html, encoding="utf-8")
            res = _check_web(popup_dir, entry, require_browser=require_browser,
                             timeout=timeout, meta=meta)
            res["engine"] = "chrome_popup_" + res["engine"]
            res["detail"] += f"; permissions={perms}"
            return res
    sw = ((manifest.get("background") or {}).get("service_worker") or "").strip()
    if sw and (root / sw).is_file():
        node = shutil.which("node")
        if not node:
            return _entry(entry["capability"], "failed", "chrome_extension",
                          "node missing; cannot execute service worker")
        harness = (
            "let listeners={};global.chrome={runtime:{onInstalled:{addListener:f=>listeners.installed=f},"
            "onMessage:{addListener:f=>listeners.message=f},sendMessage:()=>{}},"
            "storage:{local:{get:(k,cb)=>cb?cb({}):Promise.resolve({}),"
            "set:(v,cb)=>cb?cb():Promise.resolve()}},"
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
    if not root.is_dir():
        return {"passed": False, "mandatory": True, "policy": MANDATORY_POLICY.get(venture_type, []),
                "entries": [], "errors": [f"artifact dir missing: {root}"], "environment": meta}
    if not entries_in:
        return {"passed": False, "mandatory": True, "policy": MANDATORY_POLICY.get(venture_type, []),
                "entries": [], "environment": meta,
                "errors": ["no capability_acceptance_tests to execute; core workflow unverified"]}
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
                                 f"unknown target ecosystem {eco!r}; no environment test defined")
            else:
                res = _check_web(root, entry, require_browser=require_browser,
                                 timeout=timeout, meta=meta)
        except Exception as exc:  # noqa: BLE001 - QA must fail closed, not crash sprint
            res = _entry(entry["capability"], "failed", "acceptance_runner",
                         f"acceptance execution error: {type(exc).__name__}: {exc}")
        results.append(res)
    errors = [f"Acceptance failed [{r['capability']}]: {r['detail']}"
              for r in results if r["status"] != "passed"]
    return {
        "passed": not errors and bool(results),
        "mandatory": True,
        "policy": MANDATORY_POLICY.get(venture_type, ["acceptance_execution"]),
        "entries": results,
        "errors": errors,
        "environment": meta,
        "browser_unavailable": bool(meta.get("browser_unavailable")),
    }
