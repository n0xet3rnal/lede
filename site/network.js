/* Lede network views: (1) the replay of who covered the story when, coloured by role or tone; (2) the angles map.
   Motion: the clock runs on requestAnimationFrame; dots ease between sizes with CSS transitions on transform/opacity only. */
(function () {
  "use strict";
  const L = window.Lede, { $, fd, esc, f1, fin, SVGNS, reduced, svgOf } = L;
  const DOW = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
  const P = new URLSearchParams(location.search);
  const nodeLabel = (id, short) => (short ? id.replace(/\.com$/, "") : id);
  const lagTxt = (h) => (h < 1 ? Math.round(h * 60) + " min" : f1(h) + " h");

  const ROLES = [
    ["breaker", "Early breaker", "#123C94", "First to cover it, within 6 hours of the surge"],
    ["fast", "Fast follower", "#1F6FEB", "Followed within the first day"],
    ["late", "Late amplifier", "#F2A900", "Joined after a day or more"],
    ["oneoff", "One-off", "#6B7785", "Mentioned it only a few times"],
  ];
  const TONES = [
    ["negative", "Negative", "#D1242F", "Wording is more negative than most sites"],
    ["neutral", "Neutral", "#6B7785", "About average wording"],
    ["positive", "Positive", "#0A7F5A", "Wording is more positive than most sites"],
  ];
  const NONE = ["none", "Not rated", "#FFFFFF", ""];
  L.ROLES = ROLES; L.TONES = TONES;

  L.legendHTML = (mode) => `<ul class="legend" aria-label="${mode === "tone" ? "Tone colours" : "Role colours"}">${(mode === "tone" ? TONES : ROLES).map((r) => `<li><i style="background:${r[2]}" aria-hidden="true"></i><b>${r[1]}</b> <span>${r[3]}</span></li>`).join("")}<li><i class="none" aria-hidden="true"></i><b>Not rated</b> <span>${mode === "tone" ? "No tone loaded for this site" : "Not enough articles to classify"}</span></li></ul>`;

  /* ---------- replay ---------- */
  L.netHTML = function (E) {
    const N = E.net;
    return `<div class="net" id="net">
      <div class="ctl"><button class="btn sm" id="nplay" type="button">Play</button>
        <label class="scrub"><span class="sr">Replay hour</span><input id="nrange" type="range" min="0" max="${N.hours - 1}" step="1" value="0"></label>
        <label class="spd">Speed <select id="nspd"><option value="3">1x</option><option value="6">2x</option><option value="12">4x</option></select></label></div>
      <div class="ctl2"><output id="nread" class="nread" for="nrange"></output>
        <span class="ctlr"><label class="spd">Layout <select id="nview"><option value="graph">Network</option><option value="ripple">Ripple</option><option value="time">Timeline</option></select></label><label class="spd">Min strength <input id="nmin" type="range" min="0" max="90" step="5" value="0" aria-label="Hide arrows weaker than this percent"><output id="nminv">0%</output></label><label class="chk"><input type="checkbox" id="narrows"> Show lead-lag arrows</label></span></div>
      <div class="ctl3" id="colorctl"></div>
      <div class="netwrap"><div class="netmain"><div class="chart netchart" id="nchart"></div>
      <p class="honest" id="nnote">${esc(L.cap(N.timing_note || ""))}</p>
      ${N.low_confidence ? `<p class="small lowc">Few events sit behind this view, so read the arrows as hints rather than findings.</p>` : ""}
      <p class="small netkey">Each dot is a site. An arrow from A to B means B tends to cover the story shortly after A; thicker arrows are more consistent. Switch Layout to Timeline to place sites by when they first covered it. Dot size is its articles in the current hour; colour is described by the key above. The grey band on the charts above and in the market section is this replay window. Arrow width shows how consistently the later site follows the earlier one.</p></div><aside class="panel" id="npanel" aria-label="Site details"></aside></div>
      <div id="ntable"></div></div>`;
  };

  L.mountReplay = function (E, getClusters) {
    const N = E.net, C = E.curve, hrs = N.hours, nodes = N.nodes.slice().sort((a, b) => a.first_hour - b.first_hour), byId = {};
    nodes.forEach((n) => (byId[n.id] = n));
    const lead = nodes[0], w0 = N.window.start, t0 = Date.UTC(+w0.slice(0, 4), +w0.slice(5, 7) - 1, +w0.slice(8, 10), +w0.slice(11, 13));
    const when = (h) => { const d = new Date(t0 + h * 36e5), hr = d.getUTCHours(); return DOW[d.getUTCDay()] + " " + L.MON[d.getUTCMonth()] + " " + d.getUTCDate() + ", " + ((hr + 11) % 12 + 1) + (hr < 12 ? " am" : " pm"); };
    const rm = reduced();
    const el = $("#nchart"), rng = $("#nrange"), play = $("#nplay"), pan = $("#npanel"), read = $("#nread");
    const xmax = Math.max(2, Math.ceil((nodes[nodes.length - 1].first_hour + 1) / 2) * 2);
    let h = P.has("hour") ? Math.max(0, Math.min(hrs - 1, +P.get("hour") || 0)) : hrs - 1;
    let minW = 0, tr = null, pos = h, sel = P.get("sel") && byId[P.get("sel")] ? P.get("sel") : null, arrows = P.get("arrows") !== "0", playing = false, last = 0, refs = {}, nvis = 0, mode = "role", lastFocus = null;
    var lay = "graph";
    const vis = (n) => n.first_hour < h + 1;
    const rOf = (n, hh) => (lay !== "time" ? 1.5 : 1) * (4.5 + 3.2 * Math.sqrt(n.hourly[hh] || 0));
    const rmax = (n) => rOf(n, n.hourly.indexOf(Math.max.apply(null, n.hourly)));

    /* colour lookup from the clusters event (roles always, tone only when loaded) */
    let roleOf = {}, toneOf = {};
    function lookups() {
      const c = getClusters && getClusters();
      roleOf = {}; toneOf = {};
      if (c && c.roles) c.roles.nodes.forEach((r) => (roleOf[r.id] = r));
      nodes.forEach((n) => { if (n.role && !roleOf[n.id]) roleOf[n.id] = { id: n.id, role: n.role }; }); // every network node carries its own role
      if (c && c.tone && c.tone.status === "ok") c.tone.nodes.forEach((r) => (toneOf[r.id] = r));
    }
    const keyOf = (n) => (mode === "tone" ? (toneOf[n.id] || {}).band : (roleOf[n.id] || {}).role) || "none";
    const nameOf = (k) => (ROLES.concat(TONES).find((r) => r[0] === k) || NONE)[1];

    function layout(W) {
      const short = W < 520, lh = short ? 24 : 28, mt = 14, ml = 14, mr = 14, X = (t) => ml + (t / xmax) * (W - ml - mr), lanes = [];
      nodes.forEach((n) => {
        const x = X(n.first_hour), r = rmax(n), lw = nodeLabel(n.id, short).length * 6.5 + 2; let side = 1, a = x - r - 4, b = x + r + 6 + lw;
        if (b > W - 2) { side = -1; a = x - r - 6 - lw; b = x + r + 4; }
        let k = 0; for (; ; k++) { lanes[k] = lanes[k] || []; if (lanes[k].every((q) => b + 6 < q[0] || a - 6 > q[1])) break; }
        lanes[k].push([a, b]); n._k = k; n._x = x; n._side = side;
      });
      const Ln = lanes.length, off = (k) => (k === 0 ? 0 : k % 2 ? (k + 1) / 2 : -k / 2), lo = Math.min.apply(null, lanes.map((_, k) => off(k)));
      nodes.forEach((n) => { n._y = mt + (off(n._k) - lo + 0.5) * lh; });
      let H = mt + Ln * lh + 36, ay = H - 26;
      if (lay !== "time") {
        H = W < 560 ? 520 : Math.max(760, Math.min(1000, Math.round(innerHeight * 0.95)));
        const ps = layoutForce(nodes.map((d) => ({ id: d.id, cluster: 0 })), N.edges.map((e) => ({ a: e.a, b: e.b, sim: 0.35 + 0.65 * Math.min(1, e.weight) })), W, H, nodes.length > 40 ? 2.8 : 2);
        nodes.forEach((d, i) => { d._x = ps[i].x; d._y = ps[i].y; });
        if (lay === "ripple") {
          const R = Math.min(W / 2 - 110, H / 2 - 40), fm = Math.max(1, nodes[nodes.length - 1].first_hour);
          nodes.forEach((d, i) => { const r = R * Math.sqrt(d.first_hour / fm), a = i * 2.399963 - 1.2; d._x = W / 2 + r * Math.cos(a); d._y = H / 2 + r * Math.sin(a); });
        }
        nodes.forEach((d) => { d._side = d._x > W - 150 ? -1 : d._x < 150 ? 1 : d._x >= W / 2 ? 1 : -1; });
      }
      let o = `<svg viewBox="0 0 ${W} ${H}" width="${W}" height="${H}" role="group" aria-label="Replay of which sites covered the story, by hour. Use the slider or the arrow keys to step through time."><defs><marker id="ah" viewBox="0 0 8 8" refX="7" refY="4" markerUnits="userSpaceOnUse" markerWidth="9" markerHeight="9" orient="auto"><path d="M0,0L8,4L0,8z" fill="#44515E"/></marker></defs>`;
      if (lay === "ripple") { const R = Math.min(W / 2 - 110, H / 2 - 40), fm = Math.max(1, nodes[nodes.length - 1].first_hour); [0.25, 0.5, 0.75, 1].forEach((f) => { const r = R * Math.sqrt(f); o += `<circle cx="${W / 2}" cy="${H / 2}" r="${r.toFixed(1)}" fill="none" stroke="#C3CCD5" stroke-dasharray="2 4"/><text x="${W / 2}" y="${(H / 2 - r - 4).toFixed(1)}" text-anchor="middle" style="fill:#44515E;font-size:12px">${Math.round(fm * f)} h</text>`; }); }
      if (lay === "time") for (let t = 0; t <= xmax; t += short ? 4 : 2) o += `<line x1="${X(t)}" x2="${X(t)}" y1="${mt - 6}" y2="${ay}" stroke="#E3E8EB"/><text x="${X(t)}" y="${ay + 18}" text-anchor="middle">${t}</text>`;
      if (lay === "time") o += `<line x1="0" x2="${W}" y1="${ay}" y2="${ay}" stroke="#121C26"/><text x="${W}" y="${ay + 32}" text-anchor="end" style="fill:#5B6772">Hours after the first sighting</text>`;
      o += `<g id="nedges">${N.edges.map((e, i) => { const A = byId[e.a], B = byId[e.b]; if (!A || !B) return ""; const dx = B._x - A._x, dy = B._y - A._y, len = Math.hypot(dx, dy) || 1, ux = dx / len, uy = dy / len, sx = A._x + ux * 9, sy = A._y + uy * 9, ex = B._x - ux * 12, ey = B._y - uy * 12, cx = (sx + ex) / 2 - uy * len * 0.14, cy = (sy + ey) / 2 + ux * len * 0.14, d = `M${sx.toFixed(1)},${sy.toFixed(1)}Q${cx.toFixed(1)},${cy.toFixed(1)} ${ex.toFixed(1)},${ey.toFixed(1)}`;
        return `<g class="ed" data-i="${i}"><path class="eh" d="${d}" fill="none" stroke="transparent" stroke-width="14"/><path class="ev" d="${d}" fill="none" stroke-width="${(1 + e.weight * 3.5).toFixed(1)}" marker-end="url(#ah)"/></g>`; }).join("")}</g>`;
      if (lay === "time") o += `<line id="ncur" x1="0" x2="0" y1="${mt - 6}" y2="${ay}" stroke="#121C26" stroke-dasharray="3 3"/>`;
      nodes.forEach((n) => { const lx = n._side * (rmax(n) + 6), anc = n._side > 0 ? "start" : "end", t = esc(nodeLabel(n.id, short));
        o += `<g class="nd" data-id="${esc(n.id)}" role="button" transform="translate(${n._x.toFixed(1)},${n._y.toFixed(1)})"><circle class="hit" r="19" fill="transparent"/><circle class="ring" r="0"/><circle class="dot" r="10"/><text class="halo lbl" x="${lx}" y="4" text-anchor="${anc}">${t}</text><text class="lbl" x="${lx}" y="4" text-anchor="${anc}">${t}</text></g>`; });
      o += `</svg>`; el.__X = lay === "time" ? X : null; el.__ay = ay; return o;
    }
    function cacheRefs() { refs.nd = {}; el.querySelectorAll(".nd").forEach((g) => (refs.nd[g.dataset.id] = g)); refs.ed = Array.from(el.querySelectorAll(".ed")); refs.cur = $("#ncur", el); }

    /* integer-hour state: classes, sizes (eased by CSS), edges, readout */
    let up = new Set(), dn = new Set();
    function trace(id) {
      tr = id; up = new Set(id ? [id] : []); dn = new Set(id ? [id] : []);
      if (!id) return;
      for (let ch = true; ch;) { ch = false; N.edges.forEach((e) => { if (up.has(e.b) && !up.has(e.a)) { up.add(e.a); ch = true; } if (dn.has(e.a) && !dn.has(e.b)) { dn.add(e.b); ch = true; } }); }
    }
    function pulse(i) {
      const p = refs.ed[i] && refs.ed[i].querySelector(".ev"), svg = el.querySelector("svg"); if (!p || !svg || rm) return;
      const c = document.createElementNS(SVGNS, "circle"); c.setAttribute("r", 4.5); c.setAttribute("class", "pulse");
      c.innerHTML = `<animateMotion dur="0.8s" path="${p.getAttribute("d")}" fill="freeze"/>`; svg.appendChild(c); setTimeout(() => c.remove(), 900);
    }
    function update() {
      nvis = 0; lookups();
      nodes.forEach((n) => {
        const g = refs.nd[n.id]; if (!g) return; const v = vis(n), s = sel === n.id, k = keyOf(n); if (v) nvis++;
        g.setAttribute("class", "nd" + (v ? " on" : " off") + (s ? " sel" : "") + (v && h - n.first_hour < 1.5 ? " new" : "") + (tr && !up.has(n.id) && !dn.has(n.id) ? " dim" : "")); g.dataset.c = k;
        g.setAttribute("tabindex", v ? "0" : "-1"); g.setAttribute("aria-hidden", v ? "false" : "true"); g.setAttribute("aria-pressed", s ? "true" : "false");
        const r = v ? rOf(n, h) : 3.5; g.querySelector(".dot").style.transform = `scale(${(r / 10).toFixed(3)})`; g.querySelector(".ring").setAttribute("r", (r + 6).toFixed(1));
        g.setAttribute("aria-label", `${n.id}, ${mode === "tone" ? "tone" : "role"}: ${nameOf(k).toLowerCase()}, first seen at hour ${f1(n.first_hour)}, ${n.hourly[h]} ${n.hourly[h] === 1 ? "article" : "articles"} this hour${v ? "" : " (not yet covered)"}`);
      });
      refs.ed.forEach((g) => { const e = N.edges[+g.dataset.i], on = arrows && vis(byId[e.b]) && e.weight * 100 >= minW, f = sel || tr, touch = f && (tr ? up.has(e.a) && up.has(e.b) || dn.has(e.a) && dn.has(e.b) : e.a === sel || e.b === sel);
        g.setAttribute("class", "ed" + (on ? "" : " hide") + (touch ? " hot" : f ? " dim" : "")); });
      if (playing) N.edges.forEach((e, i) => { const b = byId[e.b]; if (arrows && e.weight * 100 >= minW && b.first_hour >= h && b.first_hour < h + 1 && vis(byId[e.a])) pulse(i); });
      read.textContent = `Hour ${h} – ${when(h)} · ${nvis} of ${L.pl(nodes.length, "site")} so far`;
      panelBars();
    }
    /* per-frame state: only transforms */
    function frame() {
      const X = el.__X; if (X && refs.cur) { refs.cur.style.transform = `translateX(${X(Math.min(pos, xmax)).toFixed(1)}px)`; refs.cur.style.opacity = pos <= xmax ? 1 : 0; }
      if (+rng.value !== h) rng.value = h; rng.setAttribute("aria-valuetext", `Hour ${h}, ${when(h)}`);
      marker();
    }
    /* time-sync marker in the charts above: built once per draw, moved with a transform */
    const dates = C.dates, d0 = dates.indexOf(w0.slice(0, 10)) * 24 + +w0.slice(11, 13), frac = (hh) => (d0 + hh) / 24;
    function buildMarkers() {
      L.reg.linked.forEach((l) => { const svg = svgOf(l.el); if (!svg) return; svg.querySelectorAll(".tm").forEach((x) => x.remove());
        const W = svg.viewBox.baseVal.width, X = (f) => 2 + (f * (W - 8)) / (l.n - 1), bot = l.bot(svg.viewBox.baseVal.height), g = document.createElementNS(SVGNS, "g");
        g.setAttribute("class", "tm"); g.setAttribute("pointer-events", "none"); g.dataset.x0 = X(frac(0)); g.dataset.sc = (W - 8) / (l.n - 1) / 24;
        g.innerHTML = `<rect x="${X(frac(0)).toFixed(1)}" width="${(X(frac(N.hours)) - X(frac(0))).toFixed(1)}" y="${l.top}" height="${bot - l.top}" fill="#121C26" fill-opacity=".07"/><g class="tmh"><line x1="${X(frac(0)).toFixed(1)}" x2="${X(frac(0)).toFixed(1)}" y1="${l.top}" y2="${bot}" stroke="#121C26" stroke-width="1.5"/><circle cx="${X(frac(0)).toFixed(1)}" cy="${l.top}" r="4" fill="#121C26"/></g>`;
        svg.appendChild(g); });
      marker();
    }
    function marker() { L.reg.linked.forEach((l) => { const svg = svgOf(l.el), g = svg && svg.querySelector(".tm .tmh"); if (g) g.style.transform = `translateX(${(pos * +g.parentNode.dataset.sc).toFixed(2)}px)`; }); }
    L.reg.afterDraw = buildMarkers;

    function draw() { const W = Math.max(280, el.clientWidth); el.innerHTML = layout(W); cacheRefs(); update(); frame(); }
    L.reg.redraws.push([el, draw]);

    /* detail panel */
    function panelShell() {
      if (!sel) { pan.innerHTML = `<p class="phint">Select a site to see its hourly coverage, how far behind the leader it came in, and which sites it tends to precede or follow.</p>`; return; }
      const n = byId[sel], beh = n.first_hour - lead.first_hour, pre = N.edges.filter((e) => e.a === sel), fol = N.edges.filter((e) => e.b === sel), pk = n.hourly.indexOf(Math.max.apply(null, n.hourly));
      const lst = (a, key, word) => (a.length ? `<ul>${a.map((e) => `<li>${esc(e[key])} <span>${lagTxt(e.lag_hours)} ${word}</span></li>`).join("")}</ul>` : `<p class="small">None found.</p>`);
      const r = roleOf[sel], t = toneOf[sel];
      const extra = `<p class="small prole">Role: <b>${r ? nameOf(r.role) : "Not rated"}</b>${r && r.days_active != null ? `, active on ${L.pl(r.days_active, "day")}` : ""}.${t ? ` Tone: <b>${nameOf(t.band).toLowerCase()}</b> (average ${t.mean > 0 ? "+" : ""}${f1(t.mean)}, ${L.pl(t.n, "article")}).` : ""}</p>`;
      pan.innerHTML = `<div class="ph"><h3>${esc(n.id)}</h3><button type="button" class="x" id="pclose">Close details</button></div>
        <dl class="pf"><div><dt>Behind leader</dt><dd>${n.id === lead.id ? "Leader" : lagTxt(beh)}</dd></div><div><dt>Total articles</dt><dd>${n.articles}</dd></div><div><dt>This hour</dt><dd id="pnow"></dd></div></dl>${extra}
        <div class="pbars" id="pbars"></div><p class="small">Busiest hour: hour ${pk}, ${when(pk)}.</p>
        <h4>Tends to come before</h4>${lst(pre, "b", "later")}<h4>Tends to follow</h4>${lst(fol, "a", "earlier")}`;
      $("#pclose").onclick = () => select(null, true);
    }
    function panelBars() {
      const b = $("#pbars"); if (!b || !sel) return; const n = byId[sel], W = 280, H = 70, mx = Math.max.apply(null, n.hourly.concat([1])), bw = W / hrs;
      $("#pnow").textContent = n.hourly[h] + (n.hourly[h] === 1 ? " article" : " articles");
      b.innerHTML = `<svg viewBox="0 0 ${W} ${H + 18}" role="img" aria-label="${esc(n.id)} articles per hour, hour 0 to ${hrs - 1}, peak ${mx}">${n.hourly.map((v, i) => `<rect x="${(i * bw).toFixed(2)}" y="${(H - (v / mx) * H).toFixed(1)}" width="${(bw - 0.8).toFixed(2)}" height="${((v / mx) * H).toFixed(1)}" fill="${i === h ? "#121C26" : i < h ? "#1C4FB8" : "#D9E4F4"}"/>`).join("")}<line x1="0" x2="${W}" y1="${H}" y2="${H}" stroke="#121C26"/><text x="0" y="${H + 14}">Hour 0</text><text x="${W / 2}" y="${H + 14}" text-anchor="middle">${hrs >> 1}</text><text x="${W}" y="${H + 14}" text-anchor="end">${hrs - 1}</text><text x="${W}" y="10" text-anchor="end" style="fill:#5B6772">${mx} per hour at most</text></svg>`;
    }
    function select(id, focus) { sel = sel === id ? null : id; panelShell(); update(); if (focus && sel == null && lastFocus) lastFocus.focus(); }

    /* time: pos is continuous, h its whole hour */
    function setPos(v, user) {
      pos = Math.max(0, Math.min(hrs - 1, v)); const nh = Math.floor(pos + 1e-6);
      if (nh !== h) { h = nh; update(); }
      frame();
    }
    function stop() { playing = false; play.textContent = "Play"; }
    function tick(ts) { if (!playing) return; const dt = Math.min(0.1, (ts - last) / 1000); last = ts; setPos(pos + dt * +$("#nspd").value); if (pos >= hrs - 1) { stop(); return; } requestAnimationFrame(tick); }
    function start() { if (pos >= hrs - 1) setPos(0); playing = true; play.textContent = "Pause"; last = performance.now(); requestAnimationFrame(tick); }
    play.onclick = () => (playing ? stop() : start());
    rng.oninput = () => { stop(); setPos(+rng.value, true); };
    const step = (d) => { stop(); setPos(Math.round(pos) + d); };
    el.addEventListener("pointerover", (e) => { const g = e.target.closest(".nd"); if (g && g.classList.contains("on") && tr !== g.dataset.id) { trace(g.dataset.id); update(); } });
    el.addEventListener("pointerout", (e) => { if (tr && e.target.closest(".nd") && !(e.relatedTarget && e.relatedTarget.closest && e.relatedTarget.closest(".nd"))) { trace(null); update(); } });
    $("#nmin").oninput = (e) => { minW = +e.target.value; $("#nminv").textContent = minW + "%"; update(); };
    $("#nview").onchange = (e) => { lay = e.target.value; draw(); }; $("#narrows").checked = arrows; $("#narrows").onchange = (e) => { arrows = e.target.checked; update(); };
    el.addEventListener("click", (e) => { const g = e.target.closest(".nd"); if (g && g.classList.contains("on")) { lastFocus = g; select(g.dataset.id); } });
    el.addEventListener("keydown", (e) => {
      const g = e.target.closest && e.target.closest(".nd");
      if (g && (e.key === "Enter" || e.key === " ") && g.classList.contains("on")) { e.preventDefault(); lastFocus = g; select(g.dataset.id); }
      else if (e.key === "ArrowRight" || e.key === "ArrowUp") { e.preventDefault(); step(1); }
      else if (e.key === "ArrowLeft" || e.key === "ArrowDown") { e.preventDefault(); step(-1); }
      else if (e.key === "Escape" && sel) select(null, true);
    });
    el.addEventListener("pointermove", (e) => { const tip = $("#tip"), g = e.target.closest(".ed"); if (!g || g.classList.contains("hide")) { if (e.target.closest(".nd") == null) tip.hidden = true; return; }
      const ed = N.edges[+g.dataset.i]; tip.innerHTML = `<b>${esc(ed.a)} → ${esc(ed.b)}</b><br>${esc(ed.b)} follows by about ${lagTxt(ed.lag_hours)}<br>Strength ${Math.round(ed.weight * 100)}%`; tip.hidden = false; tip.style.left = Math.min(innerWidth - tip.offsetWidth - 8, e.clientX + 14) + "px"; tip.style.top = e.clientY - 70 + "px"; });
    el.addEventListener("pointerleave", () => ($("#tip").hidden = true));

    $("#ntable").innerHTML = L.tableHTML(["Site", "First seen (hour)", "Behind leader (h)", "Articles", "Busiest hour"], nodes.map((n) => [esc(n.id), f1(n.first_hour), f1(n.first_hour - lead.first_hour), n.articles, n.hourly.indexOf(Math.max.apply(null, n.hourly))])) +
      (N.edges.length ? L.tableHTML(["Earlier site", "Later site", "Typical gap (h)", "Strength"], N.edges.map((e) => [esc(e.a), esc(e.b), f1(e.lag_hours), Math.round(e.weight * 100) + "%"]), "Show the lead-lag pairs") : "");
    panelShell(); draw(); buildMarkers();

    const api = {
      setH: (v) => { stop(); setPos(v, true); }, N, when, hrs, d0,
      setColor: (m) => { mode = m; panelShell(); update(); }, refresh: () => { panelShell(); update(); },
      get nvis() { return nvis; }, get h() { return h; },
    };
    L.replay = api; return api;
  };

  /* ---------- angles: a small deterministic force layout ---------- */
  const PAL = ["#0072B2", "#D55E00", "#009E73", "#CC79A7", "#E69F00", "#56B4E9", "#6F4E9B", "#7A7A7A"];
  const clusterColor = (c, k) => (c.label === "Other" ? "#9AA6B0" : PAL[k % PAL.length]);
  function layoutForce(nodes, edges, W, H, k) {
    k = k || 1;
    const n = nodes.length, idx = {}; nodes.forEach((d, i) => (idx[d.id] = i));
    const cl = [...new Set(nodes.map((d) => d.cluster))].sort((a, b) => a - b);
    const px = [], py = [], vx = new Array(n).fill(0), vy = new Array(n).fill(0);
    nodes.forEach((d, i) => { const k = cl.indexOf(d.cluster), a = (2 * Math.PI * k) / cl.length + (i % 7) * 0.31; px[i] = W / 2 + Math.cos(a) * W * 0.28 + (((i * 37) % 11) - 5); py[i] = H / 2 + Math.sin(a) * H * 0.28 + (((i * 53) % 13) - 6); });
    const E = edges.filter((e) => e.a in idx && e.b in idx).map((e) => [idx[e.a], idx[e.b], e.sim]);
    for (let it = 0; it < 320; it++) {
      const cool = 1 - it / 320;
      for (let i = 0; i < n; i++) for (let j = i + 1; j < n; j++) { let dx = px[i] - px[j], dy = py[i] - py[j], d2 = dx * dx + dy * dy + 0.01, f = 2600 * k * k / d2, d = Math.sqrt(d2); dx /= d; dy /= d; vx[i] += dx * f; vy[i] += dy * f; vx[j] -= dx * f; vy[j] -= dy * f; }
      E.forEach(([a, b, s]) => { const dx = px[b] - px[a], dy = py[b] - py[a], d = Math.hypot(dx, dy) + 0.01, f = (d - 70 * k * (1.2 - s)) * 0.02 * s; vx[a] += (dx / d) * f; vy[a] += (dy / d) * f; vx[b] -= (dx / d) * f; vy[b] -= (dy / d) * f; });
      for (let i = 0; i < n; i++) { vx[i] += (W / 2 - px[i]) * 0.004; vy[i] += (H / 2 - py[i]) * 0.006; px[i] += Math.max(-8, Math.min(8, vx[i])) * cool; py[i] += Math.max(-8, Math.min(8, vy[i])) * cool; vx[i] *= 0.6; vy[i] *= 0.6; }
    }
    const x0 = Math.min.apply(null, px), x1 = Math.max.apply(null, px), y0 = Math.min.apply(null, py), y1 = Math.max.apply(null, py), m = 56;
    return nodes.map((d, i) => ({ x: m + ((px[i] - x0) / (x1 - x0 || 1)) * (W - 2 * m), y: 30 + ((py[i] - y0) / (y1 - y0 || 1)) * (H - 60) }));
  }
  L.anglesHTML = function (A) {
    const cs = A.clusters || [], by = {}; (A.nodes || []).forEach((n) => (by[n.cluster] = (by[n.cluster] || []).concat(n.id)));
    return `${A.low_confidence ? `<p class="small lowc">The sites do not split into clear groups here, so treat these groups as rough.</p>` : ""}
      <div class="chart angchart" id="angchart"></div>
      <ul class="comms" aria-label="Angle groups">${cs.map((c, k) => `<li><i style="background:${clusterColor(c, k)}" aria-hidden="true"></i><div><b>${esc(c.label)}</b> <span class="small">${c.size} ${c.size === 1 ? "site" : "sites"}</span><p class="small">${esc((by[c.id] || []).join(", "))}</p></div></li>`).join("")}</ul>
      <p class="small netkey">Each dot is a site. Sites sit closer, and are joined by a line, when they write about similar sub-topics. Colour shows the group; each group is named by the themes that set it apart from the rest.</p>`;
  };
  L.mountAngles = function (A) {
    const el = $("#angchart"); if (!el) return;
    const cs = A.clusters || [], kOf = {}; cs.forEach((c, k) => (kOf[c.id] = k));
    const draw = () => {
      const W = Math.max(280, el.clientWidth), H = W < 560 ? 380 : 460, nodes = A.nodes, pos = layoutForce(nodes, A.edges, W, H), idx = {}; nodes.forEach((d, i) => (idx[d.id] = i));
      const short = W < 520, col = (d) => (cs.find((c) => c.id === d.cluster) ? clusterColor(cs.find((c) => c.id === d.cluster), kOf[d.cluster]) : "#9AA6B0");
      let o = `<svg viewBox="0 0 ${W} ${H}" width="${W}" height="${H}" role="img" aria-label="Map of ${L.pl(nodes.length, "site")} in ${L.pl(cs.length, "group")} by similar sub-topics. The groups are listed below.">`;
      A.edges.forEach((e) => { if (!(e.a in idx && e.b in idx)) return; const a = pos[idx[e.a]], b = pos[idx[e.b]]; o += `<line x1="${a.x.toFixed(1)}" y1="${a.y.toFixed(1)}" x2="${b.x.toFixed(1)}" y2="${b.y.toFixed(1)}" stroke="#44515E" stroke-opacity="${(0.12 + 0.35 * e.sim).toFixed(2)}" stroke-width="${(0.6 + 1.8 * e.sim).toFixed(1)}"/>`; });
      const boxes = [];
      nodes.map((d, i) => [d, i]).sort((p, q) => q[0].articles - p[0].articles).forEach(([d, i]) => {
        const r = 5 + 2.2 * Math.sqrt(d.articles || 1) / 2, p = pos[i], lab = nodeLabel(d.id, short), lw = lab.length * 6.3, bx = [p.x + r + 3, p.y - 8, p.x + r + 3 + lw, p.y + 8];
        const hit = boxes.some((b) => bx[0] < b[2] && bx[2] > b[0] && bx[1] < b[3] && bx[3] > b[1]) || bx[2] > W;
        o += `<g><title>${esc(d.id)}, ${d.articles} articles</title><circle cx="${p.x.toFixed(1)}" cy="${p.y.toFixed(1)}" r="${Math.min(14, r).toFixed(1)}" fill="${col(d)}" stroke="#F5F7F8" stroke-width="1.5"/>`;
        if (!hit) { boxes.push(bx); o += `<text class="halo" x="${bx[0]}" y="${p.y + 4}">${esc(lab)}</text><text x="${bx[0]}" y="${p.y + 4}">${esc(lab)}</text>`; }
        o += `</g>`;
      });
      el.innerHTML = o + "</svg>";
    };
    draw(); L.reg.redraws.push([el, draw]);
  };
})();
