// node --test tests/ui/reducer.test.js  (S1-60 logic: progressive nodes, edges, excluded; tolerant of unknowns)
const test = require("node:test"), assert = require("node:assert");
const R = require("../../site/reducer.js");
const ev = require("../../site/mock/events.json");

test("mock replay: 11 nodes + 1 excluded (X1), edges, 2 communities, progress complete, done", () => {
  const s = R.createState(); const counts = [];
  ev.forEach(e => { R.apply(s, e); counts.push(Object.keys(s.nodes).length); });
  assert.equal(Object.keys(s.nodes).length, 11);
  assert.deepEqual(s.excluded.map(x => x.code), ["X1"]);
  assert.ok(Object.keys(s.edges).length >= 12);
  assert.equal(new Set(Object.values(s.assignment)).size, 2);
  assert.deepEqual(s.progress, { done: 11, total: 11 });
  assert.equal(s.status, "done");
  assert.ok(counts.some(c => c > 0 && c < 12), "nodes appear progressively");
});

test("unknown types/fields ignored; duplicates and old seq ignored", () => {
  const s = R.createState();
  assert.equal(R.apply(s, { seq: 1, type: "provisional", payload: { x: 1 } }), null);
  assert.equal(R.apply(s, { seq: 2, type: "node", payload: { code: "A", volume: 3, future: 9, v: 2 } }), "node");
  assert.equal(R.apply(s, { seq: 2, type: "node", payload: { code: "B", volume: 1 } }), null);
  assert.equal(R.apply(s, { seq: 3, type: "edge", payload: { a: "B", b: "A", weight: 0.5 } }), "edge");
  assert.equal(R.apply(s, { seq: 4, type: "edge", payload: { a: "A", b: "B", weight: 0.7 } }), "edge");
  assert.equal(Object.keys(s.edges).length, 1); assert.equal(s.edges["A|B"].weight, 0.7);
  assert.equal(s.lastSeq, 4);
});

test("error and done_with_errors recorded", () => {
  const s = R.createState();
  R.apply(s, { seq: 1, type: "error", payload: { code: "FR", message: "boom" } });
  R.apply(s, { seq: 2, type: "done", payload: { status: "done_with_errors" } });
  assert.equal(s.errors[0].message, "boom"); assert.equal(s.status, "done_with_errors");
});

test("window + breadth events: windows listed, provisional breadth replaced by final", () => {
  const s = R.createState();
  ev.forEach(e => R.apply(s, e));
  assert.equal(s.windows.length, 2);
  assert.deepEqual(s.windows[0].edges[0], { a: "A1", b: "A2", weight: 0.6 });
  assert.equal(s.windows[1].assignment.B3, 0);
  assert.equal(s.breadth.provisional, false);
  assert.deepEqual(s.breadth.global_days, ["2024-01-15", "2024-02-10"]);
  const t = R.createState();
  assert.equal(R.apply(t, { seq: 1, type: "breadth", payload: { series: [{ date: "2024-01-01", share: 0.2 }], provisional: true } }), "breadth");
  assert.equal(t.breadth.provisional, true);
  assert.equal(R.apply(t, { seq: 2, type: "window", payload: { end: "x" } }), null);
});

test("lead events become directed edges; agenda ranking stored; tolerant of unknown fields", () => {
  const s = R.createState();
  ev.forEach(e => R.apply(s, e));
  assert.equal(Object.keys(s.leads).length, 2);
  assert.deepEqual([s.leads["A1>L1"].lag, s.leads["A1>L1"].weight], [1, 0.64]);
  assert.equal(s.agenda[0].code, "A4"); assert.equal(s.agenda[0].out, 0.7);
  assert.equal(R.apply(s, { seq: 1e6, type: "lead", payload: { a: "X", b: "Y", lag: 2, weight: 0.3, future: 1 } }), "lead");
  assert.equal(R.apply(s, { seq: 1e6 + 1, type: "lead", payload: { b: "Y" } }), null);
  assert.ok(s.leads["Y>X"] === undefined && s.leads["X>Y"]);
});
