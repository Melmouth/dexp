import { test } from "node:test";
import assert from "node:assert/strict";
import { EMPTY_CHAT } from "./contracts";
import {
  responseStatus,
  isProgressEvent,
  identityRenewalDelay,
} from "./stream-recovery";
test("a silent model is distinguished from finished work and tools still running", () => {
  const state = {
    ...EMPTY_CHAT,
    taskStatus: "running",
    activity: "Informations reçues",
  };
  assert.match(responseStatus(state, 20000), /En attente de la suite/);
  assert.equal(
    responseStatus(
      { ...state, taskStatus: "completed", activity: "Analyse terminée" },
      20000,
    ),
    "Analyse terminée",
  );
  assert.equal(
    responseStatus(
      { ...state, activities: [{ status: "running" }] as never },
      20000,
    ),
    "Informations reçues",
  );
  assert.equal(
    responseStatus(
      {
        ...state,
        decisions: [
          { status: "pending", expires_at: Date.now() / 1000 + 60 },
        ] as never,
      },
      20000,
    ),
    "Votre accord est nécessaire",
  );
});
test("quota and internal heartbeats cannot disguise model silence", () => {
  const event = (type: string) =>
    ({ type }) as Parameters<typeof isProgressEvent>[0];
  assert.equal(isProgressEvent(event("quota")), false);
  assert.equal(isProgressEvent(event("internal.context")), false);
  assert.equal(isProgressEvent(event("assistant.review_candidate")), false);
  assert.equal(isProgressEvent(event("workflow.review")), true);
  assert.equal(isProgressEvent(event("assistant.delta")), true);
  assert.equal(isProgressEvent(event("task.completed")), true);
});
test("renewal leaves time for transient recovery without looping on short leases", () => {
  assert.equal(identityRenewalDelay(3600, 0), 3540000);
  assert.equal(identityRenewalDelay(4, 0), 3000);
  assert.equal(identityRenewalDelay(4, 4000), 0);
  assert.equal(identityRenewalDelay(4, 4010), 0);
});
