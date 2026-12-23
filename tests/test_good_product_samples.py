"""A correct product must get through the acceptance runner, and a broken one must not. The audit of 2026-12-22 found
that 5 of 6 ways to describe a test on one correct calculator were rejected: these samples keep that from returning."""
from __future__ import annotations

from pathlib import Path

import pytest

from avc import qa_acceptance as qa
from avc.validator import check_playwright_render

_PAGE = """<!doctype html><html><head><title>Runway</title></head><body><h1>Runway calculator</h1>
<label for="income">{a}</label><input id="income" type="number"><label for="cost">{b}</label><input id="cost" type="number">
{extra}<button id="calc">{button}</button>{after}<p id="out"></p><script>const $=i=>document.getElementById(i);
$('calc').addEventListener('click',()=>{{const a=$('income').value,b=$('cost').value;
$('out').textContent={result}}});{js}</script></body></html>"""
_RIGHT = "(a===''||b==='')?'Please fill both fields':'Left each month: $'+(a-b).toLocaleString('en-US',{minimumFractionDigits:2})"
_CLEAR = "$('clear').addEventListener('click',()=>{$('income').value='';$('cost').value='';$('out').textContent=''});"


def _calculator(root: Path, *, a="Income", b="Costs", button="Calculate", extra="", after="", js="", result=_RIGHT) -> None:
    (root / "index.html").write_text(_PAGE.format(a=a, b=b, button=button, extra=extra, after=after, js=js,
                                                  result=result), encoding="utf-8")


MONTHLY = {"a": "Monthly income ($)", "b": "Monthly costs ($)"}
QUOTED = "Enter 5000 in 'Income' and 3200 in 'Costs', then click 'Calculate'"
# name -> (page, capability, acceptance test, expected result)
GOOD = {
    "plain words": ({}, "Surplus", "Enter income 5000 and costs 3200, then press the button", "Shows 1800"),
    "quoted field and button names": ({}, "Surplus", QUOTED, "Shows '$1,800.00'"),
    "double quotes": ({}, "Surplus", QUOTED.replace("'", '"'), 'Shows "1800"'),
    "value before the field name": (MONTHLY, "Surplus", "Type '5000' into the 'Monthly income' field and '3200' into the "
                                    "'Monthly costs' field. Click the 'Calculate' button.", "Shows 'Left each month: $1800'"),
    "names sharing a word": (MONTHLY, "Surplus", "Enter monthly costs 3200 and monthly income 5000, click Calculate", "1800"),
    "the word error": ({}, "Budget error finder", "Enter income 5000 and costs 3200, then press the button", "Shows 1800"),
    "the word saved": ({}, "Shows money saved each month", QUOTED, "Shows '1800'"),
    "the result told in the steps": ({}, "Surplus", QUOTED + ". Verify it shows '1800'.", "Shows '1800'"),
    "a clear button": ({"extra": "<button id='clear'>Clear</button>", "js": _CLEAR}, "Surplus",
                       "Enter income 5000 and costs 3200, then press the button", "Shows 1800"),
    "a help pop-up first": ({"extra": "<button id='help'>Help</button><div id='m' style='display:none;position:fixed;"
                             "inset:0;background:#0008'>Help text</div>",
                             "js": "$('help').addEventListener('click',()=>{$('m').style.display='block'});"}, "Surplus",
                            "Enter income 5000 and costs 3200 and click", "Shows 1800"),
    "a longer button name": ({"button": "Calculate surplus"}, "Surplus", QUOTED, "Shows '1800'"),
    "an empty field": ({}, "Rejects empty input", "Leave both fields empty and click 'Calculate'",
                       "Shows 'Please fill both fields'"),
    "one empty field": ({}, "Asks for the missing value", "Enter 5000 in 'Income', leave 'Costs' empty and click "
                        "'Calculate'", "Shows 'Please fill both fields'"),
}
_WRONG_SUM = _RIGHT.replace("(a-b)", "(+a + +b)")
BROKEN = {
    "forgets its data": ({}, "Keeps saved results between visits", QUOTED, "Shows '1800'"),
    "wrong sum": ({"result": _WRONG_SUM}, "Surplus", QUOTED, "Shows '1800'"),
    "button does nothing": ({"js": "$('calc').replaceWith($('calc').cloneNode(true));", "result": "''"}, "Surplus",
                            QUOTED, "Shows '1800'"),
    "only half of the result": ({}, "Surplus and yearly total", QUOTED, "Shows '1800' and '21600 per year'"),
    "no check of empty fields": ({"result": "'Left each month: '+(a-b)"}, "Rejects empty input",
                                 "Leave both fields empty and click 'Calculate'", "Shows 'Please fill both fields'"),
    "result was already on the page": ({"after": "<p>Example: 1800</p>", "result": "''"}, "Surplus", QUOTED, "Shows '1800'"),
    "swapped fields": (MONTHLY | {"result": _RIGHT.replace("(a-b)", "(b-a)")}, "Surplus",
                       "Enter monthly income 5000 and monthly costs 3200, click Calculate", "Shows 'month: $1800'"),
    "crash": ({"result": "nope.value"}, "Surplus", QUOTED, "Shows '1800'"),
}


def _run(root: Path, sample, *, browser: bool):
    page, capability, steps, expected = sample
    _calculator(root, **page)
    entry = {"capability": capability, "acceptance_test": steps, "expected_result": expected}
    [res] = qa.run_acceptance_tests(root, {"capability_acceptance_tests": [entry]}, require_browser=browser)["entries"]
    return res


@pytest.fixture(params=["node", "browser"])
def browser(request, monkeypatch) -> bool:
    if request.param == "node":
        monkeypatch.setattr(qa, "_web_journey_playwright", lambda *a, **k: None)
        return False
    if not _has_browser():
        pytest.skip("no Playwright browser here")
    return True


def _has_browser(found=[]) -> bool:  # noqa: B006 - asked once per run
    if not found:
        try:
            from playwright.sync_api import sync_playwright
            with sync_playwright() as p:
                p.chromium.launch(headless=True).close()
            found.append(True)
        except Exception:  # noqa: BLE001
            found.append(False)
    return found[0]


@pytest.mark.parametrize("name", GOOD)
def test_a_correct_product_passes(tmp_path: Path, browser: bool, name: str) -> None:
    res = _run(tmp_path, GOOD[name], browser=browser)
    assert res["status"] == "passed", res


@pytest.mark.parametrize("name", BROKEN)
def test_a_broken_product_fails(tmp_path: Path, browser: bool, name: str) -> None:
    res = _run(tmp_path, BROKEN[name], browser=browser)
    assert res["status"] == "failed", res


def test_the_failure_names_the_button_the_page_lacks(tmp_path: Path, browser: bool) -> None:
    res = _run(tmp_path, ({"result": "''"}, "Export", "Enter income 5000 and click 'Export CSV'", "Shows 'done'"),
               browser=browser)
    assert "'Export CSV'" in res["detail"] and "Calculate" in res["detail"], res


_LIFT = """<!doctype html><html><body><p id="floor">Floor 0</p><button id="go">Descend</button><div id="x"></div><script>
let n=0;const $=i=>document.getElementById(i);$('go').addEventListener('click',()=>setTimeout(()=>{n++;
$('floor').textContent='Floor '+n;if(n===2){const b=document.createElement('button');b.id='s';b.textContent='Souvenir';
$('x').appendChild(b);b.addEventListener('click',()=>{$('floor').textContent='Souvenir saved'})}},600))</script></body></html>"""


@pytest.mark.parametrize("steps, expected, passes", [
    ("Click the button labeled 'Descend'", "Shows 'Floor 1'", True),
    ("Press the big red button that says \"Descend\" once", "Shows 'Floor 1'", True),
    ("Click the 'Descend' button three times", "Shows 'Floor 3'", True),
    ("Click the button labeled 'Descend' 4 times.", "Shows 'Floor 4'", True),
    ("Click 'Descend' twice, then click the button named 'Souvenir'", "Shows 'Souvenir saved'", True),
    ("Click 'Descend' three times", "Shows 'Floor 4'", False),
    ("Click 'Descend' and then click 'Descend' twice", "Shows 'Floor 4'", False),
    ("Click 'Descend 5 times' once", "Shows 'Floor 5'", False),
    ("Click the button labeled 'Ascend'", "Shows 'Floor -1'", False)])
def test_a_game_with_animations_is_played_as_written(tmp_path: Path, browser: bool, steps: str, expected: str,
                                                     passes: bool) -> None:
    (tmp_path / "index.html").write_text(_LIFT, encoding="utf-8")
    entry = {"capability": "Ride the lift", "acceptance_test": steps, "expected_result": expected}
    [res] = qa.run_acceptance_tests(tmp_path, {"capability_acceptance_tests": [entry]}, require_browser=browser)["entries"]
    assert (res["status"] == "passed") is passes, res


def test_repeated_clicks_follow_the_button_when_the_page_moves_it(tmp_path: Path, browser: bool) -> None:
    (tmp_path / "index.html").write_text("""<!doctype html><html><body><p id="page">Page 1</p><div id="x"></div>
<button id="next">Next</button><script>let n=1;const $=i=>document.getElementById(i);$('next').addEventListener('click',()=>{
n++;$('page').textContent='Page '+n;if(n===2)$('x').innerHTML='<button id="back">Back</button>'})</script></body></html>""",
                                         encoding="utf-8")
    entry = {"capability": "Turn pages", "acceptance_test": "Click 'Next' three times", "expected_result": "Shows 'Page 4'"}
    [res] = qa.run_acceptance_tests(tmp_path, {"capability_acceptance_tests": [entry]}, require_browser=browser)["entries"]
    assert res["status"] == "passed", res


def test_text_that_comes_up_by_itself_does_not_pass(tmp_path: Path, browser: bool) -> None:
    (tmp_path / "index.html").write_text("""<!doctype html><html><body><p id="p"></p><button>Start</button><script>
setTimeout(()=>{document.getElementById('p').textContent='Ready to play'},600)</script></body></html>""", encoding="utf-8")
    entry = {"capability": "Start a game", "acceptance_test": "Click 'Start'", "expected_result": "Shows 'Ready to play'"}
    [res] = qa.run_acceptance_tests(tmp_path, {"capability_acceptance_tests": [entry]}, require_browser=browser)["entries"]
    assert res["status"] == "failed", res


def test_steps_after_a_click_use_what_that_click_brought_up(tmp_path: Path, browser: bool) -> None:
    (tmp_path / "index.html").write_text("""<!doctype html><html><body><h1>Tasks</h1><button id="new">New task</button>
<div id="form"></div><ul id="list"></ul><script>document.getElementById('new').addEventListener('click',()=>{
const f=document.getElementById('form');const i=document.createElement('input');i.id='title';i.placeholder='Title';
const b=document.createElement('button');b.id='save';b.textContent='Save';f.appendChild(i);f.appendChild(b);
b.addEventListener('click',()=>{const li=document.createElement('li');li.textContent='1. '+i.value;
document.getElementById('list').appendChild(li)})})</script></body></html>""", encoding="utf-8")
    entry = {"capability": "Add a task", "expected_result": "The list shows '1. Buy Bob's milk'",
             "acceptance_test": "Click 'New task', enter 'Buy Bob's milk' in 'Title' and click 'Save'"}
    [res] = qa.run_acceptance_tests(tmp_path, {"capability_acceptance_tests": [entry]}, require_browser=browser)["entries"]
    assert res["status"] == "passed", res


def test_lists_and_checkboxes_are_set_by_name(tmp_path: Path) -> None:
    if not _has_browser():
        pytest.skip("no Playwright browser here")
    (tmp_path / "index.html").write_text("""<!doctype html><html><body><h1>Price</h1><label>Hours <input id="h"></label>
<label>Period <select id="p"><option value="1">Weekly</option><option value="4">Monthly</option></select></label>
<label><input type="checkbox" id="tax"> Add tax</label><button id="go">Quote</button><output id="o"></output><script>
const $=i=>document.getElementById(i);$('go').onclick=()=>{$('o').textContent='Total '+$('h').value*$('p').value*($('tax').checked?2:1)}
</script></body></html>""", encoding="utf-8")
    entry = {"capability": "Quote", "expected_result": "Shows 'Total 80'",
             "acceptance_test": "Enter 10 in 'Hours', choose Monthly in 'Period', check 'Add tax' and click 'Quote'"}
    [res] = qa.run_acceptance_tests(tmp_path, {"capability_acceptance_tests": [entry]}, require_browser=True)["entries"]
    assert res["status"] == "passed", res


def test_a_message_box_counts_as_output(tmp_path: Path, browser: bool) -> None:
    (tmp_path / "index.html").write_text("""<!doctype html><html><body><h1>Form</h1><input id="n" placeholder="Name">
<button id="go">Go</button><script>document.getElementById('go').addEventListener('click',()=>{
if(!document.getElementById('n').value)alert('Name is required')})</script></body></html>""", encoding="utf-8")
    entry = {"capability": "Rejects missing name", "acceptance_test": "Click 'Go'", "expected_result": "Shows 'Name is required'"}
    [res] = qa.run_acceptance_tests(tmp_path, {"capability_acceptance_tests": [entry]}, require_browser=browser)["entries"]
    assert res["status"] == "passed", res


def test_an_echo_of_the_input_is_no_result(tmp_path: Path, browser: bool) -> None:
    (tmp_path / "index.html").write_text("""<!doctype html><html><body><h1>Prompt</h1><textarea id="t" placeholder="Text">
</textarea><button id="go">Go</button></body></html>""", encoding="utf-8")
    entry = {"capability": "Formats text", "acceptance_test": "Enter 'hello world' and click 'Go'",
             "expected_result": "Shows 'hello world'"}
    [res] = qa.run_acceptance_tests(tmp_path, {"capability_acceptance_tests": [entry]}, require_browser=browser)["entries"]
    assert res["status"] == "failed" or not browser, res  # the Node shim has no way to tell a typed box from output


@pytest.mark.parametrize("script, loses", [
    ("box.innerHTML = '<input id=\"q\" type=\"text\" placeholder=\"Search\">'; wire();", True),
    ("document.getElementById('hits').textContent = 'searching';", False),
])
def test_a_field_that_is_replaced_while_typing_is_reported(tmp_path: Path, script: str, loses: bool) -> None:
    if not _has_browser():
        pytest.skip("no Playwright browser here")
    (tmp_path / "index.html").write_text(f"""<!doctype html><html><body><h1>Search the list of notes</h1><div id="box">
<input id="q" type="text" placeholder="Search"></div><p id="hits"></p><script>const box=document.getElementById('box');
function wire(){{document.getElementById('q').addEventListener('input',()=>{{{script}}})}}wire()</script></body></html>""",
                                         encoding="utf-8")
    errors, _, _ = check_playwright_render(tmp_path / "index.html", require_playwright=True)
    assert any("focus loss" in e for e in errors) is loses, errors


_MUSIC_BOX = """<!doctype html><html><head><title>Music box</title></head><body><h1>Music box</h1>
<button id="circle">Circle</button><div id="timeline" style="height:90px">Click Timeline to add notes</div>
<button id="play">Play</button><button id="pause">Pause</button><button id="save">Save</button>
<button id="load">Load</button><p id="status"></p><script>const $=i=>document.getElementById(i);let shape='',notes=[];
const on=(i,f)=>$(i).addEventListener('click',f),say=t=>{$('status').textContent=t};
on('circle',()=>{shape='Circle'});on('timeline',()=>{if(shape){notes.push(shape);say('Note added: '+shape)}});
on('play',()=>say('Playing'));on('pause',()=>say('Paused'));
on('save',()=>{localStorage.setItem('notes',JSON.stringify(notes));say('Composition saved')});
on('load',()=>{const s=localStorage.getItem('notes');say(s?'Composition loaded':'Nothing saved yet')});
</script></body></html>"""
_AREA = ("Places shapes on a timeline", "Click the button labeled 'Circle', then click on the area labeled 'Timeline'. Verify "
         "that the text 'Note added: Circle' appears.", "'Note added: Circle'")
_STATUS = ("Plays and pauses", "Click the button labeled 'Play' and verify that the text 'Playing' appears. Then click the "
           "button labeled 'Pause' and verify that the text 'Paused' appears.", "'Playing' then 'Paused'")
_SAVE = ("Save and reload compositions in the browser", "Click 'Save' and verify that 'Composition saved' appears. Then click "
         "'Load' and verify that 'Composition loaded' appears.", "'Composition saved' and then 'Composition loaded'")
_VISIT = ("Keeps compositions", "Click 'Save' and verify that 'Composition saved' appears. Reload the page and verify that "
          "'Composition loaded' is shown.", "'Composition saved', after the reload 'Composition loaded'")
_RESTORES = "if(localStorage.getItem('notes'))say('Composition loaded');"


@pytest.mark.parametrize("sample, change, passes", [
    (_AREA, ("", ""), True), (_AREA, ("say('Note added: '+shape)", "0"), False),
    (_STATUS, ("", ""), True), (_STATUS, ("say('Playing')", "0"), False), (_STATUS, ("say('Paused')", "0"), False),
    (_STATUS, ("say('Playing')", "say('Paused')"), False),
    (_SAVE, ("", ""), True), (_SAVE, ("localStorage.setItem('notes',JSON.stringify(notes))", "0"), False),
    (_SAVE, ("const s=localStorage.getItem('notes')", "const s=notes.length"), False),  # Load reads memory, not storage
    (_SAVE, ("localStorage.setItem('notes',JSON.stringify(notes))", "window.kept=1"), False),
    ((_SAVE[0], _SAVE[1].replace("'Load'", "'Reload'"), _SAVE[2]), (">Load<", ">Reload<"), True),
    (_VISIT, ("</script>", _RESTORES + "</script>"), True), (_VISIT, ("", ""), False),
])
def test_a_status_line_that_changes_is_read_after_every_step(tmp_path: Path, browser: bool, sample, change, passes) -> None:
    """Fairground Echoes, the first product the team built, was stopped on 2026-12-23 by tests no page could pass."""
    capability, steps, expected = sample
    (tmp_path / "index.html").write_text(_MUSIC_BOX.replace(*change) if change[0] else _MUSIC_BOX, encoding="utf-8")
    entry = {"capability": capability, "acceptance_test": steps, "expected_result": expected}
    [res] = qa.run_acceptance_tests(tmp_path, {"capability_acceptance_tests": [entry]}, require_browser=browser)["entries"]
    assert (res["status"] == "passed") is passes and "runtime errors" not in res["detail"], res["detail"]


def test_texts_from_earlier_looks_count_only_in_the_order_told() -> None:
    looks = ["Ready", "Playing"]
    assert qa.assertion_met("'Playing' then 'Paused'", "Ready", "Paused", looks)[0]
    assert not qa.assertion_met("'Paused' then 'Playing'", "Ready", "Paused", looks)[0]
    assert not qa.assertion_met("'Playing' then 'Paused'", "Ready", "Ready", looks)[0]
    assert not qa.assertion_met("'Playing' then 'Paused'", "Ready", "Paused")[0]
    assert not qa.assertion_met("'Playing' and 'Paused'", "Ready", "Paused", looks)[0]  # no order told: both at once


_LIST = ("<label for='item'>Item</label><input id='item'><button id='add'>Add</button><ul id='l'></ul>",
         "let k=JSON.parse(localStorage.getItem('k')||'[]');const r=()=>{$('l').textContent=k.join(', ')};r();"
         "$('add').addEventListener('click',()=>{k.push($('item').value);localStorage.setItem('k',JSON.stringify(k));r()});")
_ADD = "Enter 'Milk' in 'Item', click 'Add', enter 'Eggs' in 'Item' and click 'Add'."
_FORM = ("<label for='n'>Name</label><input id='n'><label for='e'>Email</label><input id='e'><button id='go'>Submit</button>",
         "$('go').addEventListener('click',()=>say('Sent to '+$('n').value+' at '+$('e').value))")
_LOAD = ("<button id='a'>Save</button><button id='b'>Load</button>",
         "$('a').addEventListener('click',()=>{localStorage.setItem('x','1');say('Saved')});"
         "$('b').addEventListener('click',()=>say(localStorage.getItem('x')?'Loaded':'Nothing to load'));")


@pytest.mark.parametrize("page, change, steps, expected, passes", [
    (_LIST, ("", ""), _ADD, "Shows 'Milk' and 'Eggs'", True),
    (_LIST, ("k.push($('item').value)", "k=[$('item').value]"), _ADD, "Shows 'Milk' and 'Eggs'", False),  # the second overwrites the first
    (_LIST, ("", ""), _ADD + " Reload the page.", "'Milk' and 'Eggs' are shown", True),
    (_LIST, ("stringify(k)", "stringify(k.slice(-1))"), _ADD + " Reload the page.", "'Milk' and 'Eggs' are shown", False),
    (_LOAD, ("", ""), "Click 'Save', refresh the page, click the button labeled 'Load'.", "'Loaded'", True),
    (_LOAD, ("localStorage.setItem('x','1')", "0"), "Click 'Save', refresh the page, click 'Load'.", "'Loaded'", False),
    (_FORM, ("", ""), "Click the field labeled 'Name' and type 'Bob'. Click the field labeled 'Email' and type 'b@x.com'. "
     "Click 'Submit'.", "'Sent to Bob at b@x.com'", True),
])
def test_data_that_is_lost_does_not_pass(tmp_path: Path, browser: bool, page, change, steps: str, expected: str,
                                         passes: bool) -> None:
    body, script = page
    (tmp_path / "index.html").write_text(f"""<!doctype html><html><body>{body}<p id="s"></p><script>
const $=i=>document.getElementById(i),say=t=>{{$('s').textContent=t}};
{script.replace(*change) if change[0] else script}</script></body></html>""", encoding="utf-8")
    entry = {"capability": "x", "acceptance_test": steps, "expected_result": expected}
    [res] = qa.run_acceptance_tests(tmp_path, {"capability_acceptance_tests": [entry]}, require_browser=browser)["entries"]
    assert (res["status"] == "passed") is passes and "runtime errors" not in res["detail"], res["detail"]


_CELLS = "<div id='grid'>" + "".join(f"<div class='cell'>{n}</div>" for n in ("A1", "B2", "C3")) + "</div>"


@pytest.mark.parametrize("body, script, steps, expected, passes", [
    (_CELLS, "$('grid').addEventListener('click',e=>say('Chosen: '+e.target.textContent))", "Click the cell 'C3'.",
     "'Chosen: C3'", True),
    (_CELLS, "$('grid').addEventListener('click',()=>say('Chosen: A1'))", "Click the cell 'C3'.", "'Chosen: C3'", False),
    ("<h2>Track</h2><div aria-label='Track' id='t' style='height:50px'></div>", "document.addEventListener('click',()=>0);"
     "$('t').onclick=()=>say('Note added')", "Click on the area labeled 'Track'.", "'Note added'", True),
    ("<h2>Play a tune</h2><button id='p' aria-label='Play'>&#9654;</button>", "document.addEventListener('click',()=>0);"
     "$('p').onclick=()=>say('Playing')", "Click 'Play'.", "'Playing'", True),
    ("<button id='a'>Play</button><button id='b'>Stop</button>", "$('a').onclick=()=>setTimeout(()=>say('Playing'),300);"
     "$('b').onclick=()=>say('Stopped')", "Click 'Play', then click 'Stop'.", "'Playing' then 'Stopped'", True),
])
def test_boards_and_slow_messages_in_a_real_browser(tmp_path: Path, body: str, script: str, steps: str, expected: str,
                                                    passes: bool) -> None:
    if not _has_browser():
        pytest.skip("no Playwright browser here")
    (tmp_path / "index.html").write_text(f"""<!doctype html><html><body>{body}<p id="s"></p><script>
const $=i=>document.getElementById(i),say=t=>{{$('s').textContent=t}};{script}</script></body></html>""", encoding="utf-8")
    entry = {"capability": "x", "acceptance_test": steps, "expected_result": expected}
    [res] = qa.run_acceptance_tests(tmp_path, {"capability_acceptance_tests": [entry]}, require_browser=True)["entries"]
    assert (res["status"] == "passed") is passes, res["detail"]
