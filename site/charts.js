/* Lede charts: hand-written SVG, no libraries. Shared helpers + curve, breadth, market and sources views.
   Every function tolerates null/absent contract fields (band null at series start, no peak, empty breakers...). */
(function () {
  "use strict";
  const L = (window.Lede = window.Lede || {});
  const $ = (s, r) => (r || document).querySelector(s);
  const MON = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  const fd = (iso, y) => { if (!iso) return ""; const a = String(iso).slice(0, 10).split("-"); return MON[a[1] - 1] + "\u00a0" + (+a[2]) + (y ? ", " + a[0] : ""); };
  const esc = (s) => String(s == null ? "" : s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  const cap = (s) => String(s || "").charAt(0).toUpperCase() + String(s || "").slice(1);
  const nice = (x) => { const p = Math.pow(10, Math.floor(Math.log10(x))), f = x / p; return (f <= 1 ? 1 : f <= 2 ? 2 : f <= 5 ? 5 : 10) * p; };
  const f1 = (x) => (Math.round(x * 10) / 10).toString();
  const fin = (x) => typeof x === "number" && isFinite(x);
  const SVGNS = "http://www.w3.org/2000/svg";
  const GB = (b) => (b / 1e9).toFixed(b < 1e10 ? 2 : 0);
  const reduced = () => matchMedia("(prefers-reduced-motion: reduce)").matches;
  const pl = (n, one, many) => n.toLocaleString("en-US") + "\u00a0" + (n === 1 ? one : many || one + "s"); // "1 day", "2 days"
  Object.assign(L, { $, fd, esc, cap, nice, f1, fin, SVGNS, GB, reduced, MON, pl });

  /* ---------- plumbing ---------- */
  const reg = (L.reg = { redraws: [], linked: [], afterDraw: () => {}, onPick: null });
  L.resetCharts = () => { reg.redraws.length = 0; reg.linked.length = 0; reg.afterDraw = () => {}; reg.onPick = null; };
  const tip = () => $("#tip");
  function mount(el, draw) { const f = () => { el.innerHTML = draw(Math.max(280, el.clientWidth)); }; f(); reg.redraws.push([el, f]); }
  let lastW = innerWidth, rt;
  window.addEventListener("resize", () => {
    clearTimeout(rt);
    rt = setTimeout(() => { reg.redraws.forEach((r) => { if (r[0].isConnected) r[1](); }); reg.afterDraw(); lastW = innerWidth; }, 120);
  });
  const svgOf = (el) => el.querySelector("svg");
  const xOfIdx = (el, n, i) => 2 + (i * (svgOf(el).viewBox.baseVal.width - 8)) / (n - 1);
  function drawXH(i) {
    reg.linked.forEach((h) => {
      const svg = svgOf(h.el); if (!svg) return; let g = svg.querySelector(".xh");
      if (i == null) { if (g) g.remove(); return; }
      if (!g) { g = document.createElementNS(SVGNS, "line"); g.setAttribute("class", "xh"); g.setAttribute("stroke", "#121C26"); g.setAttribute("stroke-width", "1"); g.setAttribute("pointer-events", "none"); svg.appendChild(g); }
      const x = xOfIdx(h.el, h.n, i); g.setAttribute("x1", x); g.setAttribute("x2", x); g.setAttribute("y1", h.top); g.setAttribute("y2", h.bot(svg.viewBox.baseVal.height));
    });
  }
  function linkHover(el, n, text, top, bot) {
    reg.linked.push({ el, n, top, bot });
    const idxAt = (e) => { const svg = svgOf(el), r = svg.getBoundingClientRect(), px = ((e.clientX - r.left) * svg.viewBox.baseVal.width) / r.width; return Math.max(0, Math.min(n - 1, Math.round(((px - 2) * (n - 1)) / (svg.viewBox.baseVal.width - 8)))); };
    el.addEventListener("pointermove", (e) => {
      if (!svgOf(el)) return; const i = idxAt(e); drawXH(i); const t = tip(); if (!t) return;
      t.innerHTML = text(i); t.hidden = false;
      const tw = t.offsetWidth; t.style.left = Math.min(innerWidth - tw - 8, Math.max(8, e.clientX + 14)) + "px"; t.style.top = (e.clientY - 56) + "px";
    });
    el.addEventListener("pointerleave", () => { const t = tip(); if (t) t.hidden = true; drawXH(null); });
    el.addEventListener("click", (e) => { if (reg.onPick && svgOf(el)) reg.onPick(idxAt(e)); });
  }
  function monthTicks(dates, x, y) {
    let o = "";
    dates.forEach((d, i) => { if (d.slice(8, 10) === "01") o += `<line x1="${x(i)}" x2="${x(i)}" y1="${y}" y2="${y + 5}" stroke="#44515E"/><text x="${x(i) + 4}" y="${y + 17}">${fd(d)}</text>`; });
    return o;
  }
  function tableHTML(cols, rows, label) {
    return `<details class="tbl"><summary>${label || "Show the numbers"}</summary><div class="scr" tabindex="0" role="region" aria-label="${esc(label || "Data table")}"><table><thead><tr>${cols.map((c) => `<th scope="col">${c}</th>`).join("")}</tr></thead><tbody>${rows.map((r) => `<tr>${r.map((c) => `<td>${c}</td>`).join("")}</tr>`).join("")}</tbody></table></div></details>`;
  }
  const T = (xx, yy, txt, cls, anc) => `<text class="halo ${cls || ""}" x="${xx}" y="${yy}" ${anc ? `text-anchor="${anc}"` : ""}>${txt}</text><text class="${cls || ""}" x="${xx}" y="${yy}" ${anc ? `text-anchor="${anc}"` : ""}>${txt}</text>`;
  Object.assign(L, { mount, linkHover, svgOf, monthTicks, tableHTML, T, drawXH });

  /* ---------- attention curve ---------- */
  function curveSVG(W, E, topic) {
    const c = E.curve, Lf = E.life, n = c.dates.length, mob = W < 560, H = mob ? 330 : 400;
    const v = c.share.map((s) => (fin(s) ? s : 0) * 1e4);
    const band = c.band && c.band.lo && c.band.hi ? { lo: c.band.lo.map((s) => (fin(s) ? s * 1e4 : null)), hi: c.band.hi.map((s) => (fin(s) ? s * 1e4 : null)) } : null;
    const ml = 2, mr = 6, mt = 14, pb = H - 84, maxv = Math.max.apply(null, v.concat([1e-9]));
    const step = nice(maxv / 3), ymax = Math.ceil((maxv * 1.1) / step) * step;
    const x = (i) => ml + (i * (W - ml - mr)) / (n - 1), y = (val) => pb - (val / ymax) * (pb - mt);
    const idx = (d) => (d ? c.dates.indexOf(String(d).slice(0, 10)) : -1);
    let o = `<svg viewBox="0 0 ${W} ${H}" width="${W}" height="${H}" role="img" aria-label="${esc(Lf.summary || "Attention over time")}">`;
    for (let t = 0; t <= ymax + 1e-9; t += step) {
      o += `<line x1="0" x2="${W}" y1="${y(t)}" y2="${y(t)}" stroke="${t === 0 ? "#121C26" : "#CBD3D9"}"/>`;
      if (t > 0) o += `<text class="halo" x="${W}" y="${y(t) - 5}" text-anchor="end">${+t.toFixed(4)}</text><text x="${W}" y="${y(t) - 5}" text-anchor="end">${+t.toFixed(4)}</text>`;
    }
    let firstBand = -1;
    if (band) {
      let up = "", dn = [];
      for (let i = 0; i < n; i++) {
        if (band.lo[i] == null || band.hi[i] == null) continue;
        if (firstBand < 0) firstBand = i;
        const mid = (y(band.lo[i]) + y(band.hi[i])) / 2, hh = Math.max(2, (y(band.lo[i]) - y(band.hi[i])) / 2);
        up += (up ? "L" : "M") + x(i) + "," + (mid - hh); dn.unshift(x(i) + "," + (mid + hh));
      }
      if (firstBand >= 0 && dn.length > 1) o += `<path d="${up}L${dn.join("L")}Z" fill="#7C9ADB" fill-opacity=".45"/>`;
      else firstBand = -1;
    }
    let ln = ""; for (let i = 0; i < n; i++) ln += (i ? "L" : "M") + x(i).toFixed(1) + "," + y(v[i]).toFixed(1);
    o += `<path d="${ln}L${x(n - 1)},${y(0)}L${x(0)},${y(0)}Z" fill="#1C4FB8" fill-opacity=".13"/><path class="cline" d="${ln}" fill="none" stroke="#1C4FB8" stroke-width="2" stroke-linejoin="round"/>`;
    o += monthTicks(c.dates, x, pb);
    if (firstBand >= 0) o += T(x(firstBand) + 4, y(band.hi[firstBand]) - 9, "Normal range");
    const pk = idx(Lf.peak);
    if (!topic && pk >= 0) {
      const pv = v[pk], px = x(pk), oi0 = idx(Lf.onset), merged = Lf.time_to_peak_days > 0 && oi0 >= 0 && px - x(oi0) < 170, right = merged ? px + 12 + 6.8 * (("Starts " + fd(Lf.onset) + ", peaks " + fd(Lf.peak)).length) < W - 34 : px < 240, ax = right ? px + 12 : merged ? x(oi0) - 10 : px - 12, anc = right ? "start" : "end";
      const oi = idx(Lf.onset), near = Lf.time_to_peak_days > 0 && oi >= 0 && px - x(oi) < 170; // onset too close to the peak for two labels: merge them
      const lines = [[near ? "Starts " + fd(Lf.onset) + ", peaks " + fd(Lf.peak) : "Peak, " + fd(Lf.peak), 1], [f1(pv) + (mob ? " per 10,000 articles" : " mentions per 10,000 articles"), 0]];
      if (Lf.time_to_peak_days === 0 && !mob) lines.push(["No slow build-up: onset the same day", 0]);
      lines.forEach((l, k) => { o += T(ax, y(pv) + 4 + k * 17, esc(l[0]), l[1] ? "ann" : "", anc); });
      o += `<circle cx="${px}" cy="${y(pv)}" r="5.5" fill="#1C4FB8" stroke="#F5F7F8" stroke-width="2"/>`;
      if (Lf.time_to_peak_days > 0 && oi >= 0) o += `<circle cx="${x(oi)}" cy="${y(v[oi])}" r="5" fill="#F5F7F8" stroke="#1C4FB8" stroke-width="2"/>` + (near ? "" : T(x(oi) - 9, y(v[oi]) + 4, "Onset, " + fd(Lf.onset), "ann", "end"));
      if (fin(Lf.half_life_days)) {
        const i2 = Math.min(n - 1, pk + Lf.half_life_days), hy = y(pv / 2), x2 = x(i2);
        o += `<line x1="${px}" x2="${px}" y1="${y(pv) + 7}" y2="${hy}" stroke="#44515E" stroke-dasharray="2 3"/><line x1="${px}" x2="${x2}" y1="${hy}" y2="${hy}" stroke="#121C26" stroke-width="1.5"/><line x1="${x2}" x2="${x2}" y1="${hy - 6}" y2="${hy + 6}" stroke="#121C26" stroke-width="1.5"/>`;
        const t = mob ? `Halved in ${pl(Lf.half_life_days, "day")}` : `Half of the peak by ${fd(c.dates[i2])}`, t2 = mob ? "" : `${pl(Lf.half_life_days, "day")} after the peak`;
        o += T(x2 + 9, hy - 6, t, "ann") + T(x2 + 9, hy + 14, t2);
      }
    } else if (topic) {
      const mx = (n - 1) / 2, my = v.reduce((a, b) => a + b, 0) / n; let sxy = 0, sxx = 0; v.forEach((q, i) => { sxy += (i - mx) * (q - my); sxx += (i - mx) * (i - mx); });
      const sl = sxx ? sxy / sxx : 0, a = my - sl * mx, ty0 = a, ty1 = a + sl * (n - 1);
      o += `<line x1="${x(0)}" x2="${x(n - 1)}" y1="${y(ty0)}" y2="${y(ty1)}" stroke="#121C26" stroke-width="1.5" stroke-dasharray="6 4"/>`;
      o += T(W - 6, y(ty1) - 12, sl > 0 ? "Slow upward trend" : sl < 0 ? "Slow downward trend" : "Overall level", "ann", "end");
      (Lf.waves || []).forEach((w) => { const i = idx(w.peak); if (i < 0) return; o += `<circle cx="${x(i)}" cy="${y(v[i])}" r="4.5" fill="#1C4FB8" stroke="#F5F7F8" stroke-width="2"/>` + T(x(i), y(v[i]) - 10, fd(w.peak), "ann", "middle"); });
    }
    const sy = pb + 40;
    (Lf.waves || []).forEach((w, k) => {
      const a = idx(w.start), b = idx(w.end); if (a < 0 || b < 0) return;
      const xs = x(a), xe = Math.max(x(b), xs + 4);
      o += `<path d="M${xs},${sy - 5}V${sy}H${xe}V${sy - 5}" fill="none" stroke="#121C26" stroke-width="1.5"/>`;
      o += `<text class="ann" x="${(xs + xe) / 2}" y="${sy + 16}" text-anchor="middle">${(topic ? "Surge " : "Wave ") + (k + 1)}</text><text x="${(xs + xe) / 2}" y="${sy + 30}" text-anchor="middle">${fd(w.peak)}</text>`;
    });
    return o + "</svg>";
  }

  function breadthSVG(W, E) {
    const b = (E.src && E.src.breadth_by_day) || [], n = b.length;
    if (n < 2) return "";
    const H = 64, ml = 2, mr = 6, mx = Math.max.apply(null, b.map((q) => q.domains).concat([1]));
    const x = (i) => ml + (i * (W - ml - mr)) / (n - 1), y = (d) => H - 4 - (d / mx) * (H - 22);
    let ln = ""; b.forEach((q, i) => { ln += (i ? "L" : "M") + x(i).toFixed(1) + "," + y(q.domains).toFixed(1); });
    let pk = 0; b.forEach((q, i) => { if (q.domains > b[pk].domains) pk = i; });
    return `<svg viewBox="0 0 ${W} ${H}" width="${W}" height="${H}" role="img" aria-label="Number of sites covering it each day, peaking at ${mx}"><path d="${ln}L${x(n - 1)},${H - 4}L${x(0)},${H - 4}Z" fill="#5B6772" fill-opacity=".16"/><path d="${ln}" fill="none" stroke="#44515E" stroke-width="1.5"/><line x1="0" x2="${W}" y1="${H - 4}" y2="${H - 4}" stroke="#121C26"/>${T(x(0) + 4, 12, "Sites covering it each day")}${T(x(pk) - 8, y(mx) + 12, `${mx} on ${fd(b[pk].date)}`, "ann", "end")}</svg>`;
  }

  /* ---------- market: rows are matched to the curve's days by date, so weekends and holidays are simply gaps ---------- */
  function marketRows(E) {
    const di = {}; E.curve.dates.forEach((d, i) => (di[d] = i));
    return ((E.mkt && E.mkt.series) || []).filter((r) => r.date in di && fin(r.close)).map((r) => Object.assign({ i: di[r.date] }, r));
  }
  function marketSVG(W, E) {
    const m = E.mkt, rows = marketRows(E), n = E.curve.dates.length, mob = W < 560, ml = 2, mr = 6;
    const x = (i) => ml + (i * (W - ml - mr)) / (n - 1);
    const hp = mob ? 120 : 150, ha = mob ? 60 : 72, hv = mob ? 84 : 96, gap = 34, top = 28;
    const y1 = top, y2 = y1 + hp + gap, y3 = y2 + ha + gap, yEnd = y3 + hv, H = yEnd + 28;
    let o = `<svg viewBox="0 0 ${W} ${H}" width="${W}" height="${H}" role="img" aria-label="${esc(m.verdict || "Price, attention and trading volume")}">`;
    (m.events || []).forEach((d) => { const i = E.curve.dates.indexOf(d); if (i < 0) return; o += `<line x1="${x(i)}" x2="${x(i)}" y1="${y1 - 8}" y2="${yEnd}" stroke="#1C4FB8" stroke-width="1" stroke-dasharray="3 3"/>` + T(x(i) + 5, y1 - 12, (mob ? "Surge, " : "Attention surge, ") + fd(d), "ann"); });
    const cl = rows.map((r) => r.close), cmin = Math.min.apply(null, cl), cmax = Math.max.apply(null, cl), pad = (cmax - cmin) * 0.12 || 1;
    const yp = (c) => y1 + hp - ((c - (cmin - pad)) / (cmax - cmin + 2 * pad)) * hp;
    let pl = ""; rows.forEach((r, k) => { pl += (k ? "L" : "M") + x(r.i).toFixed(1) + "," + yp(r.close).toFixed(1); });
    const last = rows[rows.length - 1];
    o += `<line x1="0" x2="${W}" y1="${y1 + hp}" y2="${y1 + hp}" stroke="#CBD3D9"/><path d="${pl}" fill="none" stroke="#121C26" stroke-width="1.75" stroke-linejoin="round"/>`;
    o += T(x(0) + 4, y1 + 14, `Share price, ${esc(m.ticker)} (US$)`, "ann") + T(W - 6, yp(last.close) - 8, "$" + last.close.toFixed(0), "ann", "end");
    o += `<circle cx="${x(last.i)}" cy="${yp(last.close)}" r="4" fill="#121C26"/>`;
    const sh = E.curve.share.map((q) => (fin(q) ? q : 0)), smax = Math.max.apply(null, sh.concat([1e-12])), ya = (q) => y2 + ha - (q / smax) * ha;
    let al = ""; sh.forEach((q, i) => { al += (i ? "L" : "M") + x(i).toFixed(1) + "," + ya(q).toFixed(1); });
    o += `<path d="${al}L${x(n - 1)},${y2 + ha}L${x(0)},${y2 + ha}Z" fill="#1C4FB8" fill-opacity=".13"/><path d="${al}" fill="none" stroke="#1C4FB8" stroke-width="2"/><line x1="0" x2="${W}" y1="${y2 + ha}" y2="${y2 + ha}" stroke="#121C26"/>`;
    o += T(x(0) + 4, y2 + 14, "Attention (same curve as above)", "ann");
    const ab = rows.map((r) => (fin(r.abn_volume) ? r.abn_volume : 0)), amax = Math.ceil(Math.max.apply(null, ab.concat([1])) * 2) / 2 + 0.5, yv = (q) => y3 + hv - (q / amax) * hv, bw = Math.max(1.6, (W - ml - mr) / n - 1.4);
    rows.forEach((r, k) => { const q = ab[k]; o += `<rect x="${(x(r.i) - bw / 2).toFixed(1)}" y="${yv(q).toFixed(1)}" width="${bw.toFixed(1)}" height="${(y3 + hv - yv(q)).toFixed(1)}" fill="${q >= 1.5 ? "#B8470F" : "#8997A3"}"/>`; });
    o += `<line x1="0" x2="${W}" y1="${yv(1)}" y2="${yv(1)}" stroke="#121C26" stroke-dasharray="4 3"/><line x1="0" x2="${W}" y1="${y3 + hv}" y2="${y3 + hv}" stroke="#121C26"/>`;
    let bi = 0; ab.forEach((q, k) => { if (q > ab[bi]) bi = k; });
    o += T(x(0) + 4, y3 - 10, "Trading volume compared with usual", "ann") + T(x(0) + 4, yv(1) - 6, "Usual level (1x)");
    const right = x(rows[bi].i) < W * 0.6; o += T(x(rows[bi].i) + (right ? 8 : -8), yv(ab[bi]) + 11, f1(ab[bi]) + "x usual", "ann", right ? "start" : "end");
    o += monthTicks(E.curve.dates, x, yEnd);
    return o + "</svg>";
  }

  /* ---------- sources ---------- */
  function sourcesHTML(E) {
    const S = E.src || {}, lead = E.net && E.net.nodes && E.net.nodes.length >= 3 ? `<h3 class="subh">Ranked by how early each site covered it, across the first 3 days of the surge</h3>` : "";
    const br = (S.breakers || []).slice().sort((a, b) => a.score - b.score);
    const word = { broad: "Broad", moderate: "Moderate", concentrated: "Concentrated" }[S.concentration] || "Unknown";
    const cw = { broad: "Many sites share the coverage, so no one outlet sets the story.", moderate: "A handful of sites carry a good part of the coverage.", concentrated: "A few sites produce most of the coverage." }[S.concentration] || "";
    const pos = fin(S.top3_share) ? Math.round(S.top3_share * 100) : null;
    const meter = `<div class="meter"><div class="read"><b>${word}</b><span>${pl(S.n_domains || 0, "site")} covered it. ${cw}</span></div>${pos == null ? "" : `<div class="mtrack" role="img" aria-label="The top three sites published ${pos}% of the coverage"><span class="fill" style="width:${pos}%"></span><i style="left:${pos}%"></i></div>
      <div class="mends"><span>Spread across many sites</span><span>Top three sites: ${pos}% of coverage</span><span>A few sites dominate</span></div>`}</div>`;
    if (!br.length) return `${lead}<div class="first"><div><p class="honest">Too few sites covered this to rank who tends to be early. ${esc(cap(S.timing_note || ""))}</p></div>${meter}</div>`;
    const top = Math.max.apply(null, br.map((b) => b.median_lag_hours || 0)), step = top <= 12 ? 2 : nice(top / 6), mx = Math.max(2, Math.ceil(top / step) * step); // <= ~7 ticks, never crowded
    const lag = (h) => (h < 1 ? Math.round(h * 60) + " min" : f1(h) + " h");
    const ticks = []; for (let t = 0; t <= mx; t += step) ticks.push(t);
    const rows = br.map((b, i) => `<li class="${i >= 6 ? "more" : ""}"><span class="d">${esc(b.domain)}<small>${pl(b.articles, "article")}, ${pl(b.bursts, "surge")}</small></span><span class="track"><i class="stick" style="width:${((b.median_lag_hours || 0) / mx) * 100}%"></i><i class="dot" style="left:${((b.median_lag_hours || 0) / mx) * 100}%"></i></span><span class="t">${lag(b.median_lag_hours || 0)}</span></li>`).join("");
    return `${lead}<div class="first"><div><ol class="lag" id="lag"><li class="axis" style="list-style:none;border-bottom:1px solid #121C26"><span>Site, earliest first</span><span class="ticks" aria-hidden="true">${ticks.map((t) => `<span style="left:${(t / mx) * 100}%">${t}${t === mx ? " hours" : ""}</span>`).join("")}</span><span style="text-align:right">Typical delay</span></li>${rows}</ol>
      ${br.length > 6 ? `<button class="moreb" id="moreb" type="button" aria-expanded="false">Show all ${br.length}</button>` : ""}
      <p class="honest">${esc(cap(S.timing_note || ""))}${/[.]$/.test(S.timing_note || "") ? "" : "."} Treat the order as a rough guide to who tends to be early.</p></div>${meter}</div>`;
  }
  Object.assign(L, { curveSVG, breadthSVG, marketSVG, marketRows, sourcesHTML });
})();
