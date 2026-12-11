(function () {
  var MOCK = /[?&]mock=1/.test(location.search);
  var $ = function (id) { return document.getElementById(id); };
  var state, cy, jobId, timer, tb;

  // Time bar (window slider + breadth strip) is created from JS under the network; #cy is wrapped in a column.
  var col = document.createElement("div");
  col.style.cssText = "flex:1;display:flex;flex-direction:column;min-width:0;min-height:0";
  $("cy").parentNode.insertBefore(col, $("cy")); col.appendChild($("cy"));
  function timebar() {
    if (tb) return tb;
    tb = document.createElement("div"); tb.id = "timebar";
    tb.innerHTML = '<label>Window <input id="wslider" type="range" min="0" max="0" value="0"></label> ' +
      '<span id="wlabel">full span</span> <span id="bbadge" class="badge">provisional</span>' +
      '<div id="breadth"></div>';
    col.appendChild(tb);
    $("wslider").oninput = applyView;
    return tb;
  }
  // 0 = full-span view (live events); n>0 = window n-1
  var sel = function () { return tb ? +$("wslider").value : 0; };
  function applyView() {
    var k = sel(), w = k ? state.windows[k - 1] : null;
    var edges = w ? w.edges : Object.keys(state.edges).map(function (x) { return state.edges[x]; });
    var asg = w ? w.assignment : state.assignment;
    $("wlabel").textContent = w ? w.start + " .. " + w.end : "full span";
    cy.edges().not(".lead").remove();
    edges.forEach(function (e) {
      if (cy.getElementById(e.a).length && cy.getElementById(e.b).length)
        cy.add({ data: { id: "e" + Reducer.edgeKey(e.a, e.b), source: e.a, target: e.b, w: 1 + 6 * Math.abs(e.weight) } });
    });
    cy.nodes().forEach(function (nd) { var c = asg[nd.id()]; nd.data("color", c == null ? "#bbb" : PAL[c % PAL.length]); });
    cy.layout({ name: "cose", animate: false }).run();
  }
  function drawBreadth() {
    var b = state.breadth; if (!b) return;
    timebar(); $("bbadge").style.display = b.provisional ? "" : "none";
    $("breadth").innerHTML = "Breadth (share of countries spiking; red = global days)" +
      lineChart(b.series, b.global_days, 600, 90);
    cy.resize();
  }

  function reset() {
    clearTimeout(timer); state = Reducer.createState();
    if (cy) cy.destroy();
    cy = cytoscape({ container: $("cy"), elements: [],
      style: [
        { selector: "node", style: { label: "data(id)", width: "data(size)", height: "data(size)", "background-color": "data(color)" } },
        { selector: "edge", style: { width: "data(w)", "line-color": "#aaa" } },
        { selector: "edge.lead", style: { "line-style": "dashed", "line-color": "#c0392b", "target-arrow-color": "#c0392b",
            "target-arrow-shape": "triangle", "curve-style": "bezier", label: "data(label)", "font-size": 8 } }] });
    window.__cy = cy; // exposed for browser smoke tests
    cy.on("tap", "node", function (e) { showCountry(e.target.id()); });
    ["error", "status", "prog", "excluded"].forEach(function (i) { $(i).textContent = ""; });
    $("fill").style.width = "0";
    if ($("agenda")) $("agenda").textContent = "";
    if (tb) { tb.remove(); tb = null; }
  }

  var PAL = ["#e6550d", "#3182bd", "#31a354", "#756bb1", "#d6c200", "#888"];
  var colour = function (code) { var c = state.assignment[code]; return c == null ? "#bbb" : PAL[c % PAL.length]; };
  var size = function (v) { return 10 + 8 * Math.sqrt(Math.max(v, 0)); };

  function render(kind, ev) {
    var p = ev.payload || {};
    if (kind === "window") {
      timebar(); $("wslider").max = state.windows.length; return;
    } else if (kind === "breadth") {
      return drawBreadth();
    } else if ((kind === "edge" || kind === "community") && sel()) {
      return; // a window is selected: live full-span events do not redraw the view
    }
    if (kind === "node") {
      var n = state.nodes[p.code];
      var d = { id: n.code, size: size(n.volume), color: colour(n.code) };
      var ex = cy.getElementById(n.code);
      if (ex.length) ex.data(d); else cy.add({ data: d });
    } else if (kind === "edge") {
      var e = state.edges[Reducer.edgeKey(p.a, p.b)], id = "e" + Reducer.edgeKey(e.a, e.b);
      if (!cy.getElementById(e.a).length || !cy.getElementById(e.b).length) return;
      var ed = { id: id, source: e.a, target: e.b, w: 1 + 6 * Math.abs(e.weight) };
      var ee = cy.getElementById(id);
      if (ee.length) ee.data(ed); else cy.add({ data: ed });
    } else if (kind === "lead") {
      var l = state.leads[p.a + ">" + p.b], lid = "l" + l.a + ">" + l.b;
      if (!cy.getElementById(l.a).length || !cy.getElementById(l.b).length) return;
      var ld = { id: lid, source: l.a, target: l.b, w: 1 + 4 * Math.abs(l.weight), label: l.lag + "d", lag: l.lag };
      var le = cy.getElementById(lid);
      if (le.length) le.data(ld); else cy.add({ data: ld, classes: "lead" });
    } else if (kind === "agenda") {
      var ag = $("agenda");
      if (!ag) { // side panel block created here (index.html untouched)
        var h = document.createElement("div"); h.textContent = "Agenda setters (out/in strength)";
        ag = document.createElement("ol"); ag.id = "agenda"; $("side").insertBefore(ag, $("detail")); $("side").insertBefore(h, ag);
      }
      ag.textContent = "";
      state.agenda.slice(0, 5).forEach(function (r) {
        var li = document.createElement("li"); li.textContent = r.code + "  out " + r.out.toFixed(2) + " / in " + r.in.toFixed(2);
        ag.appendChild(li);
      });
    } else if (kind === "community") {
      cy.nodes().forEach(function (nd) { nd.data("color", colour(nd.id())); });
    } else if (kind === "progress") {
      var pr = state.progress;
      $("fill").style.width = (pr.total ? 100 * pr.done / pr.total : 0) + "%";
      $("prog").textContent = pr.done + "/" + pr.total;
    } else if (kind === "excluded") {
      $("excluded").textContent = "excluded: " + state.excluded.map(function (x) { return x.code + " (" + x.reason + ")"; }).join(", ");
    } else if (kind === "error") {
      $("error").textContent = state.errors.map(function (x) { return (x.code || "") + " " + x.message; }).join("; ");
    } else if (kind === "done") {
      $("status").textContent = state.status;
    }
    if (kind === "node" || kind === "edge" || kind === "lead") cy.layout({ name: "cose", animate: false }).run();
  }

  function ingest(events) {
    events.forEach(function (ev) { if (window.__onEvent) window.__onEvent(ev, jobId); var k = Reducer.apply(state, ev); if (k) render(k, ev); });
  }

  function json(url, opt) {
    return fetch(url, opt).then(function (r) { if (!r.ok) throw new Error(url + " -> " + r.status); return r.json(); });
  }

  function poll() {
    json("/jobs/" + jobId + "/events?since=" + state.lastSeq).then(function (r) {
      ingest(r.events || []);
      if (!state.status) timer = setTimeout(poll, 1000);
    }).catch(function (err) { $("error").textContent = String(err); timer = setTimeout(poll, 2000); });
  }

  function start() {
    reset();
    if (MOCK) return replayMock();
    json("/jobs", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ query: $("q").value, span: { start: $("start").value, end: $("end").value } }) })
      .then(function (r) { jobId = r.job_id; poll(); })
      .catch(function (err) { $("error").textContent = String(err); });
  }

  // Mock: replay scripted events ~300ms apart; no server.
  function replayMock() {
    json("mock/events.json").then(function (evs) {
      var i = 0;
      (function step() { if (i < evs.length) { ingest([evs[i++]]); timer = setTimeout(step, 300); } })();
    });
  }

  function showCountry(code) {
    var d = $("detail"); d.textContent = "Loading " + code + "...";
    json(MOCK ? "mock/country.json" : "/jobs/" + jobId + "/country/" + code).then(function (r) {
      var sp = r.spikes || [];
      d.innerHTML = "<h3></h3>" + lineChart(r.series || [], sp, 310, 150) + "<div>Spikes:</div><ul></ul>";
      d.querySelector("h3").textContent = (state.nodes[code] ? state.nodes[code].name : code) + " (" + code + ")";
      var ul = d.querySelector("ul");
      sp.forEach(function (s) { var li = document.createElement("li"); li.textContent = String(s).slice(0, 10); ul.appendChild(li); });
      if (!sp.length) ul.innerHTML = "<li>none</li>";
    }).catch(function (err) { d.textContent = String(err); });
  }

  $("go").onclick = start;
  reset();
  if (MOCK) start();
})();
