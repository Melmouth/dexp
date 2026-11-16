import { test } from "node:test";
import assert from "node:assert/strict";
import {
  mkdtempSync,
  mkdirSync,
  writeFileSync,
  symlinkSync,
  rmSync,
} from "node:fs";
import os from "node:os";
import path from "node:path";
import { privateDemoState } from "./desktop-demo-state";

test("private local desktop state requires explicit mode, loopback opt-in and its own marker", () => {
  const root = mkdtempSync(path.join(os.tmpdir(), "harness-demo-state-"));
  try {
    assert.equal(privateDemoState(undefined, undefined, undefined), null);
    assert.throws(() => privateDemoState(root, undefined, "1"));
    assert.throws(() =>
      privateDemoState(root, "private_local_demo", undefined),
    );
    assert.throws(() => privateDemoState(undefined, "private_local_demo", "1"));
    assert.throws(() => privateDemoState(root, "private_local_demo", "1"));
    writeFileSync(
      path.join(root, ".harness-private-local-demo"),
      "data-harness-private-local-demo-v1\n",
    );
    assert.equal(privateDemoState(root, "private_local_demo", "1"), root);
    // Persistence is deliberate; an existing demo cookie must not force a fresh identity.
    writeFileSync(path.join(root, "existing-demo-state.fixture"), "retained");
    assert.equal(privateDemoState(root, "private_local_demo", "1"), root);
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test("private local desktop state rejects symlink directory and marker substitution", () => {
  const root = mkdtempSync(path.join(os.tmpdir(), "harness-demo-state-"));
  const state = path.join(root, "state");
  mkdirSync(state);
  try {
    writeFileSync(
      path.join(state, "marker.fixture"),
      "data-harness-private-local-demo-v1\n",
    );
    symlinkSync(
      path.join(state, "marker.fixture"),
      path.join(state, ".harness-private-local-demo"),
    );
    assert.throws(() => privateDemoState(state, "private_local_demo", "1"));
    rmSync(path.join(state, ".harness-private-local-demo"));
    writeFileSync(
      path.join(state, ".harness-private-local-demo"),
      "data-harness-private-local-demo-v1\n",
    );
    symlinkSync(state, path.join(root, "alternate"));
    assert.throws(() =>
      privateDemoState(path.join(root, "alternate"), "private_local_demo", "1"),
    );
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});
