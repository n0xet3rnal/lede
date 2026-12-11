// Data-quality panel + exports. Driven by window.__onEvent(ev, jobId) (single hook line in app.js); inert without it.
(function () {
  function lines(q) {
    var out = [q.eligible + " eligible + " + Object.keys(q.excluded || {}).length + " excluded = " + q.discovered + " discovered",
      "total articles: " + q.total_articles];
    Object.keys(q.excluded || {}).forEach(function (c) { out.push("excluded " + c + ": " + q.excluded[c]); });
    if (q.unmapped_share != null) {
      out.push("unmapped share: " + (100 * q.unmapped_share).toFixed(1) + "%");
      (q.top_unmapped || []).forEach(function (d) { out.push("  unmapped " + d[0] + " (" + d[1] + ")"); });
    }
    if ((q.provisional || []).length) out.push("provisional: " + q.provisional.join(", "));
    return out;
  }
  if (typeof module !== "undefined") module.exports = { lines: lines };
  if (typeof document === "undefined") return;

  var jobId, box, body;
  function build() {
    box = document.createElement("details"); box.id = "quality";
    var s = document.createElement("summary"); s.textContent = "Data quality"; box.appendChild(s);
    body = document.createElement("pre"); body.id = "quality-body"; body.textContent = "(no quality data)"; box.appendChild(body);
    [["Export CSV (series)", function () { link("series.csv"); }], ["Export CSV (edges)", function () { link("edges.csv"); }],
      ["Export PNG", png]].forEach(function (b) {
      var el = document.createElement("button"); el.textContent = b[0]; el.onclick = b[1]; box.appendChild(el);
    });
    (document.getElementById("side") || document.body).appendChild(box);
  }
  function link(f) {
    if (!jobId) return;
    var a = document.createElement("a"); a.href = "/jobs/" + jobId + "/export/" + f; a.download = ""; a.click();
  }
  function png() {
    var cy = window.__cy; if (!cy) return;
    var a = document.createElement("a"); a.href = cy.png({ full: true, scale: 2 }); a.download = "network.png"; a.click();
  }
  window.__onEvent = function (ev, id) {
    if (!box) build();
    if (id !== jobId) { jobId = id; body.textContent = "(no quality data)"; }
    if (ev && ev.type === "quality") body.textContent = lines(ev.payload).join("\n");
  };
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", function () { if (!box) build(); });
  else build();
})();
