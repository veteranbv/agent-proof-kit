// Starter template for deterministic JS/TS fast-check property tests.
// Works with both fast-check v4 and v5 (ESM namespace import).
// Install fast-check as a pinned devDependency, replace `normalizeValue` with
// your real parser/validator/redactor, and prove each property kills a mutant.

import assert from "node:assert/strict";
import test from "node:test";
import * as fc from "fast-check";

function parseStrictIntEnv(name, fallback, { min = Number.MIN_SAFE_INTEGER } = {}) {
  const raw = process.env[name];
  if (raw === undefined) {
    return fallback;
  }
  const trimmed = raw.trim();
  if (!/^-?\d+$/.test(trimmed)) {
    throw new Error(`${name} must be an integer, got ${JSON.stringify(raw)}`);
  }
  const value = Number(trimmed);
  if (!Number.isSafeInteger(value) || value < min) {
    throw new Error(`${name} must be a safe integer >= ${min}, got ${JSON.stringify(raw)}`);
  }
  return value;
}

const IS_EXPLORE = process.env.PBT_MODE === "explore";
const SEED = parseStrictIntEnv("PBT_SEED", IS_EXPLORE ? Date.now() : 20261221);
const NUM_RUNS = parseStrictIntEnv("PBT_NUM_RUNS", IS_EXPLORE ? 500 : 100, { min: 1 });

function normalizeValue(raw) {
  return raw.trim().toLowerCase().replace(/\s+/g, " ");
}

const PINNED_EXAMPLES = [
  "  Foo   BAR\tBaz  ",
  "",
  "   ",
  "already normalized",
];

test("normalizeValue pinned regression examples", () => {
  for (const raw of PINNED_EXAMPLES) {
    const once = normalizeValue(raw);
    const twice = normalizeValue(once);
    assert.equal(twice, once, `pinned example failed for ${JSON.stringify(raw)}`);
  }
});

test("normalizeValue is idempotent across generated strings", () => {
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
    },
  );
  assert.equal(
    executed,
    NUM_RUNS,
    `Collection guard: expected ${NUM_RUNS} generated runs, got ${executed}`,
  );
});
