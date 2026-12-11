// DOM-free event reducer. Unknown event types/fields are ignored.
(function (root) {
  function createState() {
    return { nodes: {}, edges: {}, leads: {}, agenda: [], assignment: {}, windows: [], breadth: null, excluded: [], errors: [],
             progress: { done: 0, total: 0 }, status: null, lastSeq: 0 };
  }
  var ek = function (a, b) { return a < b ? a + "|" + b : b + "|" + a; };
  // Returns the changed kind ("node","edge",...) or null if ignored.
  function apply(s, ev) {
    if (!ev || typeof ev.seq !== "number" || ev.seq <= s.lastSeq) return null; // duplicate/old
    s.lastSeq = ev.seq;
    var p = ev.payload || {};
    switch (ev.type) {
      case "node":
        if (!p.code) return null;
        s.nodes[p.code] = { code: p.code, name: p.name || p.code, volume: +p.volume || 0, spikes: p.spikes || [] };
        return "node";
      case "edge":
        if (!p.a || !p.b) return null;
        s.edges[ek(p.a, p.b)] = { a: p.a, b: p.b, weight: +p.weight || 0 };
        return "edge";
      case "lead":
        if (!p.a || !p.b) return null;
        s.leads[p.a + ">" + p.b] = { a: p.a, b: p.b, lag: +p.lag || 0, weight: +p.weight || 0 };
        return "lead";
      case "agenda":
        s.agenda = (p.ranking || []).map(function (r) { return { code: r.code, out: +r.out || 0, in: +r["in"] || 0 }; });
        return "agenda";
      case "community":
        s.assignment = Object.assign({}, p.assignment || {}); return "community";
      case "window":
        if (!p.start || !p.end) return null;
        s.windows.push({ start: p.start, end: p.end, assignment: Object.assign({}, p.assignment || {}),
          edges: (p.edges || []).map(function (e) { return { a: e[0], b: e[1], weight: +e[2] || 0 }; }) });
        return "window";
      case "breadth":
        s.breadth = { series: (p.series || []).map(function (d) { return { date: d.date, share: +d.share || 0 }; }),
                      provisional: p.provisional !== false, global_days: p.global_days || [] };
        return "breadth";
      case "progress":
        s.progress = { done: +p.done || 0, total: +p.total || 0 }; return "progress";
      case "excluded":
        s.excluded.push({ code: p.code, reason: p.reason || "" }); return "excluded";
      case "error":
        s.errors.push({ code: p.code, message: p.message || "" }); return "error";
      case "done":
        s.status = p.status || "done"; return "done";
      default: return null;
    }
  }
  var api = { createState: createState, apply: apply, edgeKey: ek };
  if (typeof module !== "undefined" && module.exports) module.exports = api; else root.Reducer = api;
})(typeof self !== "undefined" ? self : this);
