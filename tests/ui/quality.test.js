const test = require("node:test"), assert = require("node:assert");
const { lines } = require("../../site/quality.js");
test("lines", () => {
  const l = lines({ discovered: 3, eligible: 2, excluded: { X1: "low_volume" }, total_articles: 10, unmapped_share: 0.25, top_unmapped: [["a.com", 5]], provisional: [] });
  assert.equal(l[0], "2 eligible + 1 excluded = 3 discovered");
  assert.ok(l.includes("excluded X1: low_volume") && l.includes("unmapped share: 25.0%") && l.includes("  unmapped a.com (5)"));
  assert.equal(lines({ discovered: 0, eligible: 0, total_articles: 0 }).length, 2); // no unmapped / excluded
});
