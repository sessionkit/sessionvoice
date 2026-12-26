"""Talk's bar view (?view=bar): src/talk/index.html as one row in a host's foot bar.

A host (the Explorer) frames the page at bar height. The row shows the newest line; a
tap shows the full view and tells the host to grow the frame, Close or Esc shows the
row and tells it to shrink. The host may set the view and three colours. No message
carries a word of the talk.

Static tests read the page's text, in the style of tests/test_talk_page_pair.py. The
behaviour tests run the page's script under node with a fake DOM, and skip when node
is not installed. A real browser look is the review's, not this file's.
"""
import json, re, shutil, subprocess
from pathlib import Path

import pytest

from talk import server

PAGE = Path(server.__file__).parent / "index.html"


def page():
    return PAGE.read_text()


def script():
    js = page()
    return js[js.index("<script>") + len("<script>"):js.rindex("</script>")]


def code_lines():
    return [ln.strip() for ln in script().splitlines() if ln.strip() and not ln.strip().startswith("//")]


# -- before the first paint --------------------------------------------------------------

def test_the_bar_class_is_set_before_first_paint_and_only_by_view_bar():
    head = page()[:page().index("<style>")]
    assert '<script id="framed">' in head
    m = re.search(r"if \((/.+?/)\.test\(location\.search\)\) document\.documentElement\.classList\.add\(\"bar\"\);", head)
    assert m, "the framed script adds class bar from the query"
    rx = re.compile(m.group(1).strip("/").replace("\\?", r"\?"))
    for q, want in [("?view=bar", True), ("?a=1&view=bar", True), ("?view=bar&x=2", True), ("", False),
                    ("?view=full", False), ("?view=barn", False), ("?preview=bar", False), ("?xview=bar", False)]:
        assert bool(rx.search(q)) is want, q


def test_the_main_script_is_still_the_first_script_with_no_id():
    """tests/test_talk_page_pair.py reads the page's script as the first <script> with no id."""
    assert page().index("<script>") > page().index('<script id="framed">')
    assert page().count("<script>") == 1


def test_with_no_query_the_row_and_close_are_not_drawn():
    css = page()[page().index("<style>"):page().index("</style>")]
    assert ".barrow, .shut { display:none }" in css
    assert ".bar .barrow { display:flex;" in css                       # only under class bar
    assert ".shut:not([hidden]) { display:inline-flex }" in css
    assert '<button class="shut" id="shut" type="button" hidden' in page()
    assert "shut.hidden = !guest;" in script()
    assert 'const guest = root.classList.contains("bar");' in script()


def test_the_bar_view_hides_everything_but_the_row():
    css = page()[page().index("<style>"):page().index("</style>")]
    assert ".bar header, .bar main, .bar .jump, .bar .pairing { display:none }" in css


def test_close_is_not_a_filter_chip():
    """The chips row filters on .chip: Close must not be one, or a tap would filter to nobody."""
    m = re.search(r'<button class="([^"]*)" id="shut"', page())
    assert m and "chip" not in m.group(1).split()


# -- what crosses the frame ---------------------------------------------------------------

def test_only_open_and_close_are_posted_and_they_carry_no_words():
    posts = [ln for ln in code_lines() if "postMessage(" in ln]
    assert len(posts) == 2
    sent = sorted(re.findall(r"host\.postMessage\((\{[^}]*\}), \"\*\"\)", " ".join(posts)))
    assert sent == ['{talk: "close"}', '{talk: "open"}']


def test_only_the_parent_is_listened_to_and_first():
    js = script()
    i = js.index('addEventListener("message", e => {')
    body = js[i:js.index("});", i)]
    lines = [ln.strip() for ln in body.splitlines()[1:] if ln.strip()]
    assert lines[0] == "if (!host || e.source !== host) return;"
    assert lines[1] == 'const d = e.data; if (!d || typeof d !== "object" || d.talk !== "view") return;'
    assert "innerHTML" not in body and "eval" not in body and "location" not in body
    assert js.count('addEventListener("message"') == 1


def test_a_colour_from_the_host_must_be_a_hex_colour():
    m = re.search(r"const HEX = /(.+?)/i;", script())
    assert m
    rx = re.compile(m.group(1), re.I)
    for good in ("#161b22", "#FFF", "#e6edf3cc", "#abcd"):
        assert rx.match(good), good
    for bad in ("red", "#12", "#12345", "#1234567", "#gggggg", "#161b22;background:url(x)", "url(x)",
                "var(--x)", " #161b22", "#161b22 "):
        assert not rx.match(bad), bad
    assert 'for (const k of ["bg", "fg", "muted"])' in script()


# -- behaviour, under node with a fake DOM (skipped without node) ---------------------------

HARNESS = r"""
const vm = require("vm");
const [script, scenario] = [process.argv[2], JSON.parse(process.argv[3])];
const out = {posted: [], scrolled: 0};
const els = {};
function classes(init) {
  const s = new Set(init || []);
  return {add(...c) { c.forEach(x => s.add(x)); }, remove(...c) { c.forEach(x => s.delete(x)); },
          toggle(c, on) { const want = on === undefined ? !s.has(c) : !!on; want ? s.add(c) : s.delete(c); return want; },
          contains(c) { return s.has(c); }, list() { return [...s].sort(); }};
}
function el(id) {
  if (!els[id]) {
    const kids = {};
    els[id] = {id, hidden: id === "pairing" || id === "pair-why", textContent: "", value: "", innerHTML: "", dataset: {},
      props: {}, href: "", classList: classes(), listeners: {},
      style: {color: "", setProperty(k, v) { els[id].props[k] = v; }},
      addEventListener(t, f) { this.listeners[t] = f; }, removeAttribute() {}, appendChild() {},
      querySelector(sel) { return kids[sel] || (kids[sel] = el(id + " " + sel)); }, querySelectorAll() { return []; }};
  }
  return els[id];
}
const html = el("html");
(scenario.classes || []).forEach(c => html.classList.add(c));
const url = new URL(scenario.url);
const location = {href: url.href, pathname: url.pathname, search: url.search, hash: url.hash, hostname: url.hostname, port: url.port,
  replace() {}};
class EventSource { constructor(u) { this.url = u; this.readyState = 0; } addEventListener() {} close() {} }
EventSource.CLOSED = 2;
const win = {};
const parent = scenario.framed ? {postMessage(m, o) { out.posted.push([m, o]); }} : null;
const ctx = {
  document: {getElementById: el, documentElement: html, querySelector(sel) { return el("doc " + sel); }, querySelectorAll() { return []; },
             createElement() { return el("x" + Math.random()); }, body: {scrollHeight: 0}},
  location, history: {replaceState() {}}, fetch() { return Promise.resolve({status: 204}); }, EventSource,
  localStorage: {getItem() { return null; }, setItem() {}},
  setTimeout() { return 1; }, setInterval() { return 1; },
  addEventListener(t, f) { win[t] = f; }, scrollTo() { out.scrolled++; }, innerHeight: 0, scrollY: 0, console, URL, Promise, JSON,
};
ctx.window = ctx; ctx.self = ctx; ctx.top = scenario.framed ? {} : ctx; ctx.parent = scenario.framed ? parent : ctx;
vm.createContext(ctx);
vm.runInContext(script, ctx);
const snap = () => ({bar: html.classList.contains("bar"), posted: out.posted.length});
out.steps = [];
for (const step of scenario.steps || []) {
  if (step === "tap") el("bar").listeners.click({});
  if (step === "close") el("shut").listeners.click({});
  if (step === "esc") win.keydown({key: "Escape"});
  if (step === "key") win.keydown({key: "a"});
  if (step.message) win.message({source: step.from === "stranger" ? {} : parent, data: step.message});
  out.steps.push(snap());
}
out.bar = html.classList.contains("bar"); out.props = html.props; out.shut_hidden = el("shut").hidden;
out.who = el("bar").querySelector(".bwho").textContent;
console.log(JSON.stringify(out));
"""


@pytest.fixture
def run(tmp_path):
    node = shutil.which("node")
    if not node:
        pytest.skip("no node on PATH: the static tests above cover the page")
    (tmp_path / "harness.js").write_text(HARNESS)

    def go(url="http://127.0.0.1:8781/", classes=(), framed=True, steps=()):
        out = subprocess.run([node, str(tmp_path / "harness.js"), script(),
                              json.dumps({"url": url, "classes": list(classes), "framed": framed, "steps": list(steps)})],
                             capture_output=True, text=True, timeout=60)
        assert out.returncode == 0, out.stderr[-2000:]
        return json.loads(out.stdout)
    return go


BAR = dict(url="http://127.0.0.1:8781/?view=bar", classes=["framed", "bar"])


def test_a_tap_opens_the_full_view_and_tells_the_host(run):
    res = run(**BAR, steps=["tap"])
    assert res["bar"] is False
    assert res["posted"] == [[{"talk": "open"}, "*"]]
    assert res["shut_hidden"] is False                 # Close shows on a page opened as a bar


def test_close_and_esc_go_back_to_the_row_and_tell_the_host_once(run):
    for back in ("close", "esc"):
        res = run(**BAR, steps=["tap", back, back])
        assert res["bar"] is True
        assert res["posted"] == [[{"talk": "open"}, "*"], [{"talk": "close"}, "*"]], back


def test_esc_on_the_row_and_another_key_on_the_full_view_do_nothing(run):
    res = run(**BAR, steps=["esc", "tap", "key"])
    assert [s["posted"] for s in res["steps"]] == [0, 1, 1]
    assert res["bar"] is False


def test_the_host_sets_the_view_and_the_colours(run):
    res = run(**BAR, steps=[{"message": {"talk": "view", "view": "full", "bg": "#161b22", "fg": "#e6edf3", "muted": "#8b949e"}}])
    assert res["bar"] is False
    assert res["props"] == {"--bbg": "#161b22", "--bfg": "#e6edf3", "--bmuted": "#8b949e"}
    assert res["posted"] == []                         # the host said it: nothing is said back
    res = run(**BAR, steps=["tap", {"message": {"talk": "view", "view": "bar"}}])
    assert res["bar"] is True and len(res["posted"]) == 1


def test_a_bad_colour_and_a_bad_view_change_nothing(run):
    res = run(**BAR, steps=[{"message": {"talk": "view", "view": "wide", "bg": "red", "fg": "#12", "muted": 7,
                                         "line": "#30363d", "html": "<b>x</b>"}}])
    assert res["bar"] is True and res["props"] == {}


def test_a_stranger_and_another_kind_of_message_are_ignored(run):
    res = run(**BAR, steps=[{"message": {"talk": "view", "view": "full", "bg": "#161b22"}, "from": "stranger"},
                            {"message": {"talk": "open"}}, {"message": "view"}, {"message": None}])
    assert res["bar"] is True and res["props"] == {} and res["posted"] == []


def test_standalone_with_no_query_is_untouched(run):
    """No frame, no ?view=bar: Close stays hidden, Esc does nothing, a message does nothing."""
    res = run(url="http://127.0.0.1:8781/", classes=[], framed=False,
              steps=["esc", {"message": {"talk": "view", "view": "bar", "bg": "#161b22"}}])
    assert res["bar"] is False and res["shut_hidden"] is True
    assert res["props"] == {} and res["posted"] == []


def test_the_row_opened_top_level_has_no_host_to_tell(run):
    """?view=bar opened as a page of its own: the tap still opens the full view, and nothing is posted."""
    res = run(url="http://127.0.0.1:8781/?view=bar", classes=["bar"], framed=False, steps=["tap", "esc"])
    assert res["bar"] is True and res["posted"] == []


def test_the_row_says_talk_before_any_line(run):
    res = run(**BAR, steps=[{"message": {"talk": "view", "view": "bar"}}])
    assert res["who"] == "Talk"
