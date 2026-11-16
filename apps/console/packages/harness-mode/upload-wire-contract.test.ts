import assert from "node:assert/strict";
import test from "node:test";

import { ProductClient } from "./client";

test("document upload sends exact file bytes and keeps metadata out of the body", async () => {
  const original = globalThis.XMLHttpRequest;
  const sent: unknown[] = [];
  const headers: Record<string, string> = {};
  class UploadRequest {
    withCredentials = false;
    upload = { onprogress: null as ((event: ProgressEvent) => void) | null };
    onload: (() => void) | null = null;
    onerror: (() => void) | null = null;
    onabort: (() => void) | null = null;
    status = 201;
    responseText = '{"document":{"id":"fixture"}}';
    open(method: string, path: string) {
      assert.equal(method, "POST");
      assert.match(path, /\/documents\?filename=report.pdf$/);
    }
    setRequestHeader(name: string, value: string) {
      headers[name] = value;
    }
    send(body: unknown) {
      sent.push(body);
      queueMicrotask(() => this.onload?.());
    }
    abort() {
      this.onabort?.();
    }
  }
  globalThis.XMLHttpRequest = UploadRequest as unknown as typeof XMLHttpRequest;
  try {
    const client = new ProductClient();
    const file = new File(["%PDF-fixture"], "report.pdf", {
      type: "application/pdf",
    });
    const result = await client.upload<{ document: { id: string } }>(
      "/api/v1/sessions/fixture/documents?filename=report.pdf",
      file,
      "upload-fixture",
      () => {},
      new AbortController().signal,
    );
    assert.equal(result.document.id, "fixture");
    assert.deepEqual(sent, [file]);
    assert.equal(headers["Content-Type"], "application/octet-stream");
    assert.equal(headers["Idempotency-Key"], "upload-fixture");
    assert.equal(headers["Content-Type"]?.includes("multipart"), false);
  } finally {
    globalThis.XMLHttpRequest = original;
  }
});
