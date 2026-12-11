/* Lede: the story app. Flow: search -> cost preview -> run -> poll events -> story. Mock mode (?mock=1 or file://) replays built-in sample events. */
(function () {
  "use strict";
  const L = window.Lede, { $, fd, esc, cap, f1, fin, GB, reduced } = L;
  const P = new URLSearchParams(location.search);
  const MOCK = P.get("mock") === "1" || location.protocol === "file:";
  /* typographic quotes around a search, unless the search already carries its own quotes */
  const qt = (q) => (/^".*"$/.test(q.trim()) ? esc(q.trim()) : `&ldquo;${esc(q)}&rdquo;`);
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const isoDay = (d) => d.toISOString().slice(0, 10);
  const addDays = (iso, n) => isoDay(new Date(Date.parse(iso + "T00:00:00Z") + n * 864e5));
  const yesterday = () => isoDay(new Date(Date.now() - 864e5));
  const app = $("#app");

  const S = { view: "landing", q: P.get("q") || "", ticker: (P.get("t") || "").toUpperCase(), days: 60, mode: "end", anchor: "", ptab: P.get("ptab") || "curve", start: "", end: "", est: null, job: null, seq: 0, E: {}, token: 0, optsOpen: false, err: null };
  S.end = yesterday(); S.start = addDays(S.end, -59); S.anchor = S.end;

  /* ---------- data access ---------- */
  async function api(path, opt) {
    let r; try { r = await fetch(path, opt); } catch (e) { return { ok: false, status: 0, data: null }; }
    let data = null; try { data = await r.json(); } catch (e) { /* non-JSON error body */ }
    return { ok: r.ok, status: r.status, data };
  }
  const post = (path, body) => api(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  const detail = (r) => (r.data && r.data.detail) || null;
  const SAMPLE_EV = () => (window.SAMPLE || []).slice();
  const sGet = (t) => (SAMPLE_EV().find((e) => e.type === t) || {}).payload;
  const MOCK_TH = [["ECON_INFLATION", "Economic inflation", 91000], ["ECON_BANKRUPTCY", "Economic bankruptcy", 42000], ["WB_696_PUBLIC_SECTOR", "Public sector", 38000], ["TAX_FNCACT", "Tax roles", 30000], ["ENV_CLIMATECHANGE", "Environment climate change", 22000]];

  /* mirror of bigquery_source.describe_query (the server is the source of truth; this is the offline copy) */
  function describe(q) {
    q = (q || "").trim(); const m = /^(\w+):(.*)$/.exec(q);
    if (m && m[1].toLowerCase() === "theme") { const ok = /^[A-Z0-9_]+$/.test(m[2].trim()); return { mode: "theme", alternatives: ok ? [m[2].trim()] : [], hint: ok ? "articles tagged with this GDELT theme" : "theme names use capital letters, digits and underscores, e.g. theme:ECON_INFLATION" }; }
    const text = m && m[1].toLowerCase() === "url" ? m[2].trim() : q, alts = [], ex = [];
    text.split(/\s+OR\s+/).forEach((p) => { p = p.trim(); const w = p.toLowerCase().match(/[\p{L}\p{N}]+/gu); if (w) { alts.push(w.join(" ")); ex.push(p.length > 1 && p[0] === '"' && p[p.length - 1] === '"'); } });
    if (!alts.length) return { mode: "words", alternatives: [], hint: "type a word or two" };
    if (alts.length > 1) return { mode: "any", alternatives: alts, hint: "any of these; each is matched as whole words" };
    if (ex[0]) return { mode: "phrase", alternatives: alts, hint: "exact phrase, words side by side" };
    return { mode: "words", alternatives: alts, hint: alts[0].includes(" ") ? "words in order, up to 3 words between; wrap in quotes for the exact phrase" : "whole word only, so 'apple' will not match 'pineapple'" };
  }
  async function suggest(q) {
    if (MOCK) { const d = describe(q), w = (d.alternatives[0] || "").toLowerCase().split(" ").filter(Boolean); return { parsed: d, themes: d.alternatives.length && d.mode !== "any" ? MOCK_TH.filter((t) => w.every((x) => t[1].toLowerCase().includes(x))).slice(0, 5).map((t) => ({ theme: t[0], label: t[1], n: t[2] })) : [] }; }
    const r = await api("/suggest?q=" + encodeURIComponent(q));
    if (!r.ok) throw new Error("suggest " + r.status);
    return r.data;
  }
  async function estimate() {
    if (MOCK) {
      await sleep(250);
      if (/invalid!/.test(S.q)) return { ok: false, msg: "That search could not be read. Use letters and digits." };
      const b = sGet("budget"), huge = /huge/i.test(S.q);
      return { ok: true, est: { total_bytes: /free/i.test(S.q) ? 0 : huge ? 9e9 : b.estimate_bytes, needs_confirm: huge, month_used_bytes: b.month_used_bytes, month_budget_bytes: b.month_budget_bytes } };
    }
    const r = await api(`/estimate?query=${encodeURIComponent(S.q)}&start=${S.start}&end=${S.end}`);
    if (!r.ok) return { ok: false, msg: r.status === 0 ? "Could not reach the server. Check your connection and try again." : r.status === 400 && typeof detail(r) === "string" ? "That search could not be read. Use words, numbers, quotes or OR." : "The cost check did not work. Try again in a moment." };
    const e = r.data; e.total_bytes = e.total_bytes != null ? e.total_bytes : e.estimate_bytes || 0;
    return { ok: true, est: e };
  }

  /* ---------- mock event source ---------- */
  function topicData() {
    const base = { meta: sGet("story_meta"), curve: sGet("curve"), life: sGet("lifecycle"), src: sGet("sources"), bud: sGet("budget") };
    const c = base.curve, n = c.dates.length; let s = 7; const rnd = () => ((s = (s * 16807) % 2147483647) / 2147483647);
    const surges = [[9, 0.0007], [27, 0.0011], [41, 0.0006], [58, 0.0009]], share = [];
    for (let i = 0; i < n; i++) { let v = 0.0009 + i * 0.0000045 + (rnd() - 0.5) * 0.00007; surges.forEach(([k, h]) => { if (i >= k) v += h * Math.exp(-(i - k) / 2.2); }); share.push(+v.toFixed(7)); }
    const lo = [], hi = []; for (let i = 0; i < n; i++) { const t = 0.0009 + i * 0.0000045; lo.push(i < 3 ? null : +(t - 0.00014).toFixed(7)); hi.push(i < 3 ? null : +(t + 0.00014).toFixed(7)); }
    const waves = surges.map(([k], j) => ({ start: c.dates[k], peak: c.dates[k], end: c.dates[Math.min(n - 1, k + 6)], height_z: [4.1, 6.3, 3.6, 5.2][j] }));
    return [
      { type: "story_meta", payload: Object.assign({}, base.meta, { kind: "topic", resolution: "day", ticker: null }) },
      { type: "curve", payload: { v: 1, dates: c.dates, share, count: share.map((x, i) => Math.round(x * c.total[i])), total: c.total, band: { lo, hi } } },
      { type: "lifecycle", payload: { v: 1, kind: "topic", stage: "persistent", onset: null, peak: null, peak_share: Math.max.apply(null, share), time_to_peak_days: null, half_life_days: null, waves, tail_share: 0.64, summary: "Always in the news, with four short surges on top of a slow upward drift." } },
      { type: "sources", payload: Object.assign({}, base.src, { n_domains: 233, effective_sources: 24.1, top3_share: 0.31, concentration: "moderate" }) },
      { type: "market", payload: { v: 1, status: "no_ticker", ticker: null, series: [], events: [], stats: null, verdict: "" } },
      { type: "budget", payload: base.bud }, { type: "done", payload: { v: 1, status: "done" } },
    ];
  }
  function mockClusters(tiers) { // remap the fixture's roles and tone onto the sample network's sites
    const f = JSON.parse(JSON.stringify(window.SAMPLE_CLUSTERS)), ids = (sGet("network") || { nodes: [] }).nodes.map((n) => n.id), mp = {};
    f.roles.nodes.forEach((n, i) => { if (i < ids.length) mp[n.id] = ids[i]; });
    f.roles.nodes = f.roles.nodes.filter((n) => mp[n.id]).map((n) => Object.assign(n, { id: mp[n.id] }));
    f.tone.nodes = f.tone.nodes.filter((n) => mp[n.id]).map((n) => Object.assign(n, { id: mp[n.id] }));
    f.window = { start: "2026-10-22", end: "2026-10-24", days: 3 };
    if (!tiers.includes("tone")) { f.tone = { status: "not_loaded", nodes: [], bands: { negative: 0, neutral: 0, positive: 0 }, spread: 0 }; }
    if (!tiers.includes("angles")) { f.angles = { status: "not_loaded", nodes: [], edges: [], clusters: [], low_confidence: false }; }
    return f;
  }
  let mockQueue = [];
  function mockStart() {
    const topic = /climate|policy|topic/i.test(S.q);
    let ev = topic ? topicData() : SAMPLE_EV().filter((e) => e.type !== "done");
    if (!topic) ev.push({ type: "done", payload: { v: 1, status: "done" } });
    ev = ev.map((e) => ({ type: e.type, payload: JSON.parse(JSON.stringify(e.payload)) }));
    ev.forEach((e) => { if (e.type === "story_meta") { e.payload.query = S.q || e.payload.query; e.payload.ticker = S.ticker || (topic ? null : e.payload.ticker); } });
    if (/qwxzv|nothing/i.test(S.q)) { ev = [{ type: "story_meta", payload: Object.assign({}, ev[0].payload, { n_domains: 0 }) }, { type: "done", payload: { v: 1, status: "done" } }]; }
    if (/boom/i.test(S.q)) ev = [{ type: "error", payload: { v: 1, code: "BudgetError", message: "over budget" } }, { type: "done", payload: { v: 1, status: "failed" } }];
    if (!S.ticker && !topic) { const m = ev.find((e) => e.type === "market"); if (m) m.payload = { v: 1, status: "no_ticker", ticker: null, series: [], events: [], stats: null, verdict: "" }; }
    const at = ev.findIndex((e) => e.type === "budget"); const ins = at < 0 ? ev.length - 1 : at;
    if (!topic && ev.some((e) => e.type === "curve")) { ev.splice(ins, 0, { type: "matches", payload: { v: 1, samples: ["reuters.com", "bloomberg.com", "cnbc.com", "wsj.com", "techcrunch.com", "theverge.com", "ft.com"].map((d, i) => ({ domain: d, url: `https://www.${d}/technology/${(S.q || "nvidia").toLowerCase().replace(/\W+/g, "-")}-shares-${i + 1}`, ts: "2026-10-22T0" + (i % 9) + ":00:00" })) } }); }
    if (!topic && ev.some((e) => e.type === "curve")) ev.splice(ev.length - 1, 0, { type: "clusters", payload: mockClusters([]) });
    mockQueue = ev.map((e, i) => ({ seq: i + 1, type: e.type, payload: e.payload }));
  }
  async function fetchEvents(since) {
    if (MOCK) { await sleep(reduced() ? 60 : 200); const out = mockQueue.filter((e) => e.seq > since).slice(0, 2); return out; }
    const r = await api(`/jobs/${S.job}/events?since=${since}`);
    if (!r.ok) throw new Error("events " + r.status);
    return r.data.events;
  }

  /* ---------- event reducer ---------- */
  const KEY = { story_meta: "meta", curve: "curve", lifecycle: "life", sources: "src", market: "mkt", budget: "bud", network: "net", clusters: "clusters", matches: "matches" };
  function ingest(ev) {
    S.seq = Math.max(S.seq, ev.seq);
    if (KEY[ev.type]) S.E[KEY[ev.type]] = ev.payload;
    else if (ev.type === "error") S.err = ev.payload;
    else if (ev.type === "done") S.done = ev.payload.status;
  }
  const hasStory = () => S.E.meta && S.E.curve && S.E.life && S.E.curve.dates && S.E.curve.dates.length > 1;
  const isEmpty = () => !S.E.meta || S.E.meta.n_domains === 0 || (S.E.curve && S.E.curve.count && S.E.curve.count.every((c) => !c));

  /* ---------- views ---------- */
  const optSummary = () => `${fd(S.start)} to ${fd(S.end, 1)} (${L.pl(S.days, "day")})${S.ticker ? ", compared with " + S.ticker : ""}`;
  function searchForm(val) {
    return `<form class="search" id="sf" role="search" novalidate>
      <div class="comb"><div class="field"><input id="q" name="q" type="text" role="combobox" aria-expanded="false" aria-controls="sugg" aria-autocomplete="list" autocomplete="off" autocapitalize="off" spellcheck="false" placeholder="Company, person, topic" aria-label="What do you want to follow?" value="${esc(val)}"><button class="btn" type="submit">Search</button></div>
      <ul id="sugg" class="sugg" role="listbox" aria-label="Search suggestions" hidden></ul></div>
      <p class="formerr" id="ferr" role="alert" hidden></p>
      <div class="optrow"><button class="textbtn" id="optb" type="button" aria-expanded="${S.optsOpen}" aria-controls="opts">Options</button><span class="small" id="optsum">${esc(optSummary())}</span></div>
      <div class="opts" id="opts" ${S.optsOpen ? "" : "hidden"}>
        <label class="of">Stock ticker <input id="t" name="t" maxlength="6" placeholder="Optional, e.g. NVDA" autocomplete="off" value="${esc(S.ticker)}"></label>
        <label class="of">Date range
          <select id="dm"><option value="end"${S.mode === "end" ? " selected" : ""}>Ending on</option><option value="start"${S.mode === "start" ? " selected" : ""}>Starting from</option><option value="mid"${S.mode === "mid" ? " selected" : ""}>Centred on</option></select></label>
        <label class="of">Date <input id="da" type="date" value="${S.anchor}" max="${yesterday()}"></label>
        <label class="of">Days <input id="dn" type="number" min="3" max="730" step="1" value="${S.days}" inputmode="numeric"></label>
        <div class="of presets" role="group" aria-label="Quick lengths">${[30, 60, 90].map((n) => `<button type="button" class="chip" data-d="${n}" aria-pressed="${S.days === n}">${n} days</button>`).join("")}</div>
        <p class="small rangeout" id="rng" aria-live="polite"></p>
      </div></form>`;
  }
  const views = {
    landing() {
      return `<div class="landing"><h1>See how a story rises and fades.</h1>${searchForm(S.q)}
      <p class="tryline"><span>Try</span><button class="linkbtn" type="button" data-try="nvidia" data-tk="NVDA">nvidia</button><button class="linkbtn" type="button" data-try="climate policy">climate policy</button><button class="linkbtn" type="button" data-try='"blue wave" OR "democratic surge"'>&ldquo;blue wave&rdquo; OR &ldquo;democratic surge&rdquo;</button></p>
      <figure class="hero-art"><figcaption>An example result: how often Nvidia appeared in the news from Oct 1 to Dec 9, 2026. You also get who reported it first and whether the stock moved.</figcaption><div class="chart" id="mini"></div></figure></div>`;
    },
    preview() {
      const e = S.est;
      if (!e) return `<div class="screen" aria-busy="true"><h1>Checking the cost of ${qt(S.q)}</h1><div class="skel skel-line"></div><div class="skel skel-bar"></div><p class="small">This check is free. Nothing has run yet.</p></div>`;
      const b = e.total_bytes, used = e.month_used_bytes || 0, tot = e.month_budget_bytes || 3e11, pct = (b / tot) * 100;
      const free = b === 0, need = !!e.needs_confirm;
      return `<div class="screen"><h1>Ready to search for ${qt(S.q)}?</h1>
      <p>${free ? "Everything for this search is already saved on this computer, so it costs <b>nothing</b>." : `This search will scan about <b>${GB(b)} GB</b>, about <b>${pct < 0.01 ? "under 0.01" : pct.toFixed(2)}%</b> of this month&rsquo;s free allowance.`} It covers ${fd(S.start)} to ${fd(S.end, 1)}${S.ticker ? `, compared with ${esc(S.ticker)}` : ""}.</p>
      <div class="allow" role="img" aria-label="${GB(used)} GB used and ${GB(b)} GB for this search, out of ${GB(tot)} GB"><div class="allowbar"><i class="u" style="width:${Math.max(0.5, (used / tot) * 100)}%"></i><i class="t" style="left:${(used / tot) * 100}%;width:max(${pct}%,3px)"></i></div>
      <div class="allowkey"><span style="--c:#5B6772">Used so far: ${GB(used)} of ${GB(tot)} GB</span><span style="--c:#1C4FB8">This search: ${GB(b)} GB</span></div></div>
      ${need ? `<div class="note err" role="alert"><b>This is a large search.</b> It is above the usual size, so it needs your confirmation before it runs.</div>` : ""}
      <div class="row"><button class="btn" id="run" type="button">${need ? `Confirm and run (${GB(b)} GB)` : "Run search"}</button><button class="btn ghost" id="cancel" type="button">Cancel</button></div>
      <p class="small">Nothing runs until you choose ${need ? "Confirm and run" : "Run search"}.</p></div>`;
    },
    loading() {
      return `<div class="screen" aria-live="polite"><h1>Reading the news about ${qt(S.q)}</h1><p>This usually takes under a minute.</p>
      <div class="pbar" role="progressbar" aria-label="Progress" aria-valuemin="0" aria-valuemax="4" aria-valuenow="0"><i id="pb"></i></div>
      <figure class="ghost" id="ghost"></figure><ol class="steps" id="steps"></ol></div>`;
    },
    empty() {
      return `<div class="screen"><h1>Nothing found for ${qt(S.q)}</h1><p>No articles between ${fd(S.start)} and ${fd(S.end, 1)} mention it often enough to draw a curve.</p>
      <div class="note"><b>Try one of these.</b> Check the spelling. Use a shorter or more common phrase, such as a company name instead of a product code. Search a name people actually use in headlines. Searches match whole words, so &ldquo;apple&rdquo; will not find &ldquo;pineapple&rdquo;.</div>${searchForm(S.q)}</div>`;
    },
    error() {
      const er = S.err || {}, codes = {
        ConfirmRequired: ["This search is bigger than the usual limit.", "It needs your confirmation first, and nothing was scanned."],
        BudgetError: ["This search would go over the free allowance.", "It was stopped before anything was scanned, so nothing was used. Try a shorter date range or a more specific search."],
        NetworkError: ["We could not reach the server.", "Your connection may have dropped. Nothing you typed is lost."],
      }, c = codes[er.code] || ["The search did not finish.", "The analysis stopped before it could return a result, so there is nothing to show yet."];
      return `<div class="screen"><h1>${c[0]}</h1><p>${c[1]}</p>
      <div class="note err"><b>What to do.</b> ${er.code === "ConfirmRequired" ? "Review the size and confirm, or narrow the search." : er.code === "BudgetError" ? "Edit the search, or try again next month when the allowance resets." : "Try again in a moment. If it stops again, search a narrower phrase."}</div>
      <div class="row"><button class="btn" id="retry" type="button">${er.code === "ConfirmRequired" ? "Review and confirm" : "Try again"}</button><button class="btn ghost" id="edit" type="button">Edit search</button></div></div>`;
    },
  };

  /* ---------- story page ---------- */
  function matchesHTML(E) {
    const m = E.matches && E.matches.samples || [];
    const ok = m.filter((s) => /^https?:\/\//i.test(s.url));
    if (!ok.length) return "";
    const li = (s) => { let u = s.url.replace(/^https?:\/\/(www\.)?/i, ""); if (u.length > 74) u = u.slice(0, 73) + "…"; return `<li><a href="${esc(s.url)}" target="_blank" rel="noopener noreferrer">${esc(u)}<span class="sr"> (opens in a new tab)</span></a></li>`; };
    return `<aside class="matched" aria-labelledby="h-match"><h2 id="h-match">What matched</h2><ul>${ok.slice(0, 4).map(li).join("")}</ul>${ok.length > 4 ? `<details class="tbl"><summary>Show ${ok.length - 4} more examples</summary><ul>${ok.slice(4).map(li).join("")}</ul></details>` : ""}
      <p class="small">If these are not what you meant, <button type="button" class="linkbtn" id="refine">refine your search</button>.</p></aside>`;
  }
  const netOkOf = (E) => !!(E.net && E.net.nodes && E.net.nodes.length >= 3);
  const PTABS = [["curve", "Attention"], ["src", "Who covered it first"], ["mkt", "Market"]];
  const STAGES = ["rising", "peaked", "fading", "flat", "persistent"];
  function storyHTML(E) {
    const M = E.meta, Lf = E.life, S0 = E.src || {}, C = E.curve, topic = M.kind === "topic", Q = cap(M.query);
    const n = C.dates.length, v = C.share.map((s) => (fin(s) ? s : 0) * 1e4), hasPeak = !!Lf.peak;
    const head = topic ? `${Q} keeps coming back${(Lf.waves || []).length ? `, with ${L.pl(Lf.waves.length, "surge")}` : ""}.` : ({
      fading: hasPeak ? `${Q} peaked on ${fd(Lf.peak)} and has been fading since.` : `${Q} has been fading.`, peaked: hasPeak ? `${Q} peaked on ${fd(Lf.peak)}.` : `${Q} has peaked.`, rising: `${Q} is still rising.`, flat: `${Q} shows no clear surge.`, persistent: `${Q} stays in the news.` })[Lf.stage] || `${Q} over time.`;
    const word = { broad: "Broad", moderate: "Moderate", concentrated: "Concentrated" }[S0.concentration] || "Unknown";
    const fact = (t, val, sub) => `<div class="fact"><dt>${t}</dt><dd class="v">${val}</dd><dd class="s">${sub}</dd></div>`;
    const srcFact = fact("Source breadth", word, `${L.pl(S0.n_domains || 0, "site")}.${fin(S0.top3_share) ? ` The top three account for ${Math.round(S0.top3_share * 100)}% of coverage.` : ""}`);
    let facts;
    if (!topic) {
      const t = Lf.time_to_peak_days;
      facts = fact("Peak", hasPeak ? fd(Lf.peak) : "None clear", hasPeak ? `${f1((Lf.peak_share || 0) * 1e4)} mentions per 10,000 articles` : "No single day stands out") +
        fact("Time to peak", !fin(t) ? "Not clear" : t === 0 ? "Same day" : L.pl(t, "day"), !fin(t) ? "There is no clear build-up" : t === 0 ? "No slow build-up; it hit all at once" : "From first rise to the top") +
        fact("Half-life", !fin(Lf.half_life_days) ? "Not yet" : L.pl(Lf.half_life_days, "day"), !fin(Lf.half_life_days) ? "Attention has not halved yet" : "Time for attention to fall by half") + srcFact;
    } else {
      const k = Math.max(3, Math.min(28, Math.floor(n / 3))), a = v.slice(0, k).reduce((p, q) => p + q, 0) / k, b = v.slice(n - k).reduce((p, q) => p + q, 0) / k, tr = a ? Math.round(((b - a) / a) * 100) : 0, ws = Lf.waves || [];
      let big = ws[0]; ws.forEach((w) => { if (w.height_z > big.height_z) big = w; });
      facts = fact("Surges", String(ws.length), "Short jumps well above the normal range") + fact("Biggest surge", big ? fd(big.peak) : "None", big ? `${f1(v[C.dates.indexOf(big.peak)] || 0)} mentions per 10,000 articles` : "No clear jump") +
        fact("Trend", (tr >= 0 ? "Up " : "Down ") + Math.abs(tr) + "%", `Last ${L.pl(k, "day")} compared with the first ${k}`) + srcFact;
    }
    const stages = `<ul class="stages" aria-label="Stage"><li class="lbl">Stage</li>${STAGES.map((s) => `<li${s === Lf.stage ? ' aria-current="true"' : ""}>${cap(s)}</li>`).join("")}</ul>`;
    const meta = `<p class="meta"><span>Search: ${esc(M.query)}</span><span>${fd(M.span.start)} to ${fd(M.span.end, 1)}</span>${M.ticker ? `<span>Compared with ${esc(M.ticker)}</span>` : ""}</p>`;
    const curveTitle = topic ? "How steady is the attention, and when did it jump?" : "How big did it get, and how fast did it fade?";
    const curveNote = topic ? "Blue is the share of all news that mentions it. Dots mark each surge; the dashed line is the overall trend." : "Blue is the share of all news articles that mention it. The shaded strip is its normal range. Brackets below show each wave." + (netOkOf(E) ? " Click a day to replay it below." : "");
    const mk = E.mkt || { status: "no_ticker" }; let market;
    const rows = mk.status === "ok" ? L.marketRows(E) : [];
    if (mk.status === "ok" && rows.length > 1) {
      const parts = String(mk.verdict || "").split(/(?<=\.)\s+/);
      market = `<p class="verdict">${esc(cap(parts[0]))}<small>${esc(cap(parts.slice(1).join(" ")))} ${mk.stats && mk.stats.underpowered ? "With this few surges the result is a description, not a finding." : ""}</small></p><div class="chart" id="mchart"></div><div id="mtable"></div>`;
    } else if (mk.status === "no_ticker") {
      market = `<div class="nomarket"><p>No stock is attached to this search. Add a ticker to see whether trading volume and price moved with the news.</p><form class="opt" id="addt"><label>Ticker <input id="tk" maxlength="6" placeholder="NVDA" autocomplete="off"></label><button class="btn ghost" type="submit">Add and re-run</button></form></div>`;
    } else market = `<div class="nomarket"><p>Market data for ${esc(mk.ticker || "this ticker")} is not available right now. The attention results above are unaffected.</p></div>`;
    const netOk = E.net && E.net.nodes && E.net.nodes.length >= 3;
        const netBlock2 = netOk ? `<div class="tabs" role="tablist" aria-label="Network views"><button role="tab" type="button" id="tab-replay" aria-selected="true" aria-controls="pane-replay">Spread over time</button><button role="tab" type="button" id="tab-angles" aria-selected="false" aria-controls="pane-angles" tabindex="-1">Angles</button></div>
        <div role="tabpanel" id="pane-replay" aria-labelledby="tab-replay">${L.netHTML(E)}</div>
        <div role="tabpanel" id="pane-angles" aria-labelledby="tab-angles" hidden><div id="angbox"></div></div>` : `<p class="note netnone">Not enough coverage to draw the network for this search. The list below still ranks the sites that tended to be early.</p>`;
    const b = E.bud, cost = b ? `<p class="small cost">${b.billed_bytes > 0 ? `This search scanned ${GB(b.billed_bytes)} GB.` : "Nothing new was scanned: this was already saved on this computer."} Used this month: ${GB(b.month_used_bytes)} of ${GB(b.month_budget_bytes)} GB of the free allowance.</p>` : "";
    return `<article class="story" data-kind="${M.kind}">
      <div class="head"><h1>${esc(head)}</h1><p class="dek">${esc(cap(Lf.summary || ""))}</p>${stages}${meta}${matchesHTML(E)}<dl class="facts">${facts}</dl></div>
      <div class="ptabs" role="tablist" aria-label="Story sections">${PTABS.map(([k, t]) => `<button role="tab" type="button" id="ptab-${k}" aria-selected="${k === S.ptab}" aria-controls="pg-${k}" tabindex="${k === S.ptab ? 0 : -1}">${t}</button>`).join("")}</div>
      <div role="tabpanel" id="pg-curve" aria-labelledby="ptab-curve"${S.ptab === "curve" ? "" : " hidden"}><section class="sec" aria-labelledby="h-curve"><header><h2 id="h-curve">${curveTitle}</h2><p>${curveNote}</p></header><div><p class="small" style="margin-bottom:6px">Mentions per 10,000 articles, by day</p><div class="chart" id="cchart"></div><div class="chart" id="bchart" style="margin-top:6px"></div><p class="small cnote" id="cnote" role="status"></p><div id="ctable"></div></div></section>
      </div><div role="tabpanel" id="pg-src" aria-labelledby="ptab-src"${S.ptab === "src" ? "" : " hidden"}><section class="sec" aria-labelledby="h-src"><header><h2 id="h-src">Who shows it first?</h2><p>${netOkOf(E) ? "Replay the first hours of the surge and watch the story spread from site to site. Colour the sites by role or tone, or switch to Angles to see who writes about what." : "Sites whose coverage tends to appear early, and how widely the story spread."}</p></header><div>${netBlock2}${L.sourcesHTML(E)}</div></section>
      </div><div role="tabpanel" id="pg-mkt" aria-labelledby="ptab-mkt"${S.ptab === "mkt" ? "" : " hidden"}><section class="sec" aria-labelledby="h-mkt"><header><h2 id="h-mkt">Did the market react?</h2><p>Price, attention and trading volume share one time axis, so you can compare them by eye.</p></header><div>${market}</div></section></div>${cost}</article>`;
  }

  function mountStory(E) {
    L.resetCharts();
    const topic = E.meta.kind === "topic", C = E.curve, n = C.dates.length;
    L.mount($("#cchart"), (W) => L.curveSVG(W, E, topic));
    L.mount($("#bchart"), (W) => L.breadthSVG(W, E));
    L.linkHover($("#cchart"), n, (i) => `<b>${fd(C.dates[i], 1)}</b><br>${f1((C.share[i] || 0) * 1e4)} per 10,000 articles<br>${(C.count[i] || 0).toLocaleString("en-US")} articles`, 14, (H) => H - 84);
    L.linkHover($("#bchart"), n, (i) => { const b = (E.src.breadth_by_day || [])[i]; return `<b>${fd(C.dates[i], 1)}</b>` + (b ? `<br>${L.pl(b.domains, "site")} covering it` : ""); }, 0, (H) => H - 4);
    $("#ctable").innerHTML = L.tableHTML(["Date", "Per 10,000 articles", "Articles"], C.dates.map((d, i) => [fd(d, 1), f1((C.share[i] || 0) * 1e4), (C.count[i] || 0).toLocaleString("en-US")]));
    const mb = $("#moreb"); if (mb) mb.onclick = () => { const o = $("#lag").classList.toggle("open"); mb.setAttribute("aria-expanded", o); mb.textContent = o ? "Show fewer" : "Show all " + E.src.breakers.length; };
    const rf = $("#refine"); if (rf) rf.onclick = () => go("landing");
    const at = $("#addt"); if (at) at.onsubmit = (e) => { e.preventDefault(); const t = $("#tk").value.trim().toUpperCase(); if (!t) { $("#tk").focus(); return; } S.ticker = t; S.est = null; go("preview"); loadEstimate(); };
    if (E.mkt && E.mkt.status === "ok" && L.marketRows(E).length > 1) {
      const el = $("#mchart"), rows = L.marketRows(E), by = {}; rows.forEach((r) => (by[r.i] = r));
      L.mount(el, (W) => L.marketSVG(W, E));
      L.linkHover(el, n, (i) => { const r = by[i]; return `<b>${fd(C.dates[i], 1)}</b>` + (r ? `<br>Close $${r.close.toFixed(2)}<br>Volume ${fin(r.abn_volume) ? r.abn_volume.toFixed(2) + "x usual" : "not available"}` : "<br>Market closed") + `<br>${f1((C.share[i] || 0) * 1e4)} per 10,000 articles`; }, 20, (H) => H - 28);
      $("#mtable").innerHTML = L.tableHTML(["Date", "Close (US$)", "Volume vs usual"], rows.map((r) => [fd(r.date, 1), r.close.toFixed(2), fin(r.abn_volume) ? r.abn_volume.toFixed(2) + "x" : "n/a"]));
    }
    if (netOkOf(E)) mountNetworkParts(E);
    const pk = PTABS.map((p) => p[0]), showP = (k) => { S.ptab = k; pk.forEach((x) => { $("#ptab-" + x).setAttribute("aria-selected", x === k); $("#ptab-" + x).tabIndex = x === k ? 0 : -1; $("#pg-" + x).hidden = x !== k; }); window.dispatchEvent(new Event("resize")); };
    pk.forEach((k) => ($("#ptab-" + k).onclick = () => showP(k)));
    $(".ptabs").onkeydown = (e) => { const i = pk.indexOf(S.ptab), d = e.key === "ArrowRight" ? 1 : e.key === "ArrowLeft" ? -1 : 0; if (d) { e.preventDefault(); const k = pk[(i + d + pk.length) % pk.length]; showP(k); $("#ptab-" + k).focus(); } };
    if (S.ptab !== "curve") window.dispatchEvent(new Event("resize"));
  }

  /* ---------- clusters: colour by role/tone, angles ---------- */
  const CL = { mode: "role", tab: "replay", est: {}, busy: {}, msg: {}, days: 3, start: null };
  const cur = () => S.E.clusters || null;
  const win = () => { const c = cur(); return c && c.window ? c.window : { start: S.E.life.onset || S.E.meta.span.start, days: 3 }; };
  async function clusterEstimate(tier) {
    const w = { days: CL.days, start: CL.start || win().start };
    CL.est[tier] = null; renderClusterBoxes();
    let r;
    if (MOCK) { await sleep(120); const per = tier === "tone" ? 57.3e6 : 343.7e6; r = { ok: true, data: { window: { start: w.start, days: w.days }, total_bytes: Math.round(per * w.days), new_days: w.days, cached_days: 0, needs_confirm: /huge/i.test(S.q) && tier === "angles", tier } }; if (CL.loaded && CL.loaded[tier] === w.days + w.start) r.data.total_bytes = 0; }
    else r = await api(`/clusters/estimate?job_id=${S.job}&tier=${tier}&days=${w.days}&start=${w.start}`);
    CL.est[tier] = r.ok ? r.data : { error: typeof detail(r) === "string" ? detail(r) : "The cost check failed." };
    renderClusterBoxes();
  }
  async function clusterLoad(tier, confirm) {
    const w = { days: CL.days, start: CL.start || win().start }, e = CL.est[tier];
    CL.busy[tier] = true; CL.msg[tier] = ""; renderClusterBoxes();
    let r;
    if (MOCK) {
      await sleep(400);
      if (e && e.needs_confirm && !confirm) r = { ok: false, status: 409, data: { detail: { needs_confirm: true, estimate: e } } };
      else { const tiers = [tier].concat(cur() && cur().tone.status === "ok" ? ["tone"] : [], cur() && cur().angles.status === "ok" ? ["angles"] : []); const c = mockClusters(tiers); c.window = { start: w.start, end: addDays(w.start, w.days - 1), days: w.days }; S.seq++; S.E.clusters = c; CL.loaded = Object.assign(CL.loaded || {}, { [tier]: w.days + w.start }); r = { ok: true, data: {} }; }
    } else {
      r = await post(`/stories/${S.job}/clusters`, { tier, days: w.days, start: w.start, confirm_bytes: confirm ? e.total_bytes : undefined });
      if (r.ok) { const evs = await fetchEvents(S.seq); const before = S.err; S.err = null; evs.forEach(ingest); if (S.err) { CL.msg[tier] = friendly(S.err); S.err = before; } }
    }
    CL.busy[tier] = false;
    if (r.status === 409) { CL.est[tier] = Object.assign({}, r.data.detail.estimate, { needs_confirm: true }); CL.msg[tier] = "This is above the usual size, so please confirm."; }
    else if (!r.ok) CL.msg[tier] = typeof detail(r) === "string" ? detail(r) : "That did not load. Nothing was lost; try again.";
    if (L.replay) L.replay.refresh();
    if (r.ok && !CL.msg[tier]) clusterEstimate(tier); else renderClusterBoxes(); // after a load the same window costs nothing: say so
  }
  const friendly = (er) => (er.code === "BudgetError" ? "That would go over this month's free allowance, so it was not run." : er.code === "ConfirmRequired" ? "That needs confirmation first." : "That did not finish: " + (er.message || "unknown error"));
  const costLine = (tier, e) => {
    if (!e) return `<span class="small">Checking the cost (free)…</span>`;
    if (e.error) return `<span class="small">${esc(e.error)}</span>`;
    return e.total_bytes === 0 ? "already saved on this computer, free" : `about ${GB(e.total_bytes)} GB`;
  };
  const wlabel = () => { const w = win(), d = CL.days || w.days || 3; return `${d} ${d === 1 ? "day" : "days"} from ${fd(CL.start || w.start)}`; };
  function loadButton(tier, label) {
    const e = CL.est[tier], busy = CL.busy[tier], need = e && e.needs_confirm;
    return `<div class="loadrow"><button class="btn sm" type="button" data-load="${tier}" ${!e || e.error || busy ? "disabled" : ""}>${busy ? "Loading…" : need ? `Confirm and load (${GB(e.total_bytes)} GB)` : `${label}${e && !e.error ? ` (${e.total_bytes === 0 ? "free, already saved" : "about " + GB(e.total_bytes) + " GB"})` : ""}`}</button>${!e || e.error ? costLine(tier, e) : ""}</div>${CL.msg[tier] ? `<p class="small lowc" role="status">${esc(CL.msg[tier])}</p>` : ""}`;
  }
  function renderClusterBoxes() {
    const c = cur(), box = $("#colorctl"); if (!box || !c) return;
    const tn = c.tone || { status: "not_loaded" };
    let body = "";
    if (CL.mode === "role") {
      const k = c.roles.counts || {};
      body = L.legendHTML("role") + `<p class="small">${L.pl(k.breaker || 0, "early breaker")}, ${L.pl(k.fast || 0, "fast follower")}, ${L.pl(k.late || 0, "late amplifier")}, ${L.pl(k.oneoff || 0, "one-off")} across the first ${L.pl(Math.max(1, Math.round((((c.roles.window || {}).hours) || 72) / 24)), "day")} of the surge. This colouring is free.</p>`;
    } else if (tn.status === "ok") {
      body = L.legendHTML("tone") + `<p class="small">Tone is how negative or positive each site&rsquo;s wording is, compared with the other sites. It covers ${L.pl(c.window.days, "day")} from ${fd(c.window.start)}. Sites with fewer than 3 articles in that window are not rated.</p>`;
    } else if (tn.status === "low_confidence") {
      body = `<p class="note">Too few articles in ${L.pl(c.window.days, "day")} to say how sites word it. Use the Angles tab to pick a longer window (up to 7 days), then load tone again.</p>`;
    } else {
      body = `<p class="small">Tone needs one extra look at the news (${esc(wlabel())}). Nothing is loaded until you ask.</p>${loadButton("tone", "Load tone for " + (CL.days || 3) + " days")}`;
    }
    $("#colorbody").innerHTML = body;
    const ab = $("#angbox"); if (ab) {
      const a = c.angles || { status: "not_loaded" }, w = win(), sp = S.E.meta.span;
      const picker = `<div class="picker"><label class="of">Days <select id="cdays" aria-label="Number of days">${[1, 2, 3, 4, 5, 6, 7].map((d) => `<option value="${d}" ${d === (CL.days || 3) ? "selected" : ""}>${d}</option>`).join("")}</select></label>
        <label class="of">Starting <input type="date" id="cstart" value="${CL.start || w.start}" min="${sp.start}" max="${sp.end}"></label><span class="small">Default: 3 days from the surge onset. At most 7 days.</span></div>`;
      let st = "";
      if (a.status === "ok" && a.nodes.length) st = L.anglesHTML(a);
      else if (a.status === "low_confidence") st = `<p class="note">Not enough articles in this window to compare what sites wrote about. Try a longer window, up to 7 days.</p>`;
      const intro = a.status === "ok" ? `<p class="small">Showing ${L.pl(c.window.days, "day")} from ${fd(c.window.start)}. Pick another window to load a different one.</p>` : `<p>Angles groups sites by the sub-topics they write about, such as markets, policy or technology. It needs one extra look at the news, so nothing loads until you ask.</p>`;
      const keep = document.activeElement && document.activeElement.id;
      ab.innerHTML = intro + picker + loadButton("angles", "Load angles for " + (CL.days || 3) + " days") + st;
      if (a.status === "ok" && a.nodes.length) L.mountAngles(a);
      $("#cdays").onchange = (e) => { CL.days = +e.target.value; clusterEstimate("angles"); };
      $("#cstart").onchange = (e) => { if (e.target.value) { CL.start = e.target.value; clusterEstimate("angles"); } };
      if (keep && $("#" + keep)) $("#" + keep).focus({ preventScroll: true });
    }
    document.querySelectorAll("[data-load]").forEach((b) => (b.onclick = () => clusterLoad(b.dataset.load, !!(CL.est[b.dataset.load] && CL.est[b.dataset.load].needs_confirm))));
  }
  function mountNetworkParts(E) {
    const N = E.net, dates = E.curve.dates; CL.mode = P.get("color") === "tone" ? "tone" : "role"; CL.tab = "replay"; CL.est = {}; CL.busy = {}; CL.msg = {}; CL.days = (cur() && cur().window && cur().window.days) || 3; CL.start = null; CL.loaded = null;
    $("#colorctl").innerHTML = `<div class="seg" role="radiogroup" aria-labelledby="cby"><span id="cby" class="seglbl">Colour by</span><button type="button" role="radio" data-m="role" aria-checked="true">Role</button><button type="button" role="radio" data-m="tone" aria-checked="false">Tone</button></div><div id="colorbody"></div>`;
    const net = L.mountReplay(E, cur);
    const setMode = (m) => { CL.mode = m; document.querySelectorAll("#colorctl [role=radio]").forEach((b) => b.setAttribute("aria-checked", b.dataset.m === m)); net.setColor(m); renderClusterBoxes(); if (m === "tone" && cur() && cur().tone.status === "not_loaded" && !CL.est.tone) clusterEstimate("tone"); };
    document.querySelectorAll("#colorctl [role=radio]").forEach((b) => (b.onclick = () => setMode(b.dataset.m)));
    $("#colorctl").onkeydown = (e) => { if (e.key === "ArrowRight" || e.key === "ArrowLeft") { e.preventDefault(); const nb = CL.mode === "role" ? "tone" : "role"; setMode(nb); $(`#colorctl [data-m=${nb}]`).focus(); } };
    const tabs = ["replay", "angles"], showTab = (t) => { CL.tab = t; tabs.forEach((k) => { $("#tab-" + k).setAttribute("aria-selected", k === t); $("#tab-" + k).tabIndex = k === t ? 0 : -1; $("#pane-" + k).hidden = k !== t; }); if (t === "angles") { renderClusterBoxes(); if (cur() && !CL.est.angles) clusterEstimate("angles"); } };
    tabs.forEach((k) => ($("#tab-" + k).onclick = () => showTab(k)));
    $(".tabs:not(.ptabs)").onkeydown = (e) => { if (e.key === "ArrowRight" || e.key === "ArrowLeft") { e.preventDefault(); const nt = CL.tab === "replay" ? "angles" : "replay"; showTab(nt); $("#tab-" + nt).focus(); } };
    const dsel = (i) => { const ds = i * 24, note = $("#cnote"), d0 = net.d0; if (ds + 24 <= d0 || ds >= d0 + N.hours) { note.textContent = `${fd(dates[i], 1)} is outside the replay, which covers ${fd(N.window.start.slice(0, 10))} to ${fd(N.window.end.slice(0, 10))}. Click a day inside the grey band.`; return; } const hh = Math.max(0, ds - d0); net.setH(hh); note.innerHTML = `Replay moved to hour ${hh}, ${esc(net.when(hh))}. <a href="#net">Go to the replay</a>`; note.querySelector("a").onclick = (e) => { e.preventDefault(); $("#ptab-src").click(); }; };
    L.reg.onPick = dsel;
    renderClusterBoxes();
    if (P.get("tab") === "angles") showTab("angles");
    if (CL.mode === "tone") setMode("tone");
  }

  /* ---------- loading screen ---------- */
  const STEP_EVENTS = ["curve", "lifecycle", "sources", "market"];
  function stepLabels() { return ["Counting how often it appears", "Locating the surges", "Finding which sites reported it first", S.ticker ? "Comparing with the stock market" : "Putting the page together"]; }
  function ghostSVG(k, curve) {
    const W = 560, H = 130;
    if (!curve) return `<svg viewBox="0 0 ${W} ${H}" aria-hidden="true"><line x1="0" x2="${W}" y1="${H - 6}" y2="${H - 6}" stroke="#121C26"/><path class="skelpath" d="M2,${H - 8}L${W - 2},${H - 8}" fill="none" stroke="#9AA6B0" stroke-width="2" stroke-dasharray="6 6"/></svg>`;
    const c = curve, n = c.dates.length, m = Math.max.apply(null, c.share.map((s) => (fin(s) ? s : 0)).concat([1e-12])) * 1.1, x = (i) => 2 + (i * (W - 4)) / (n - 1), y = (v) => H - 6 - ((H - 16) * (fin(v) ? v : 0)) / m;
    return `<svg viewBox="0 0 ${W} ${H}" aria-hidden="true"><defs><clipPath id="cp"><rect class="sweep" x="0" y="0" width="${W}" height="${H}"/></clipPath></defs><line x1="0" x2="${W}" y1="${H - 6}" y2="${H - 6}" stroke="#121C26"/><path d="M${c.share.map((v, i) => x(i).toFixed(1) + "," + y(v).toFixed(1)).join("L")}" fill="none" stroke="#1C4FB8" stroke-width="2" clip-path="url(#cp)"/></svg>`;
  }
  function paintLoading(shown, hasCurve) {
    const st = stepLabels();
    $("#steps").innerHTML = st.map((s, i) => `<li class="${i < shown ? "done" : i === shown ? "now" : ""}"><span class="s">${i < shown ? "Done" : i === shown ? "Now" : ""}</span><span>${s}</span></li>`).join("");
    const pb = $("#pb"); pb.style.transform = `scaleX(${Math.min(1, ((shown + 0.5) * 20 + 6) / 100)})`; pb.parentNode.setAttribute("aria-valuenow", shown);
    const g = $("#ghost"); if (hasCurve && !g.dataset.drawn) { g.dataset.drawn = "1"; g.innerHTML = ghostSVG(0, S.E.curve); }
  }
  async function runLoading(token) {
    const target = () => STEP_EVENTS.filter((t) => S.E[KEY[t]]).length;
    let shown = 0, finished = false;
    $("#ghost").innerHTML = ghostSVG(0, null); paintLoading(0, false);
    const ticker = (async () => { // steps advance at a readable pace even when the events arrive in one batch
      while (token === S.token) {
        const tg = finished ? 4 : target();
        if (shown < tg) { shown++; paintLoading(shown, !!S.E.curve); await sleep(reduced() ? 120 : 260); }
        else if (finished) return;
        else { paintLoading(shown, !!S.E.curve); await sleep(80); }
      }
    })();
    let fails = 0;
    while (token === S.token && !finished) {
      try {
        const evs = await fetchEvents(S.seq); fails = 0; evs.forEach(ingest);
        if (S.done) finished = true; else if (!evs.length) await sleep(MOCK ? 50 : 700);
      } catch (e) { if (++fails > 5) { S.err = { code: "NetworkError" }; S.done = "failed"; finished = true; } else await sleep(900); }
    }
    await ticker; if (token !== S.token) return;
    await sleep(reduced() ? 0 : 200);
    if (S.err && !hasStory()) go("error"); else if (S.done === "failed" && !hasStory()) go("error"); else if (!hasStory() || isEmpty()) go("empty"); else go("story");
  }

  /* ---------- navigation ---------- */
  function go(view, opt) {
    S.token++; S.view = view; L.resetCharts(); const t = S.token;
    document.title = view === "story" && S.E.meta ? `${cap(S.E.meta.query)} - Lede` : "Lede";
    app.innerHTML = views[view] ? views[view]() : views.landing();
    if (view === "story") app.innerHTML = storyHTML(S.E);
    $("#newsearch").hidden = view === "landing";
    if (!(opt && opt.noPush) && history.pushState && !MOCK) history.pushState({ v: view }, "");
    if (view === "landing" || view === "empty") wireSearch(opt && opt.err);
    if (view === "landing") L.mount($("#mini"), (W) => miniCurve(W));
    if (view === "preview") wirePreview();
    if (view === "loading") runLoading(t);
    if (view === "error") { $("#retry").onclick = () => { if (S.err && S.err.code === "ConfirmRequired") { S.est = null; go("preview"); loadEstimate(); } else startRun(); }; $("#edit").onclick = () => go("landing"); }
    if (view === "story") mountStory(S.E);
    if (!(opt && opt.quiet)) { app.focus({ preventScroll: true }); if (view !== "story" || !opt) window.scrollTo(0, 0); }
  }
  window.addEventListener("popstate", () => go("landing", { noPush: true, quiet: true }));
  $("#newsearch").onclick = (e) => { e.preventDefault(); go("landing"); };
  $(".mark").onclick = (e) => { e.preventDefault(); go("landing"); };

  function miniCurve(W) {
    const c = sGet("curve"), lf = sGet("lifecycle"); if (!c) return "";
    const n = c.dates.length, H = 150, v = c.share.map((s) => s * 1e4), mx = Math.max.apply(null, v) * 1.1, x = (i) => (i * (W - 4)) / (n - 1) + 2, y = (q) => H - 22 - (q / mx) * (H - 44);
    let ln = ""; v.forEach((q, i) => { ln += (i ? "L" : "M") + x(i).toFixed(1) + "," + y(q).toFixed(1); });
    const pk = c.dates.indexOf(lf.peak);
    return `<svg viewBox="0 0 ${W} ${H}" width="${W}" height="${H}" role="img" aria-label="Example attention curve with one sharp peak on Oct 22" style="display:block;overflow:visible"><path d="${ln}L${x(n - 1)},${y(0)}L${x(0)},${y(0)}Z" fill="#1C4FB8" fill-opacity=".13"/><path d="${ln}" fill="none" stroke="#1C4FB8" stroke-width="2"/><line x1="0" x2="${W}" y1="${y(0)}" y2="${y(0)}" stroke="#121C26"/><circle cx="${x(pk)}" cy="${y(v[pk])}" r="5" fill="#1C4FB8" stroke="#F5F7F8" stroke-width="2"/><text x="${x(pk) - 12}" y="${y(v[pk]) + 5}" text-anchor="end" style="font:600 14px 'Instrument Sans',sans-serif;fill:#121C26">Peak, Oct 22</text>${L.monthTicks(c.dates, x, y(0)).replace(/<text /g, "<text style=\"font:400 12.5px 'Instrument Sans',sans-serif;fill:#44515E\" ")}</svg>`;
  }

  /* ---------- search form ---------- */
  function wireSearch(err) {
    const f = $("#sf"), q = $("#q"), box = $("#sugg"), ferr = $("#ferr"); let items = [], active = -1, timer = 0, rid = 0;
    const setErr = (m) => { ferr.textContent = m || ""; ferr.hidden = !m; };
    if (err) setErr(err);
    const closeBox = () => { box.hidden = true; q.setAttribute("aria-expanded", "false"); q.removeAttribute("aria-activedescendant"); active = -1; };
    const mark = () => { items.forEach((it, i) => { it.el.setAttribute("aria-selected", i === active); it.el.classList.toggle("act", i === active); }); if (active >= 0) q.setAttribute("aria-activedescendant", items[active].el.id); else q.removeAttribute("aria-activedescendant"); };
    function paint(d) {
      const p = d.parsed, alts = p.alternatives || [], themes = (d.themes || []).slice(0, 5);
      const what = p.mode === "theme" ? `the theme <b>${esc(alts[0] || "")}</b>` : p.mode === "phrase" ? `the exact phrase <b>${esc(alts[0])}</b>` : p.mode === "any" ? alts.map((a) => `<b>${esc(a)}</b>`).join(" or ") : `<b>${esc(alts[0] || "")}</b>`;
      let h = `<li role="option" id="sg0" class="sgmain" data-q=""><span class="sglab">${p.mode === "theme" ? "Search" : "Search articles about:"}</span> ${alts.length ? what : "<i>nothing readable yet</i>"}<small class="sghint">${esc(p.hint || "")}</small></li>`;
      if (themes.length) h += `<li role="presentation" class="sghead">Matching themes</li>` + themes.map((t, i) => `<li role="option" id="sg${i + 1}" data-q="theme:${esc(t.theme)}"><span class="sglab">Theme</span> ${esc(t.label)}<small class="sghint">Search everything tagged ${esc(t.theme)}</small></li>`).join("");
      h += `<li role="presentation" class="sgtip"><b>Tip</b> Put quotes around words for the exact phrase, or OR between ideas: &ldquo;blue wave&rdquo; OR &ldquo;democratic surge&rdquo;.</li>`;
      box.innerHTML = h; box.hidden = false; q.setAttribute("aria-expanded", "true");
      items = Array.from(box.querySelectorAll("[role=option]")).map((el) => ({ el, q: el.dataset.q })); active = -1; mark();
    }
    function onInput() {
      clearTimeout(timer); setErr("");
      const v = q.value; if (!v.trim()) { rid++; closeBox(); return; }
      timer = setTimeout(async () => { const my = ++rid; try { const d = await suggest(v); if (my === rid && document.activeElement === q) paint(d); } catch (e) { if (my === rid) closeBox(); } }, 180);
    }
    q.addEventListener("input", onInput);
    q.addEventListener("focus", () => { if (q.value.trim() && box.hidden) onInput(); });
    q.addEventListener("keydown", (e) => {
      if (e.key === "ArrowDown" || e.key === "ArrowUp") { if (box.hidden || !items.length) return; e.preventDefault(); active = (active + (e.key === "ArrowDown" ? 1 : -1) + items.length + 1) % (items.length + 1); if (active === items.length) active = -1; mark(); }
      else if (e.key === "Escape" && !box.hidden) { e.preventDefault(); closeBox(); }
      else if (e.key === "Enter" && active > 0) { e.preventDefault(); q.value = items[active].q; submit(); }
    });
    box.addEventListener("pointerdown", (e) => e.preventDefault()); // keep focus in the input
    box.addEventListener("click", (e) => { const li = e.target.closest("[role=option]"); if (!li) return; if (li.dataset.q) q.value = li.dataset.q; submit(); });
    document.addEventListener("click", function out(e) { if (!q.isConnected) document.removeEventListener("click", out); else if (!f.contains(e.target)) closeBox(); });
    /* options */
    const ob = $("#optb"), opts = $("#opts"), dm = $("#dm"), da = $("#da"), dn = $("#dn"), tk = $("#t"), sum = () => { $("#optsum").textContent = optSummary(); $("#rng").textContent = `Covers ${fd(S.start)} to ${fd(S.end, 1)}${S.clipped ? ". Ends yesterday, the latest day available." : "."}`; };
    ob.onclick = () => { S.optsOpen = !S.optsOpen; opts.hidden = !S.optsOpen; ob.setAttribute("aria-expanded", S.optsOpen); };
    const presets = () => f.querySelectorAll(".chip").forEach((c) => c.setAttribute("aria-pressed", String(+c.dataset.d === S.days)));
    function range() {
      const n = Math.max(3, Math.min(730, Math.round(+dn.value) || S.days)), a0 = da.value || yesterday(), y = yesterday();
      let s = S.mode === "end" ? addDays(a0, -(n - 1)) : S.mode === "start" ? a0 : addDays(a0, -Math.floor(n / 2)), e = addDays(s, n - 1);
      S.clipped = e > y; if (S.clipped) { e = y; s = addDays(e, -(n - 1)); }
      if (document.activeElement !== dn) dn.value = n; S.days = n; S.anchor = a0; S.start = s; S.end = e; presets(); sum();
    }
    dn.onblur = () => { range(); dn.value = S.days; }; dm.onchange = () => { S.mode = dm.value; range(); }; da.onchange = range; dn.oninput = range;
    f.querySelectorAll(".chip").forEach((c) => (c.onclick = () => { dn.value = c.dataset.d; range(); }));
    tk.oninput = () => { S.ticker = tk.value.trim().toUpperCase(); sum(); };
    range();
    function submit() {
      closeBox(); S.q = q.value.trim(); S.ticker = tk.value.trim().toUpperCase();
      if (!S.q) { setErr("Type a word or two to search for."); q.focus(); return; }
      if (!da.value) { S.optsOpen = true; opts.hidden = false; ob.setAttribute("aria-expanded", "true"); setErr("Pick a date."); return; }
      range(); S.est = null; go("preview"); loadEstimate();
    }
    f.onsubmit = (e) => { e.preventDefault(); submit(); };
    document.querySelectorAll("[data-try]").forEach((b) => (b.onclick = () => { q.value = b.dataset.try; tk.value = b.dataset.tk || ""; S.ticker = tk.value; sum(); submit(); }));
  }

  async function loadEstimate() {
    const t = S.token, r = await estimate(); if (t !== S.token) return;
    if (!r.ok) { go("landing", { err: r.msg }); return; }
    S.est = r.est; go("preview", { quiet: true }); app.focus({ preventScroll: true });
  }
  function wirePreview() { const r = $("#run"); if (r) { r.onclick = () => startRun(true); $("#cancel").onclick = () => go("landing"); } }
  async function startRun(confirmed) {
    S.E = {}; S.seq = 0; S.err = null; S.done = null; S.job = null;
    const body = { query: S.q, span: { start: S.start, end: S.end }, ticker: S.ticker || undefined };
    if (S.est && S.est.needs_confirm) body.confirm_bytes = S.est.total_bytes;
    if (MOCK) { mockStart(); S.job = "mock"; go("loading"); return; }
    const btn = $("#run"); if (btn) { btn.disabled = true; btn.textContent = "Starting…"; }
    const r = await post("/stories", body);
    if (r.status === 409) { const d = detail(r); S.est = Object.assign({}, S.est, d.estimate, { needs_confirm: true }); S.est.total_bytes = d.estimate.total_bytes || S.est.total_bytes; go("preview", { quiet: true }); return; }
    if (!r.ok) { S.err = { code: r.status === 0 ? "NetworkError" : "RequestError" }; go("error"); return; }
    S.job = r.data.job_id; go("loading");
  }

  /* ---------- boot ---------- */
  function boot() {
    if (MOCK) $("#demo").hidden = false;
    else fetch("/status").then((r) => r.json()).then((s) => { if (s.mode === "demo") $("#demo").hidden = false; }).catch(() => {});
    const st = MOCK && P.get("state");
    if (st && st !== "landing") {
      if (S.q === "") S.q = "nvidia"; if (!S.ticker && st !== "topic") S.ticker = "NVDA"; S.est = null;
      S.start = "2026-10-01"; S.end = "2026-12-09";
      if (st === "preview") { go("preview", { quiet: true }); loadEstimate(); return; }
      if (st === "loading") { mockStart(); S.job = "mock"; go("loading", { quiet: true }); return; }
      if (st === "error") { S.err = { code: P.get("code") || "BudgetError" }; go("error", { quiet: true }); return; }
      if (st === "empty") { go("empty", { quiet: true }); return; }
      if (st === "story" || st === "topic") { if (st === "topic") S.q = "climate policy"; mockStart(); mockQueue.forEach(ingest); S.job = "mock"; S.done = "done"; go("story", { quiet: true }); return; }
    }
    go("landing", { quiet: true, noPush: true });
  }
  L.state = S; L.api = { describe };
  boot();
})();
