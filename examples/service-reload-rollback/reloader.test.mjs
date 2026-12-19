import assert from "node:assert/strict";
import test from "node:test";

import { ServiceReloader } from "./reloader.mjs";

test("happy path reload confirms candidate and clears rollbackTarget", () => {
  const reloader = new ServiceReloader("v1");

  reloader.startReload("v2");
  assert.equal(reloader.phase, "reloading");
  assert.equal(reloader.activeConfig, "v1");
  assert.equal(reloader.candidateConfig, "v2");
  assert.equal(reloader.rollbackTarget, "v1");

  reloader.activateCandidate();
  assert.equal(reloader.phase, "candidate_active");
  assert.equal(reloader.activeConfig, "v2");
  assert.equal(reloader.candidateConfig, null);
  assert.equal(reloader.rollbackTarget, "v1");

  reloader.confirmReload();
  assert.equal(reloader.phase, "steady");
  assert.equal(reloader.activeConfig, "v2");
  assert.equal(reloader.rollbackTarget, null);
  assert.equal(reloader.reloadSucceeded, true);
});

test("failed reload rolls back to prior known-good config", () => {
  const reloader = new ServiceReloader("v1");

  reloader.startReload("v2");
  reloader.activateCandidate();
  assert.equal(reloader.rollbackTarget, "v1");

  reloader.failReload();
  assert.equal(reloader.phase, "rolling_back");
  assert.equal(reloader.rollbackTarget, "v1");

  reloader.rollback();
  assert.equal(reloader.phase, "steady");
  assert.equal(reloader.activeConfig, "v1");
  assert.equal(reloader.rollbackTarget, null);
  assert.equal(reloader.reloadSucceeded, false);
});

test("stop request interleaved before failed reload still rolls back to known-good config", () => {
  const reloader = new ServiceReloader("v1");

  reloader.startReload("v2");
  reloader.activateCandidate();
  assert.equal(
    reloader.rollbackTarget,
    "v1",
    "KnownGoodRollbackPreserved: rollbackTarget must remain set while candidate_active"
  );

  reloader.requestStop();
  assert.equal(reloader.stopRequested, true);

  reloader.failReload();
  assert.equal(reloader.phase, "rolling_back");
  assert.equal(
    reloader.rollbackTarget,
    "v1",
    "KnownGoodRollbackPreserved: rollbackTarget must remain set while rolling_back"
  );

  reloader.rollback();
  assert.equal(reloader.phase, "steady");
  assert.equal(reloader.activeConfig, "v1");
  assert.notEqual(reloader.activeConfig, null);

  reloader.finishStop();
  assert.equal(reloader.phase, "stopped");
  assert.equal(reloader.activeConfig, "v1");
});
