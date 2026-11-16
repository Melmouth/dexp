import { test } from "node:test";
import assert from "node:assert/strict";
import { reconcileSession } from "./sessions";
import type { Session } from "./contracts";
const original: Session = {
  id: "a",
  binding_id: "binding-a",
  title: "Initial",
  workspace_id: "qa",
  account_id: "account",
  provider: "custom",
  status: "active",
  created_at: 1,
  title_revision: 1,
  title_source: "auto",
  title_status: "ready",
};
test("late rename receipt cannot regress a newer SSE title or replay a stale command result", () => {
  const current = {
    ...original,
    title: "Nom de la seconde vue",
    title_revision: 3,
    title_source: "manual" as const,
  };
  const delayed = {
    ...original,
    title: "Nom de la première vue",
    title_revision: 2,
    title_source: "manual" as const,
  };
  assert.deepEqual(reconcileSession(current, delayed), current);
  assert.deepEqual(
    reconcileSession(reconcileSession(current, delayed), delayed),
    current,
  );
});
test("a binding revision preserves newer observed title while adopting the admitted binding", () => {
  const current = { ...original, title: "Nouveau nom", title_revision: 3 };
  const revised = { ...original, binding_id: "binding-b" };
  assert.equal(reconcileSession(current, revised).binding_id, "binding-b");
  assert.equal(reconcileSession(current, revised).title, "Nouveau nom");
});
