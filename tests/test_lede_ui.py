"""Lede story UI in a real browser (marker ui). Live flow = real FastAPI server + FakeStory source; demo flow = ?mock=1.
No external network: every request must be same-origin. Screenshots land in .shots/ (git-ignored)."""
import re
import socket
import threading
import time
from pathlib import Path

import pandas as pd
import pytest
import uvicorn

pw = pytest.importorskip("playwright.sync_api")
pytestmark = pytest.mark.ui
SHOTS = Path(__file__).resolve().parent.parent / ".shots"
FORBIDDEN = re.compile(r"\b(undefined|null|NaN|\[object|low_confidence|gdelt_observed|ConfirmRequired|BudgetError|mock|sample|TODO|Lorem|traceback)\b", re.I)
NAMES_JS = """() => {
  const sel = 'button, a[href], input:not([type=hidden]), select, textarea, summary, [role=button], [role=tab], [role=radio], [role=option], [role=combobox]';
  const bad = [];
  document.querySelectorAll(sel).forEach(el => {
    if (el.closest('[hidden]') || el.getAttribute('aria-hidden') === 'true' || el.closest('[aria-hidden=true]')) return;
    let n = el.getAttribute('aria-label') || '';
    const lb = el.getAttribute('aria-labelledby');
    if (!n && lb) n = lb.split(' ').map(i => (document.getElementById(i) || {}).textContent || '').join(' ');
    if (!n && el.labels && el.labels.length) n = Array.from(el.labels).map(l => l.textContent).join(' ');
    if (!n && el.closest('label')) n = el.closest('label').textContent;
    if (!n) n = el.textContent || el.getAttribute('title') || el.getAttribute('placeholder') || '';
    if (!n.trim()) bad.push(el.outerHTML.slice(0, 90));
  });
  return bad;
}"""


def _serve(source, store):
    from src.server import create_app
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
    srv = uvicorn.Server(uvicorn.Config(create_app(store, source), port=port, log_level="error"))
    threading.Thread(target=srv.run, daemon=True).start()
    while not srv.started:
        time.sleep(0.05)
    return srv, f"http://127.0.0.1:{port}"


def _store():
    from src.store import Store
    st = Store()
    st.put_theme_day(pd.DataFrame({"day": pd.to_datetime(["2026-12-01"] * 3, utc=True),
                                   "theme": ["ECON_INFLATION", "ECON_BANKRUPTCY", "WB_696_PUBLIC_SECTOR"], "n": [900, 500, 100]}))
    return st


def _fake(**kw):
    from tests.test_story_jobs import FakeStory

    class UIStory(FakeStory):
        def estimate_cluster(self, query, span, tier):
            b = int((172e6 if tier == "tone" else 1031e6) * (span.end - span.start).days / 2)
            return {"cluster_bytes": b, "total_bytes": b, "new_days": 3, "cached_days": 0, "needs_confirm": False, "tier": tier}
    return UIStory(**kw)


@pytest.fixture(scope="module")
def base():
    srv, url = _serve(_fake(), _store())
    yield url
    srv.should_exit = True


@pytest.fixture(scope="module")
def base_confirm():
    srv, url = _serve(_fake(needs_confirm=True), _store())
    yield url
    srv.should_exit = True


@pytest.fixture(scope="module")
def browser():
    with pw.sync_playwright() as p:
        b = p.chromium.launch()
        yield b
        b.close()


def new_page(browser, base, width=1440, **kw):
    ctx = browser.new_context(viewport={"width": width, "height": 900}, **kw)
    page = ctx.new_page()
    page.errors, page.reqs = [], []
    page.on("console", lambda m: m.type in ("error", "warning") and page.errors.append(m.text))
    page.on("pageerror", lambda e: page.errors.append(str(e)))
    page.on("request", lambda r: page.reqs.append(r.url))
    page.base = base
    return page


def clean(page):
    txt = page.inner_text("body")
    m = FORBIDDEN.search(txt)
    assert not m, f"forbidden word {m.group(0)!r} in: {txt[max(0, m.start() - 60):m.end() + 60]!r}"
    assert page.evaluate(NAMES_JS) == []
    assert page.evaluate("document.documentElement.scrollWidth - innerWidth") <= 0
    assert all(u.startswith(page.base) or u.startswith("data:") for u in page.reqs), [u for u in page.reqs if not u.startswith(page.base)]
    assert not page.errors, page.errors


def shot(page, name):
    SHOTS.mkdir(parents=True, exist_ok=True)
    w = page.viewport_size["width"]
    page.screenshot(path=str(SHOTS / f"ui-{name}-{w}.png"), full_page=True)


def story_ready(page):
    page.wait_for_selector("article.story h1", timeout=20000)
    page.wait_for_selector("#cchart svg", state="attached")


def test_search_dropdown_and_keyboard(browser, base):
    page = new_page(browser, base)
    page.goto(base + "/")
    page.focus("#q")
    n0 = len(page.reqs)
    page.wait_for_timeout(400)
    assert not any("/suggest" in u for u in page.reqs[n0:]), "no request for an empty bar"
    page.keyboard.type("inflation")
    page.wait_for_selector("#sugg:not([hidden])")
    txt = page.inner_text("#sugg")
    assert "Search articles about:" in txt and "whole word" in txt and "Economic inflation" in txt and "Tip" in txt
    assert page.get_attribute("#q", "aria-expanded") == "true" and page.get_attribute("#sugg", "role") == "listbox"
    page.keyboard.press("ArrowDown")
    assert page.get_attribute("#sg0", "aria-selected") == "true"
    page.keyboard.press("ArrowDown")
    assert page.get_attribute("#q", "aria-activedescendant") == "sg1" and page.get_attribute("#sg1", "aria-selected") == "true"
    page.wait_for_timeout(300)
    shot(page, "landing-dropdown")
    page.keyboard.press("Escape")
    assert page.is_hidden("#sugg")
    page.fill("#q", '"blue wave" OR red')
    page.wait_for_selector("#sugg:not([hidden])")
    assert "any of these" in page.inner_text("#sg0") and "blue wave" in page.inner_text("#sg0") and " or " in page.inner_text("#sg0")
    page.fill("#q", "blue wave")
    page.wait_for_function("document.querySelector('#sugg').innerText.includes('words in order')")
    page.fill("#q", "")
    page.wait_for_timeout(300)
    assert page.is_hidden("#sugg")
    assert not page.errors, page.errors
    # theme option via keyboard starts the search for that theme
    page.fill("#q", "inflation")
    page.wait_for_selector("#sg1")
    page.keyboard.press("ArrowDown"); page.keyboard.press("ArrowDown"); page.keyboard.press("Enter")
    page.wait_for_selector("text=Ready to search for")
    assert "theme:ECON_INFLATION" in page.inner_text("h1")


def test_options_defaults_and_presets(browser, base):
    page = new_page(browser, base)
    page.goto(base + "/")
    assert page.is_hidden("#opts") and page.get_attribute("#optb", "aria-expanded") == "false"
    page.click("#optb")
    assert page.is_visible("#opts")
    yest = (pd.Timestamp.now(tz="UTC") - pd.Timedelta(days=1)).strftime("%Y-%m-%d")
    assert page.input_value("#da") == yest and page.input_value("#dn") == "60" and page.input_value("#dm") == "end"
    page.click("[data-d='30']")
    assert page.input_value("#dn") == "30" and page.get_attribute("[data-d='30']", "aria-pressed") == "true"
    page.select_option("#dm", "start"); page.fill("#da", "2026-10-01"); page.fill("#dn", "10"); page.dispatch_event("#dn", "input")
    assert "Oct 1" in page.inner_text("#rng").replace("\xa0", " ") and "Oct 10" in page.inner_text("#rng").replace("\xa0", " ")
    page.select_option("#dm", "mid"); page.fill("#da", "2026-10-10"); page.fill("#dn", "11"); page.dispatch_event("#dn", "input")
    assert "Oct 5" in page.inner_text("#rng").replace("\xa0", " ") and "Oct 15" in page.inner_text("#rng").replace("\xa0", " ")
    clean(page)


def test_live_end_to_end(browser, base):
    """search -> estimate preview -> run -> loading -> story, through the real server and FakeStory source; then colour toggle."""
    page = new_page(browser, base)
    page.goto(base + "/")
    page.click("#optb")
    page.fill("#t", "NVDA")
    page.select_option("#dm", "end"); page.fill("#da", "2026-11-29"); page.fill("#dn", "60"); page.dispatch_event("#dn", "input")
    page.fill("#q", "nvidia")
    page.keyboard.press("Enter")
    page.wait_for_selector("#run")
    assert "0.60 GB" in page.inner_text("main") and page.inner_text("#run") == "Run search"
    shot(page, "preview"); clean(page)
    page.click("#run")
    page.wait_for_selector("#steps li")
    shot(page, "loading")
    story_ready(page)
    assert "Nvidia" in page.inner_text("article h1")
    page.click("#ptab-src")
    assert page.is_visible("#nchart svg") and page.locator(".nd").count() >= 3  # network from the live event
    assert "Not enough coverage" not in page.inner_text("main")
    assert any("/jobs/" in u and "/events" in u for u in page.reqs)
    # replay is smooth: scrub moves the cursor and the readout
    page.evaluate("document.querySelector('#nplay').click()")
    page.wait_for_timeout(500)
    page.evaluate("document.querySelector('#nplay').click()")
    # colour by
    assert page.get_attribute("[data-m=role]", "aria-checked") == "true"
    page.click("[data-m=tone]")
    page.wait_for_selector("text=Tone needs one extra look")
    page.wait_for_selector("[data-load=tone]:not([disabled])")
    assert "GB" in page.inner_text("[data-load=tone]")
    page.click("[data-m=role]")
    assert page.is_visible(".legend")
    clean(page)
    shot(page, "story");
    page.locator("#net").scroll_into_view_if_needed()
    page.locator("#net").screenshot(path=str(SHOTS / "ui-network-role-1440.png"))


def test_confirm_path(browser, base_confirm):
    page = new_page(browser, base_confirm)
    page.goto(base_confirm + "/")
    page.fill("#q", "big story"); page.keyboard.press("Enter")
    page.wait_for_selector("#run")
    assert "Confirm and run" in page.inner_text("#run") and "needs your confirmation" in page.inner_text("main")
    clean(page)
    page.click("#run")
    story_ready(page)
    assert not page.errors, page.errors


def test_error_state_live(browser, base):
    """server down mid-flow: friendly error with retry, no technical words."""
    page = new_page(browser, base)
    page.goto(base + "/")
    page.fill("#q", "nvidia"); page.keyboard.press("Enter")
    page.wait_for_selector("#run")
    page.route("**/stories", lambda r: r.abort())
    page.click("#run")
    page.wait_for_selector("#retry")
    assert "could not reach the server" in page.inner_text("h1").lower() and page.is_visible("#edit")
    page.errors[:] = [e for e in page.errors if "Failed to load resource" not in e and "ERR_FAILED" not in e]
    page.reqs[:] = [u for u in page.reqs if u.startswith(base)]
    clean(page)


def test_404_page(browser, base):
    page = new_page(browser, base)
    r = page.goto(base + "/no-such-page")
    assert r.status == 404 and "does not exist" in page.inner_text("h1")


def test_demo_states_clean_and_overflow(browser, base):
    for width in (1440, 390):
        for st in ("landing", "preview", "loading", "error", "empty", "story", "topic"):
            page = new_page(browser, base, width)
            page.goto(f"{base}/?mock=1&state={st}" if st != "landing" else f"{base}/?mock=1")
            page.wait_for_timeout(900 if st != "story" else 400)
            if st in ("story", "topic"):
                story_ready(page)
            if st == "preview":
                page.wait_for_selector("#run")
            assert "Demo data" in page.inner_text(".mast")
            # the word "demo" is allowed only as the single polite badge
            txt = page.inner_text("body").replace("Demo data", "")
            assert not FORBIDDEN.search(txt) and not re.search(r"\bdemo\b", txt, re.I), (st, width)
            assert page.evaluate(NAMES_JS) == [] and page.evaluate("document.documentElement.scrollWidth - innerWidth") <= 0, (st, width)
            assert all(u.startswith(base) for u in page.reqs) and not page.errors, (st, width, page.errors)
            if st in ("landing", "preview", "loading", "error", "empty", "story"):
                shot(page, st if st != "landing" else "landing")
            page.context.close()


def test_demo_flow_estimate_error_and_empty(browser, base):
    page = new_page(browser, base)
    page.goto(base + "/?mock=1")
    page.fill("#q", "huge thing"); page.keyboard.press("Enter")
    page.wait_for_selector("#run")
    assert "Confirm and run" in page.inner_text("#run") and "9.00 GB" in page.inner_text("main")
    page.click("#cancel")
    page.fill("#q", "boom"); page.keyboard.press("Enter")
    page.wait_for_selector("#run"); page.click("#run")
    page.wait_for_selector("#retry")
    assert "free allowance" in page.inner_text("h1")
    page.click("#edit")
    page.fill("#q", "qwxzv"); page.keyboard.press("Enter")
    page.wait_for_selector("#run"); page.click("#run")
    page.wait_for_selector("text=Nothing found for")
    clean_txt = page.inner_text("body")
    assert not FORBIDDEN.search(clean_txt.replace("Demo data", ""))


def test_colour_tone_angles(browser, base):
    for width in (1440, 390):
        page = new_page(browser, base, width)
        page.goto(base + "/?mock=1&state=story")
        page.wait_for_selector("#ptab-src"); page.click("#ptab-src")
        story_ready(page)
        page.locator("#net").scroll_into_view_if_needed()
        page.evaluate("document.querySelector('#nplay').click()")  # pause any autoplay
        page.fill("#nrange", "40") if False else page.evaluate("var r=document.getElementById('nrange');r.value=24;r.dispatchEvent(new Event('input'))")
        # role colours are free and visible
        keys = page.eval_on_selector_all(".nd.on", "els => els.map(e => e.dataset.c)")
        assert keys and set(keys) <= {"breaker", "fast", "late", "oneoff", "none"} and len(set(keys)) > 1
        page.locator("#net").screenshot(path=str(SHOTS / f"ui-network-role-{width}.png"))
        # tone: cost shown first, nothing requested until the click
        n0 = len(page.reqs)
        page.click("[data-m=tone]")
        page.wait_for_selector("[data-load=tone]:not([disabled])")
        assert "0.17 GB" in page.inner_text("[data-load=tone]") and "Load tone for 3 days" in page.inner_text("[data-load=tone]")
        page.locator("#net").screenshot(path=str(SHOTS / f"ui-network-tone-prompt-{width}.png"))
        page.click("[data-load=tone]")
        page.wait_for_selector(".legend :text('Negative')")
        keys = page.eval_on_selector_all(".nd.on", "els => els.map(e => e.dataset.c)")
        assert {"negative", "positive"} & set(keys)
        assert "negative" in page.inner_text("#colorctl").lower() and "positive" in page.inner_text("#colorctl").lower()
        page.locator("#net").screenshot(path=str(SHOTS / f"ui-network-tone-{width}.png"))
        # angles: shows the cost before anything loads
        page.click("#tab-angles")
        page.wait_for_selector("[data-load=angles]:not([disabled])")
        assert "1.03 GB" in page.inner_text("[data-load=angles]") and page.locator("#angchart svg").count() == 0
        assert "At most 7 days" in page.inner_text("#angbox") and page.locator("#cdays option").count() == 7
        page.select_option("#cdays", "7")
        page.wait_for_function("document.querySelector('[data-load=angles]').innerText.includes('2.41 GB')")
        page.select_option("#cdays", "3")
        page.wait_for_function("document.querySelector('[data-load=angles]').innerText.includes('1.03 GB')")
        page.locator("#pane-angles").screenshot(path=str(SHOTS / f"ui-angles-prompt-{width}.png"))
        page.click("[data-load=angles]")
        page.wait_for_selector("#angchart svg")
        assert page.locator(".comms li").count() == 2 and "Public sector" in page.inner_text(".comms")
        page.locator("#pane-angles").screenshot(path=str(SHOTS / f"ui-angles-{width}.png"))
        assert page.evaluate(NAMES_JS) == [] and not page.errors, page.errors
        assert page.evaluate("document.documentElement.scrollWidth - innerWidth") <= 0
        page.context.close()


def test_reduced_motion(browser, base):
    page = new_page(browser, base, reduced_motion="reduce")
    page.goto(base + "/?mock=1&state=story")
    page.wait_for_selector("#ptab-src"); page.click("#ptab-src")
    story_ready(page)
    # no autoplay: the replay sits at its resting hour and does not move
    h0 = page.input_value("#nrange"); page.wait_for_timeout(700)
    assert page.input_value("#nrange") == h0
    assert page.evaluate("getComputedStyle(document.querySelector('.nd .dot')).transitionDuration") in ("0s", "0.0s")
    page.goto(base + "/?mock=1&state=loading")
    page.wait_for_selector("#steps li")
    assert page.evaluate("getComputedStyle(document.querySelector('#pb')).transitionDuration") in ("0s", "0.0s")
    assert not page.errors, page.errors


def test_replay_interpolates(browser, base):
    """Playback advances continuously (many frames between whole hours), not in whole-hour jumps."""
    page = new_page(browser, base)
    page.goto(base + "/?mock=1&state=story&hour=0")
    page.wait_for_selector("#ptab-src"); page.click("#ptab-src")
    story_ready(page)
    page.select_option("#nview", "time")  # the timeline layout has the moving cursor
    page.evaluate("document.querySelector('#nplay').click()")
    xs = []
    for _ in range(12):
        xs.append(page.evaluate("document.querySelector('#ncur').style.transform"))
        page.wait_for_timeout(40)
    page.evaluate("document.querySelector('#nplay').click()")
    assert len(set(xs)) >= 6, xs


def test_demo_server_labels_itself(browser, base):
    """The server is in demo mode (FakeStory.mode == 'demo'): the page must say the data is not real."""
    page = new_page(browser, base)
    page.goto(base + "/")
    page.wait_for_selector("#demo:not([hidden])", timeout=5000)
    assert "Demo data" in page.inner_text("#demo")


def test_quoted_search_gets_no_doubled_quotes(browser, base):
    """A search that already has quotes must not be wrapped in a second pair in the headings."""
    page = new_page(browser, base)
    page.goto(base + "/")
    page.fill("#q", '"blue wave"')
    page.keyboard.press("Escape")
    page.keyboard.press("Enter")
    page.wait_for_selector("#run")
    h = page.inner_text("h1")
    assert '"blue wave"' in h and "“\"" not in h and "\"”" not in h, h
