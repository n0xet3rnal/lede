"""POLISH UI checks (marker ui): plurals, capitalised backend notes, no label collisions on the attention curve."""
import json
import re
from pathlib import Path

import pandas as pd
import pytest

from tests.test_lede_ui import base, browser, new_page, story_ready  # noqa: F401  (fixtures)

pytestmark = pytest.mark.ui
SAMPLE_JS = Path(__file__).resolve().parent.parent / "site" / "sample.js"


def _events():
    t = SAMPLE_JS.read_text()
    return json.loads(t[t.index("=") + 1:].rstrip().rstrip(";"))


def _low(s):
    return s[0].lower() + s[1:]


def _serve_sample(page, ev):
    page.route("**/sample.js", lambda r: r.fulfill(body="window.SAMPLE = " + json.dumps(ev) + ";", content_type="application/javascript"))


@pytest.mark.parametrize("k", [1, 2])
def test_polish_plurals_and_capitalised_notes(browser, base, k):  # noqa: F811
    """POLISH-5/6: counters read '1 day'/'2 days', '1 site', '1 surge', '1 article'; stored lowercase notes are capitalised at render."""
    ev = _events()
    for e in ev:
        p = e["payload"]
        if e["type"] == "lifecycle":
            p.update(half_life_days=k, time_to_peak_days=k)
        if e["type"] == "sources":
            p["n_domains"] = k
            p["timing_note"] = _low(p["timing_note"])
            for b in p["breakers"]:
                b["articles"], b["bursts"] = k, k
        if e["type"] == "network":
            p["timing_note"] = _low(p["timing_note"])
        if e["type"] == "market":
            p["verdict"] = _low(p["verdict"])
    page = new_page(browser, base)
    _serve_sample(page, ev)
    page.goto(f"{base}/?mock=1&state=story")
    story_ready(page)
    txt = ""
    for tab in ("curve", "src", "mkt"):  # every tab text
        page.click(f"#ptab-{tab}"); txt += " " + page.inner_text("body")
    txt = txt.replace("\xa0", " ")
    assert not re.search(r"\b1 (days|sites|surges|articles|groups)\b", txt), re.findall(r"\b1 \w+", txt)
    d, s, a, g = ("day", "site", "article", "surge") if k == 1 else ("days", "sites", "articles", "surges")
    assert f"{k} {d}" in txt and f"{k} {s}" in txt and f"{k} {a}, {k} {g}" in txt
    assert "Order is as seen" in txt and "order is as seen" not in txt
    assert not re.search(r"(^|\n)[a-z]", page.inner_text(".verdict").split("\n")[0]), page.inner_text(".verdict")
    assert page.evaluate("[Lede.pl(1,'day'), Lede.pl(2,'day'), Lede.pl(1,'one-off','one-offs'), Lede.pl(0,'site')]").__class__([x.replace("\xa0", " ") for x in page.evaluate("[Lede.pl(1,'day'), Lede.pl(2,'day'), Lede.pl(1,'one-off','one-offs'), Lede.pl(0,'site')]")]) == ["1 day", "2 days", "1 one-off", "0 sites"]


@pytest.mark.parametrize("gap", [0, 1, 2])
def test_polish_attention_labels_do_not_collide(browser, base, gap):  # noqa: F811
    """POLISH-4: onset 0/1/2 days before the peak: no overlapping text on the attention curve at 1440 and 390; close ones merge into one label."""
    ev = _events()
    for e in ev:
        if e["type"] == "lifecycle":
            p = e["payload"]
            p.update(onset=(pd.Timestamp(p["peak"]) - pd.Timedelta(days=gap)).strftime("%Y-%m-%d"), time_to_peak_days=gap)
    for w in (1440, 390):
        page = new_page(browser, base, w)
        _serve_sample(page, ev)
        page.goto(f"{base}/?mock=1&state=story")
        story_ready(page)
        txt = page.inner_text("#cchart").replace("\xa0", " ")
        assert "Onset," not in txt
        if gap:
            assert "Starts Oct 2" in txt and "peaks Oct 22" in txt
        boxes = page.evaluate("""() => Array.from(document.querySelectorAll('#cchart svg text:not(.halo)')).filter(t => t.textContent.trim()).map(t => { const b = t.getBoundingClientRect(); return [t.textContent, b.left, b.top, b.right, b.bottom]; })""")
        for i, a in enumerate(boxes):
            for b in boxes[i + 1:]:
                assert a[3] <= b[1] + 1 or b[3] <= a[1] + 1 or a[4] <= b[2] + 4 or b[4] <= a[2] + 4, (w, a, b)  # line boxes are taller than glyphs
        page.context.close()
