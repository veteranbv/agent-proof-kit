/**
 * Service configuration reloader with rollback preservation.
 *
 * Keeps the last known-good configuration in rollbackTarget across candidate
 * activation so a failed reload (even when interleaved with a stop request)
 * always rolls back to a valid configuration instead of null.
 */
export class ServiceReloader {
  constructor(initialConfig = "v1") {
    if (typeof initialConfig !== "string" || initialConfig.length === 0) {
      throw new Error("initialConfig must be a non-empty string");
    }
    this.activeConfig = initialConfig;
    this.candidateConfig = null;
    this.rollbackTarget = null;
    this.phase = "steady";
    this.stopRequested = false;
    this.reloadSucceeded = false;
  }

  startReload(nextConfig) {
    if (this.phase !== "steady") {
      throw new Error(`Cannot start reload from phase "${this.phase}"`);
    }
    if (this.stopRequested) {
      throw new Error("Cannot start reload after stop has been requested");
    }
    if (typeof nextConfig !== "string" || nextConfig.length === 0) {
      throw new Error("nextConfig must be a non-empty string");
    }
    if (nextConfig === this.activeConfig) {
      throw new Error("nextConfig must differ from activeConfig");
    }
    this.rollbackTarget = this.activeConfig;
    this.candidateConfig = nextConfig;
    this.phase = "reloading";
    this.reloadSucceeded = false;
  }

  activateCandidate() {
    if (this.phase !== "reloading" || this.candidateConfig === null) {
      throw new Error(`Cannot activate candidate from phase "${this.phase}"`);
    }
    this.activeConfig = this.candidateConfig;
    this.candidateConfig = null;
    this.phase = "candidate_active";
    // Preserve rollbackTarget until confirmReload() or rollback() completes.
  }

  requestStop() {
    if (this.phase === "stopped") {
      throw new Error("Service is already stopped");
    }
    this.stopRequested = true;
  }

  confirmReload() {
    if (this.phase !== "candidate_active") {
      throw new Error(`Cannot confirm reload from phase "${this.phase}"`);
    }
    this.rollbackTarget = null;
    this.reloadSucceeded = true;
    this.phase = "steady";
  }

  failReload() {
    if (this.phase !== "candidate_active") {
      throw new Error(`Cannot fail reload from phase "${this.phase}"`);
    }
    this.reloadSucceeded = false;
    this.phase = "rolling_back";
  }

  rollback() {
    if (this.phase !== "rolling_back") {
      throw new Error(`Cannot rollback from phase "${this.phase}"`);
    }
    if (this.rollbackTarget === null) {
      throw new Error("Cannot rollback: rollbackTarget was cleared prematurely");
    }
    this.activeConfig = this.rollbackTarget;
    this.rollbackTarget = null;
    this.phase = "steady";
  }

  finishStop() {
    if (this.phase !== "steady") {
      throw new Error(`Cannot finish stop from phase "${this.phase}"`);
    }
    if (!this.stopRequested) {
      throw new Error("Cannot finish stop before stopRequested is true");
    }
    this.phase = "stopped";
  }
}
