"""Gemini round-5 regression tests: script order, parseHtml, temp leak."""
import glob
import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from avc.qa_acceptance import _check_chrome, _check_web, _run  # noqa: E402

ENTRY = {"capability": "compute total", "acceptance_test": "enter 'hello' and click",
         "expected_result": "shows 'hello-result'", "verification_method": "execute"}


def test_mv3_popup_external_script_after_inline_stub(tmp_path):
    # popup in a subdir; external popup.js touches chrome.storage at top
    # level (promise style, no callback) and is referenced relatively.
    (tmp_path / "manifest.json").write_text(json.dumps(
        {"manifest_version": 3, "name": "x", "version": "1",
         "action": {"default_popup": "popup/popup.html"},
         "permissions": ["storage"]}))
    pop = tmp_path / "popup"
    pop.mkdir()
    (pop / "popup.html").write_text(
        "<html><head></head><body><input id='q'><button id='b'>Go</button>"
        "<div id='out'></div><script src='popup.js'></script></body></html>")
    (pop / "popup.js").write_text(
        "chrome.storage.local.get('x').then(()=>{"
        "document.getElementById('b').addEventListener('click',async()=>{"
        "await chrome.storage.local.set({x:1});"
        "const tabs=await chrome.tabs.query({active:true});"
        "document.getElementById('out').textContent="
        "document.getElementById('q').value+'-result-'+tabs.length})});")
    res = _check_chrome(tmp_path, dict(ENTRY), require_browser=False,
                        timeout=10, meta={})
    assert res["status"] == "passed", res


def test_inline_stub_runs_before_external_and_order_preserved(tmp_path):
    # Document order: inline defines value, external uses it, later inline
    # appends. External-first execution would crash on undefined.
    (tmp_path / "index.html").write_text(
        "<html><body><input id='q'><button id='b'>Go</button><div id='out'></div>"
        "<script>window.__order=['inline1']</script>"
        "<script src='app.js'></script>"
        "<script>window.__order.push('inline2')</script></body></html>")
    (tmp_path / "app.js").write_text(
        "window.__order.push('external');"
        "document.getElementById('b').addEventListener('click',()=>{"
        "document.getElementById('out').textContent="
        "document.getElementById('q').value+'-result '+window.__order.join(',')})")
    entry = dict(ENTRY, expected_result="shows 'hello-result inline1,external,inline2'")
    res = _check_web(tmp_path, entry, require_browser=False, timeout=10, meta={})
    assert res["status"] == "passed", res


def test_parsehtml_ignores_script_innerhtml_literal(tmp_path):
    # The expected text exists ONLY as a JS string literal before the
    # workflow; fake elements parsed from script source must not put it
    # in the before snapshot (which would reject it as static text).
    (tmp_path / "index.html").write_text(
        "<html><body><input id='q'><button id='b'>Go</button><div id='out'></div>"
        "<script>document.getElementById('b').addEventListener('click',()=>{"
        "document.getElementById('out').innerHTML="
        "'<span>'+document.getElementById('q').value+'-result</span>'})"
        "</script><style>.x{content:'hello-result'}</style></body></html>")
    res = _check_web(tmp_path, dict(ENTRY), require_browser=False,
                     timeout=10, meta={})
    assert res["status"] == "passed", res


def test_run_leaves_no_temp_home(tmp_path):
    pattern = os.path.join(tempfile.gettempdir(), "avc-qa-home-*")
    before = set(glob.glob(pattern))
    rc, out, _ = _run([sys.executable, "-c", "print('ok')"],
                      cwd=tmp_path, timeout=10)
    assert rc == 0 and "ok" in out
    assert set(glob.glob(pattern)) == before


def test_onclick_appends_and_event_this_binding(tmp_path, monkeypatch):
    # the Node shim's order (inline handler last); a real browser runs the inline one first
    monkeypatch.setattr("avc.qa_acceptance._web_journey_playwright", lambda *a, **k: None)
    (tmp_path / "index.html").write_text(
        "<html><body><input id='q'>"
        "<button id='b' onclick=\"document.getElementById('out').textContent+="
        "' inline-'+event.type+'-'+this.id\">Go</button>"
        "<div id='out'></div><script>"
        "document.getElementById('b').addEventListener('click',()=>{"
        "document.getElementById('out').textContent="
        "document.getElementById('q').value+'-result'})</script></body></html>")
    entry = dict(ENTRY, expected_result="shows 'hello-result inline-click-b'")
    res = _check_web(tmp_path, entry, require_browser=False, timeout=10, meta={})
    assert res["status"] == "passed", res


def test_select_value_from_options(tmp_path):
    (tmp_path / "index.html").write_text(
        "<html><body><label for='mode'>Mode</label>"
        "<select id='mode'><option value='fast'>Fast</option>"
        "<option value='hello'>Hello</option></select>"
        "<button id='b'>Go</button><div id='out'></div><script>"
        "document.getElementById('b').addEventListener('click',()=>{"
        "document.getElementById('out').textContent="
        "document.getElementById('mode').value+'-result'})</script></body></html>")
    res = _check_web(tmp_path, dict(ENTRY), require_browser=False,
                     timeout=10, meta={})
    assert res["status"] == "passed", res


def test_qa_payload_hydrates_spec_from_disk(tmp_path):
    from avc.boardroom import BoardroomOrchestrator
    from avc.config import Settings
    from avc.llm import MockLLMClient
    from avc.models import VenturePhase, VentureRecord, VentureStatus, VentureType
    from avc.state import StateStore
    from avc.telegram_bot import TelegramController
    from avc.treasury import TreasuryManager
    from test_vnext_batch3_spec_gate import complete_spec

    settings = Settings(AVC_ROOT_DIR=tmp_path, AVC_STATE_DIR=tmp_path / "state",
                        AVC_DOCS_DIR=tmp_path / "docs", AVC_DRY_RUN=False)
    store = StateStore(settings.resolved_state_dir, settings.resolved_docs_dir)
    treasury = TreasuryManager(store, settings.allowed_vendors)
    orch = BoardroomOrchestrator(
        settings=settings, state_store=store, llm=MockLLMClient(),
        treasury=treasury,
        telegram=TelegramController(bot_token="", chat_id="",
                                    state_store=store, treasury=treasury))
    art = tmp_path / "art"
    art.mkdir()
    spec = complete_spec()
    (art / "spec.json").write_text(json.dumps(spec.model_dump(mode="json")))
    (art / "index.html").write_text("<html><body>x</body></html>")
    venture = VentureRecord(
        venture_id="ven_1", title="T", venture_type=VentureType.DIGITAL_PRODUCT,
        thesis="t", artifact_dir=str(art), metadata={}, spec={},
        status=VentureStatus.BUILDING, phase=VenturePhase.BUILD_CORE)
    payload = json.loads(orch._build_qa_payload(venture))
    assert payload["product_spec"] is not None
    assert payload["capability_acceptance_tests"]
    assert venture.spec  # hydrated in place for the QA loop too


def test_gpu_finder_cleared_check_before_status_filter(tmp_path, monkeypatch):
    from avc.boardroom import BoardroomOrchestrator
    from avc.config import Settings
    from avc.llm import MockLLMClient
    from avc.models import (GPUJob, GPUJobStatus, VenturePhase, VentureRecord,
                            VentureStatus, VentureType)
    from avc.state import StateStore
    from avc.telegram_bot import TelegramController
    from avc.treasury import TreasuryManager

    settings = Settings(AVC_ROOT_DIR=tmp_path, AVC_STATE_DIR=tmp_path / "state",
                        AVC_DOCS_DIR=tmp_path / "docs", AVC_DRY_RUN=False)
    store = StateStore(settings.resolved_state_dir, settings.resolved_docs_dir)
    treasury = TreasuryManager(store, settings.allowed_vendors)
    orch = BoardroomOrchestrator(
        settings=settings, state_store=store, llm=MockLLMClient(),
        treasury=treasury,
        telegram=TelegramController(bot_token="", chat_id="",
                                    state_store=store, treasury=treasury))
    venture = VentureRecord(
        venture_id="ven_gpu", title="Vid", venture_type=VentureType.SHORT_VIDEO,
        thesis="t", artifact_dir=str(tmp_path / "art"),
        metadata={"spec_blocked_paused": True}, gpu_job_id="job1",
        status=VentureStatus.AWAITING_HUMAN, phase=VenturePhase.BUILD_CORE)
    store.upsert_venture(venture)
    store.upsert_gpu_job(GPUJob(job_id="job1", venture_id="ven_gpu",
                                job_type="short_video_render", status=GPUJobStatus.COMPLETED,
                                spec_path="s", output_path="o"))

    def fake_cleared(v):
        v.metadata.pop("spec_blocked_paused", None)
        v.status = VentureStatus.AWAITING_GPU  # restored pre-pause status
        return True

    monkeypatch.setattr(orch, "_spec_block_cleared", fake_cleared)
    monkeypatch.setattr(orch, "_approval_gap", lambda v: "")
    found = orch._find_ready_gpu_venture()
    assert found is not None and found.venture_id == "ven_gpu"
