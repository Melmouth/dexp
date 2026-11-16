import test from "node:test";
import assert from "node:assert/strict";
import { assertBusinessModules } from "./build-boundary";

test("emitted closure refuses developer services even when their UI is hidden", () => {
  for (const name of [
    "apps/web/src/state/server.ts",
    "apps/web/src/browser/openFileInPreview.ts",
    "apps/web/src/localApi.ts",
    "packages/client-runtime/src/exec.ts",
    "packages/server/src/main.ts",
  ]) {
    assert.throws(
      () => assertBusinessModules(["/product/" + name]),
      /Developer service/,
    );
  }
});
test("presentation modules and implementation libraries stay admissible", () => {
  assert.doesNotThrow(() =>
    assertBusinessModules([
      "/product/apps/web/src/components/ChatView.tsx",
      "/product/packages/harness-mode/client.ts",
      "/product/node_modules/@tiptap/core/src/commands.ts",
    ]),
  );
});
