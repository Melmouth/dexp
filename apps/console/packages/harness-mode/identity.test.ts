import { test } from "node:test";
import assert from "node:assert/strict";
import type { Identity } from "./contracts";
import {
  identityScope,
  workspaceScope,
  IDENTITY_NOTICE,
  isIdentityNotice,
} from "./identity";
import { adminWorkspaceAction, type AdminState } from "./admin";

test("presentation namespaces distinguish tenant, account and workspace without separator collisions", () => {
  const user: Identity = { user_id: "a", tenant_id: "tenant", workspaces: [] };
  assert.notEqual(
    identityScope(user),
    identityScope({ ...user, tenant_id: "other" }),
  );
  assert.notEqual(
    identityScope(user),
    identityScope({ ...user, user_id: "other" }),
  );
  assert.notEqual(
    identityScope({ ...user, user_id: "b:c", tenant_id: "a" }),
    identityScope({ ...user, user_id: "c", tenant_id: "a:b" }),
  );
  assert.notEqual(
    workspaceScope(user, "finance"),
    workspaceScope(user, "sales"),
  );
  assert.equal(identityScope(null), "");
});

test("cross-tab notification carries no account, password or session information", () => {
  assert.deepEqual(IDENTITY_NOTICE, {
    type: "identity-invalidated",
    version: 1,
  });
  assert.equal(isIdentityNotice(IDENTITY_NOTICE), true);
  assert.equal(isIdentityNotice({ type: "login", password: "secret" }), false);
  assert.equal(isIdentityNotice(null), false);
});

test("admin actions use the selected workspace's explicit server authority", () => {
  const state = {
    workspaces: [
      { id: "one", actions: { manage_members: true, manage_workspace: false } },
      { id: "two", actions: { manage_members: false, manage_workspace: true } },
      { id: "legacy", can_manage_policy: true },
    ],
  } as AdminState;
  assert.equal(adminWorkspaceAction(state, "one", "manage_members"), true);
  assert.equal(adminWorkspaceAction(state, "two", "manage_members"), false);
  assert.equal(adminWorkspaceAction(state, "one", "manage_workspace"), false);
  assert.equal(adminWorkspaceAction(state, "legacy", "manage_policy"), false);
  assert.equal(adminWorkspaceAction(state, "missing", "manage_members"), false);
});
