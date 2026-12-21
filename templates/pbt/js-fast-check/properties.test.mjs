// Starter template for deterministic JS/TS fast-check property tests.
// Install fast-check as a pinned devDependency, replace `normalizeValue` with
// your real parser/validator/redactor, and prove each property kills a mutant.

import assert from "node:assert/strict";
import test from "node:test";
import fc from "fast-check";

const IS_EXPLORE = process.env.PBT_MODE === "explore";
const SEED = Number(process.env.PBT_SEED ?? (IS_EXPLORE ? Date.now() : 20261221));
const NUM_RUNS = Number(process.env.PBT_NUM_RUNS ?? (IS_EXPLORE ? 500 : 100));

function normalizeValue(raw) {
  return raw.trim().toLowerCase().replace(/\s+/g, " ");
}

test("normalizeValue is idempotent across arbitrary strings", () => {
  if (IS_EXPLORE) {
    console.log(`fast-check explore seed=${SEED} numRuns=${NUM_RUNS}`);
  }
  let executed = 0;
  fc.assert(
    fc.property(fc.string({ maxLength: 128 }), (raw) => {
      executed += 1;
      const once = normalizeValue(raw);
      const twice = normalizeValue(once);
      assert.equal(twice, once);
    }),
    {
      seed: SEED,
      numRuns: NUM_RUNS,
      examples: [["  Foo   BAR\tBaz  "]],
    },
  );
  assert.ok(executed > 0, "Collection guard: expected > 0 property runs");
});
