import { test } from "node:test";
import assert from "node:assert/strict";
import {
  ProductClient,
  ServiceError,
  StalePresentationResponse,
} from "./client";
test("same-origin HTTP uses cookies and never invents success on failed MCP transport", async () => {
  let init: RequestInit | undefined;
  const c = new ProductClient("", async (_url, args) => {
    init = args;
    return new Response(
      JSON.stringify({
        detail: { code: "execution_failed", message: "Lecture indisponible" },
      }),
      { status: 502 },
    );
  });
  await assert.rejects(
    c.request("/api/v1/test"),
    (e: unknown) =>
      e instanceof ServiceError &&
      e.code === "execution_failed" &&
      e.status === 502,
  );
  assert.equal(init?.credentials, "include");
});
test("SSE handles fragmented events and rejects events for another session", async () => {
  const data =
    "data: " +
    JSON.stringify({
      sequence: 1,
      session_id: "a",
      type: "assistant.delta",
      payload: { text: "Été" },
      created_at: 1,
    }) +
    "\n\n";
  const bytes = new TextEncoder().encode(data);
  const stream = new ReadableStream({
    start(c) {
      for (let i = 0; i < bytes.length; i += 3)
        c.enqueue(bytes.slice(i, i + 3));
      c.close();
    },
  });
  const c = new ProductClient(
    "",
    async () =>
      new Response(stream, {
        headers: { "Content-Type": "text/event-stream" },
      }),
  );
  const result: unknown[] = [];
  await c.events("a", 0, (e) => result.push(e), new AbortController().signal);
  assert.equal(result.length, 1);
  const wrong = new ProductClient("", async () => new Response(data));
  await assert.rejects(
    wrong.events("b", 0, () => {}, new AbortController().signal),
    /another session/,
  );
});
test("server paths cannot override the backend origin", async () => {
  const c = new ProductClient();
  await assert.rejects(c.request("//evil.example"), /Invalid server path/);
});

test("SSE authorization controls invalidate the view before any later result frame", async () => {
  for (const [control, status] of [
    ["presentation.invalidated", 403],
    ["authentication.expired", 401],
  ] as const) {
    const late = JSON.stringify({
      sequence: 2,
      session_id: "a",
      type: "assistant.delta",
      payload: { text: "Ne doit pas être affiché" },
      created_at: 1,
    });
    const client = new ProductClient(
      "",
      async () =>
        new Response(
          `event: ${control}\ndata: {"code":"membership_revoked"}\n\ndata: ${late}\n\n`,
        ),
    );
    const seen: unknown[] = [];
    await assert.rejects(
      client.events(
        "a",
        0,
        (event) => seen.push(event),
        new AbortController().signal,
      ),
      (error: unknown) =>
        error instanceof ServiceError && error.status === status,
    );
    assert.deepEqual(seen, []);
  }
});

test("a previous identity's live stream cannot publish into a new presentation", async () => {
  let push: ReadableStreamDefaultController<Uint8Array>;
  let cancelled = false;
  const stream = new ReadableStream<Uint8Array>({
    start(controller) {
      push = controller;
    },
    cancel() {
      cancelled = true;
    },
  });
  const client = new ProductClient("", async () => new Response(stream));
  const seen: unknown[] = [];
  const pending = client.events(
    "a",
    0,
    (event) => seen.push(event),
    new AbortController().signal,
  );
  client.invalidatePresentation();
  push!.enqueue(
    new TextEncoder().encode(
      'data: {"sequence":1,"session_id":"a","type":"assistant.delta","payload":{"text":"Ancienne identité"},"created_at":1}\n\n',
    ),
  );
  await pending;
  assert.deepEqual(seen, []);
  assert.equal(cancelled, true);
});

test("SSE distinguishes revocation and identity changes from renewable expiry", async () => {
  for (const code of ["identity_revoked", "identity_changed"]) {
    const client = new ProductClient(
      "",
      async () =>
        new Response(
          `event: authentication.expired\ndata: ${JSON.stringify({ code })}\n\n`,
        ),
    );
    await assert.rejects(
      client.events(
        "a",
        3,
        () => assert.fail("Unexpected event"),
        new AbortController().signal,
      ),
      (error: unknown) =>
        error instanceof ServiceError &&
        error.status === 401 &&
        error.code === code,
    );
  }
});

test("a stream carrying another session is cancelled immediately", async () => {
  let cancelled = false;
  const stream = new ReadableStream({
    start(c) {
      c.enqueue(
        new TextEncoder().encode(
          "data: " +
            JSON.stringify({
              sequence: 1,
              session_id: "other",
              type: "assistant.delta",
              payload: { text: "private" },
            }) +
            "\n\n",
        ),
      );
    },
    cancel() {
      cancelled = true;
    },
  });
  const client = new ProductClient("", async () => new Response(stream));
  await assert.rejects(
    client.events(
      "mine",
      0,
      () => assert.fail("foreign content rendered"),
      new AbortController().signal,
    ),
    /another session/,
  );
  assert.equal(cancelled, true);
});

test("a changed admission survives the streaming HTTP boundary as a typed 409", async () => {
  const client = new ProductClient(
    "",
    async () =>
      new Response(
        JSON.stringify({
          detail: {
            code: "session_readmission_required",
            message: "Le contexte a changé.",
          },
        }),
        { status: 409 },
      ),
  );
  await assert.rejects(
    client.events("s", 0, () => {}, new AbortController().signal),
    (e: unknown) =>
      e instanceof ServiceError &&
      e.status === 409 &&
      e.code === "session_readmission_required",
  );
});

test("a response from the previous presentation identity cannot be committed", async () => {
  let release: (v: Response) => void = () => {};
  const client = new ProductClient(
    "",
    () =>
      new Promise((resolve) => {
        release = resolve;
      }),
  );
  const old = client.request("/api/v1/sessions");
  client.invalidatePresentation();
  release(
    new Response(
      JSON.stringify({ sessions: [{ title: "Private previous user" }] }),
    ),
  );
  await assert.rejects(
    old,
    (e: unknown) => e instanceof StalePresentationResponse,
  );
});

test("closed-contract validation failures remain actionable without displaying rejected input", async () => {
  const client = new ProductClient(
    "",
    async () =>
      new Response(
        JSON.stringify({
          detail: [
            {
              type: "extra_forbidden",
              loc: ["body", "effective"],
              input: "private-response-data",
            },
          ],
        }),
        { status: 422 },
      ),
  );
  await assert.rejects(
    client.request("/api/v1/sessions/s/readmit"),
    (error: unknown) => {
      assert(error instanceof ServiceError);
      assert.equal(error.code, "invalid_request");
      assert.match(error.message, /paramètres/);
      assert.doesNotMatch(
        error.message,
        /private-response-data|effective|extra_forbidden/,
      );
      return true;
    },
  );
});
