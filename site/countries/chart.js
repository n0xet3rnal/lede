// Hand-written SVG line chart. series: [{date,share}], spikes: [iso dates]
(function (root) {
  function lineChart(series, spikes, w, h) {
    w = w || 300; h = h || 140;
    var pad = 24, n = series.length;
    if (!n) return '<svg width="' + w + '" height="' + h + '"></svg>';
    var max = Math.max.apply(null, series.map(function (d) { return d.share; })) || 1;
    var x = function (i) { return pad + (n > 1 ? i * (w - 2 * pad) / (n - 1) : 0); };
    var y = function (v) { return h - pad - v / max * (h - 2 * pad); };
    var pts = series.map(function (d, i) { return x(i).toFixed(1) + "," + y(d.share).toFixed(1); }).join(" ");
    var sp = {}; (spikes || []).forEach(function (s) { sp[String(s).slice(0, 10)] = 1; });
    var dots = series.map(function (d, i) {
      return sp[String(d.date).slice(0, 10)] ? '<circle cx="' + x(i).toFixed(1) + '" cy="' + y(d.share).toFixed(1) + '" r="3" fill="#d33"/>' : "";
    }).join("");
    return '<svg width="' + w + '" height="' + h + '" viewBox="0 0 ' + w + " " + h + '">' +
      '<line x1="' + pad + '" y1="' + (h - pad) + '" x2="' + (w - pad) + '" y2="' + (h - pad) + '" stroke="#999"/>' +
      '<line x1="' + pad + '" y1="' + pad + '" x2="' + pad + '" y2="' + (h - pad) + '" stroke="#999"/>' +
      '<text x="2" y="' + (pad + 4) + '" font-size="9">' + max.toPrecision(2) + '</text>' +
      '<text x="' + pad + '" y="' + (h - 8) + '" font-size="9">' + String(series[0].date).slice(0, 10) + '</text>' +
      '<text x="' + (w - pad) + '" y="' + (h - 8) + '" font-size="9" text-anchor="end">' + String(series[n - 1].date).slice(0, 10) + '</text>' +
      '<polyline fill="none" stroke="#269" stroke-width="1.5" points="' + pts + '"/>' + dots + '</svg>';
  }
  root.lineChart = lineChart;
})(typeof self !== "undefined" ? self : this);
