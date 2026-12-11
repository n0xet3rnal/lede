// Regenerates site/mock/*.json. Run from repo root: node tests/ui/gen_mock.js
const fs = require("fs");
const ev = []; let seq = 0;
const E = (type, payload) => ev.push({ seq: ++seq, type, payload: { v: 1, ...payload } });
const A = ["A1", "A2", "A3", "A4"], B = ["B1", "B2", "B3", "B4"];
const all = [...A, ...B, "N1", "N2", "L1"];
const grp = c => (A.includes(c) || c === "N1" || c === "N2") ? 0 : 1;
const added = [];
all.forEach((c, i) => {
  E("node", { code: c, name: "Country " + c, volume: +(12 - i).toFixed(1), spikes: ["2024-01-15", "2024-02-10"] });
  added.forEach(o => { if ("AB".includes(o[0]) && "AB".includes(c[0]) && o[0] === c[0]) E("edge", { a: o, b: c, weight: 0.6 }); });
  added.push(c);
  const as = {}; added.forEach(x => as[x] = grp(x)); E("community", { assignment: as });
  E("progress", { done: i + 1, total: 11 });
  if (i === 5) E("excluded", { code: "X1", reason: "insufficient volume" });
});
E("edge", { a: "A1", b: "B1", weight: 0.3 }); E("edge", { a: "N1", b: "A2", weight: 0.35 });
E("lead", { a: "A1", b: "L1", lag: 1, weight: 0.64 }); E("lead", { a: "A4", b: "L1", lag: 1, weight: 0.7 });
E("agenda", { ranking: [{ code: "A4", out: 0.7, in: 0 }, { code: "A1", out: 0.64, in: 0 }, { code: "L1", out: 0, in: 1.34 }] });
const bs = (prov, extra) => {
  const series = [];
  for (let d = 0; d < 60; d++) series.push({ date: new Date(Date.UTC(2024, 0, 1 + d)).toISOString().slice(0, 10), share: d === 14 || d === 40 ? 0.64 : 0.09 });
  return { series, provisional: prov, ...extra };
};
E("breadth", bs(true, {}));
E("breadth", bs(false, { global_days: ["2024-01-15", "2024-02-10"] }));
const asg = {}; all.forEach(c => asg[c] = grp(c));
E("window", { start: "2024-01-01", end: "2024-02-29", edges: [["A1", "A2", 0.6], ["A3", "A4", 0.5], ["B1", "B2", 0.7]], assignment: asg });
E("window", { start: "2024-01-16", end: "2024-03-15", edges: [["A1", "A2", 0.6], ["B3", "A1", 0.4]], assignment: { ...asg, B3: 0 } });
E("done", { status: "done" });
fs.writeFileSync("site/mock/events.json", JSON.stringify(ev));
const s = [];
for (let d = 0; d < 60; d++) {
  s.push({ date: new Date(Date.UTC(2024, 0, 1 + d)).toISOString().slice(0, 10),
           share: +(0.02 + 0.005 * Math.sin(d / 4) + (d === 14 || d === 40 ? 0.05 : 0)).toFixed(4) });
}
fs.writeFileSync("site/mock/country.json", JSON.stringify({ v: 1, code: "A1", series: s, spikes: ["2024-01-15", "2024-02-10"] }));
