import assert from "node:assert/strict";
import test from "node:test";

import { ProductClient, StalePresentationResponse } from "./client";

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

test("an account change aborts uploads and discards their late progress and receipts", async () => {
  const original = globalThis.XMLHttpRequest;
  let xhr!: UploadRequest;
  const progress: number[] = [];
  const headers: Record<string, string> = {};
  class UploadRequest {
    withCredentials = false;
    upload = { onprogress: null as ((event: ProgressEvent) => void) | null };
    onload: (() => void) | null = null;
    onerror: (() => void) | null = null;
    onabort: (() => void) | null = null;
    status = 201;
    responseText = '{"document":{"id":"previous-account-document"}}';
    aborted = false;
    constructor() {
      xhr = this;
    }
    open() {}
    setRequestHeader(name: string, value: string) {
      headers[name] = value;
    }
    send() {}
    abort() {
      this.aborted = true;
      this.onabort?.();
    }
  }
  globalThis.XMLHttpRequest = UploadRequest as unknown as typeof XMLHttpRequest;
  try {
    const client = new ProductClient();
    client.setIdentity({ user_id: "alice", tenant_id: "tenant" });
    const pending = client.upload(
      "/api/v1/sessions/alice/documents",
      new File(["private"], "private.csv"),
      "fixture",
      (value) => progress.push(value),
      new AbortController().signal,
    );
    assert.equal(headers["X-Harness-Actor"], "alice");
    client.invalidatePresentation();
    client.setIdentity({ user_id: "bob", tenant_id: "tenant" });
    xhr.upload.onprogress?.({
      lengthComputable: true,
      loaded: 100,
      total: 100,
    } as ProgressEvent);
    xhr.onload?.();
    await assert.rejects(pending, StalePresentationResponse);
    assert.equal(xhr.aborted, true);
    assert.deepEqual(progress, []);
  } finally {
    globalThis.XMLHttpRequest = original;
  }
});
