# Manual UI checklist (no headless browser available; reducer covered by `node --test tests/ui/reducer.test.js`)

Serve: `python -m http.server -d site 8000`, open `http://localhost:8000/?mock=1` (no backend) or the real server.

- S1-60: 11 nodes (+X1 excluded; the test plan text says 12 but lists 11 + X1) appear progressively (A1-A4, B1-B4, N1, N2, L1), X1 listed under "excluded", edges drawn, progress bar reaches 100% within 10 s.
- S1-61: click a node -> SVG coverage chart + spike dates; DevTools Network shows no request to any gdelt host.
- S1-62: DevTools Console has no errors; set Network to Offline and reload `?mock=1` -> still works (no CDN).
- Two colours (communities); node size varies with volume; edge width varies with weight.
- S2-24/25 UI: "Data quality" panel (collapsible, side bar): eligible + excluded = discovered, excluded reasons, unmapped share (BigQuery only); older jobs show "(no quality data)". "Export CSV (series|edges)" and "Export PNG" buttons download. `node --test tests/ui/quality.test.js`.
