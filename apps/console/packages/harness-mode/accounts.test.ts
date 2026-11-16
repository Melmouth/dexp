import { test } from "node:test";
import assert from "node:assert/strict";
import { selectableAccounts, accountKey } from "./accounts";
import type { Account } from "./contracts";
test("private accounts remain selectable after admission but never imply native login", () => {
  const account: Account = {
    account_id: "personal",
    provider: "codex",
    label: "Mon compte",
    status: "configured_requires_native_verification",
  };
  for (const status of [
    "disabled",
    "unqualified",
    "qualification_only",
    "unavailable",
  ])
    assert.equal(
      selectableAccounts([account], "workspace", [{ id: "codex", status }])
        .length,
      0,
    );
  for (const status of ["pilot_authorized", "production_authorized"])
    assert.equal(
      selectableAccounts([account], "workspace", [{ id: "codex", status }])
        .length,
      1,
    );
  assert.equal(account.status, "configured_requires_native_verification");
});
test("same account label/id in different providers cannot collide", () => {
  assert.notEqual(
    accountKey({ account_id: "personal", provider: "codex" }),
    accountKey({ account_id: "personal", provider: "claude" }),
  );
});

test("a connected account never overrides a disabled provider or a different workspace", () => {
  const account: Account & { workspace_id: string } = {
    account_id: "private",
    provider: "codex",
    workspace_id: "A",
    status: "connected",
  };
  assert.equal(
    selectableAccounts([account], "A", [{ id: "codex", status: "disabled" }])
      .length,
    0,
  );
  assert.equal(
    selectableAccounts([account], "A", [
      { id: "codex", status: "production_authorized" },
    ]).length,
    1,
  );
  assert.equal(
    selectableAccounts([account], "B", [
      { id: "codex", status: "production_authorized" },
    ]).length,
    0,
  );
});

test("private local demo admission requires both demo deployment and a verified connected account", () => {
  const providers = [{ id: "codex" as const, status: "private_local_demo" }];
  const connected: Account = {
    provider: "codex",
    account_id: "demo",
    status: "connected",
  };
  assert.equal(selectableAccounts([connected], "demo", providers).length, 0);
  assert.equal(
    selectableAccounts([connected], "demo", providers, "production").length,
    0,
  );
  assert.equal(
    selectableAccounts([connected], "demo", providers, "private_local_demo")
      .length,
    1,
  );
  assert.equal(
    selectableAccounts(
      [{ ...connected, status: "configured_requires_native_verification" }],
      "demo",
      providers,
      "private_local_demo",
    ).length,
    0,
  );
});
