// node --test tests/test_search.mjs
import assert from "node:assert/strict";
import { test } from "node:test";
import { index, lotMatches, search } from "../worker/public/search.js";

const notice = (number, product, batches, company = "") => index({ id: `2026-${number}`, number, year: 2026, type: "سحب",
  title: product, fields: [["product", "", product], ["batch_numbers", "", batches], ["company", "", company]] });
const items = [notice(1, "Conventin 400 mg", "2412418"), notice(2, "Normo tears", "2507908"), notice(3, "MEBO sea", "A-12 34"),
  notice(4, "CIPROFAR 750mg tab", "951", "شركة الأدوية")];
const find = (q) => { const r = search(items, q); return [r.exact, r.close].map((l) => l.map((i) => i.notice.number)); };

test("literal matches ignore spelling variants, digits and separators", () => {
  assert.deepEqual(find("conventin 400"), [[1], []]);
  assert.deepEqual(find("٢٤١٢٤١٨"), [[1], []]);
  assert.deepEqual(find("a1234"), [[3], []]);
  assert.deepEqual(find("normotears"), [[2], []]);
  assert.deepEqual(find("الادويه"), [[4], []]);
});
test("Arabic spellings find English names, as guesses", () => {
  assert.deepEqual(find("كونفنتين"), [[], [1]]);
  assert.deepEqual(find("نورموتيرز"), [[], [2]]);
  assert.deepEqual(find("ميبو"), [[], [3]]);
  assert.deepEqual(find("سيبروفار 750"), [[], [4]]);
  assert.deepEqual(find("سيبروفار 500"), [[], []]);
});
test("nothing similar finds nothing", () => {
  for (const q of ["zzzz", "بانادول", "99999"]) assert.deepEqual(find(q), [[], []]);
});
test("only batch numbers light up", () => {
  assert.ok(lotMatches("P04386E", "p04386e"));
  assert.ok(!lotMatches("P04386E", "mg") && !lotMatches("951", "95"));
});
