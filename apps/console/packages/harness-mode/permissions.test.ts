import { test } from "node:test";
import assert from "node:assert/strict";
import {
  conversationAllows,
  workspaceAllows,
  workspaceCanCreate,
} from "./permissions";
import type { Session, Workspace } from "./contracts";
const owned = { workspace_id: "space", access: { access: "owner" } } as Session;
test("creating a conversation requires both execution and connection admission under IAM", () => {
  assert.equal(
    workspaceCanCreate({ id: "space", permissions: ["conversation.read"] }),
    false,
  );
  assert.equal(
    workspaceCanCreate({ id: "space", permissions: ["conversation.execute"] }),
    false,
  );
  assert.equal(
    workspaceCanCreate({
      id: "space",
      permissions: ["conversation.execute", "connection.use"],
    }),
    true,
  );
  assert.equal(workspaceCanCreate({ id: "space", role: "viewer" }), false);
  assert.equal(workspaceCanCreate({ id: "space" }), true);
});
test("current IAM removes owner mutations while legacy fixture ownership remains compatible", () => {
  const readOnly: Workspace[] = [
    { id: "space", permissions: ["conversation.read"] },
  ];
  assert.equal(
    conversationAllows(owned, readOnly, "conversation.rename"),
    false,
  );
  assert.equal(
    conversationAllows(owned, readOnly, "conversation.delete"),
    false,
  );
  assert.equal(
    conversationAllows(owned, [{ id: "space" }], "conversation.rename"),
    true,
  );
  assert.equal(
    conversationAllows(owned, [{ id: "space" }], "conversation.delete"),
    true,
  );
  assert.equal(conversationAllows(owned, [], "conversation.delete"), false);
});
test("leaving a received conversation stays separate from deleting its owner history", () => {
  const shared = {
    ...owned,
    access: { ...owned.access, access: "reader" },
  } as Session;
  assert.equal(
    conversationAllows(
      shared,
      [{ id: "space", permissions: ["conversation.read"] }],
      "conversation.delete",
    ),
    true,
  );
  assert.equal(
    conversationAllows(
      shared,
      [{ id: "space", permissions: ["conversation.read"] }],
      "conversation.rename",
    ),
    false,
  );
  assert.equal(
    workspaceAllows(
      [{ id: "space", permissions: ["conversation.read"] }],
      "space",
      "connection.use",
    ),
    false,
  );
  assert.equal(
    workspaceAllows(
      [{ id: "space", permissions: ["connection.use"] }],
      "space",
      "connection.use",
    ),
    true,
  );
});
