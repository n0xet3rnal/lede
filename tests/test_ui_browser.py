"""S1-60..62: real-browser smoke against the server with FakeSource. Run: pytest -m ui"""
import socket
import threading
import time

import pytest
import uvicorn

pw = pytest.importorskip("playwright.sync_api")
pytestmark = pytest.mark.ui


@pytest.fixture(scope="module")
def base():
    from src.fake import FakeSource
    from src.server import create_app
    from src.store import Store
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
    srv = uvicorn.Server(uvicorn.Config(create_app(FakeSource(), Store()), port=port, log_level="error"))
    threading.Thread(target=srv.run, daemon=True).start()
    while not srv.started:
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}"
    srv.should_exit = True


def test_s1_60_62(base):
    """S1-60 progressive nodes+edges+progress, S1-61 click -> chart w/o external requests, S1-62 no console errors, no external URLs"""
    with pw.sync_playwright() as p:
        b = p.chromium.launch()
        page = b.new_page()
        errors, urls = [], []
        page.on("console", lambda m: m.type == "error" and errors.append(m.text))
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("request", lambda r: urls.append(r.url))
        page.goto(base + "/countries/")
        page.fill("#q", "climate change")
        page.fill("#start", "2021-01-01"); page.fill("#end", "2023-12-31")
        page.click("#go")
        page.wait_for_function("__cy.nodes().length === 11", timeout=10000)
        page.wait_for_function("document.getElementById('status').textContent.toLowerCase().includes('done')", timeout=10000)
        assert page.evaluate("__cy.edges().length") > 5
        assert "X1" in page.inner_text("#excluded")
        before = len(urls)
        page.evaluate("__cy.getElementById('A1').emit('tap')")
        page.wait_for_selector("#detail svg, #detail canvas", timeout=5000)
        assert all(u.startswith(base) for u in urls), [u for u in urls if not u.startswith(base)]
        assert any("/country/A1" in u for u in urls[before:])
        assert not errors, errors
        b.close()


def test_s2_60_slider_and_breadth(base):
    """S2-60 (part): time slider appears; moving it changes the view and back to 0 restores the full-span edges;
    breadth strip drawn, 'provisional' badge hidden at done; no console errors."""
    with pw.sync_playwright() as p:
        b = p.chromium.launch()
        page = b.new_page()
        errors = []
        page.on("console", lambda m: m.type == "error" and errors.append(m.text))
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(base + "/countries/")
        page.fill("#q", "climate change")
        page.fill("#start", "2021-01-01"); page.fill("#end", "2023-12-31")
        page.click("#go")
        page.wait_for_function("document.getElementById('status').textContent.toLowerCase().includes('done')", timeout=15000)
        page.wait_for_selector("#wslider")
        assert int(page.get_attribute("#wslider", "max")) == 70
        full = page.evaluate("__cy.edges().not('.lead').length")
        page.evaluate("var s=document.getElementById('wslider');s.value=30;s.dispatchEvent(new Event('input'))")
        assert " .. " in page.inner_text("#wlabel")
        assert page.evaluate("__cy.nodes().length") == 11
        page.evaluate("var s=document.getElementById('wslider');s.value=0;s.dispatchEvent(new Event('input'))")
        assert page.evaluate("__cy.edges().not('.lead').length") == full
        assert page.is_hidden("#bbadge") and page.inner_html("#breadth").count("<svg") == 1
        assert not errors, errors
        b.close()
