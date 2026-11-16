import { test } from "node:test";
import assert from "node:assert/strict";
import {
  validateProfile,
  allowedNavigation,
  allowedExternal,
  validateSender,
} from "./desktop-policy";
const profile = validateProfile({
  server_url: "https://client.example",
  external_link_origins: ["https://idp.example"],
});
test("production profile rejects HTTP, tokens, alternate fields and execution settings", () => {
  for (const config of [
    { server_url: "http://client.example" },
    { server_url: "https://user:token@client.example" },
    { server_url: "https://client.example?token=x" },
    { server_url: "https://client.example", command: "sh" },
    { server_url: "https://client.example/api" },
    { server_url: "http://127.0.0.1:8000" },
  ])
    assert.throws(() => validateProfile(config));
  assert.equal(
    validateProfile({ server_url: "http://127.0.0.1:8000" }, true).server_url,
    "http://127.0.0.1:8000",
  );
});
test("navigation stays on approved business origin, no terminal/config/auth navigation", () => {
  assert.ok(allowedNavigation("https://client.example/console/", profile));
  for (const url of [
    "https://evil.example/console/",
    "https://client.example/admin/",
    "file:///tmp/console",
    "javascript:alert(1)",
    "https://client.example/auth/login",
  ])
    assert.equal(allowedNavigation(url, profile), false);
});
test("IPC rejects cross-window, child frame, forged origin, unapproved navigation", () => {
  assert.doesNotThrow(() =>
    validateSender(4, "https://client.example/console/", true, 4, profile),
  );
  for (const p of [
    [5, "https://client.example/console/", true],
    [4, "https://evil.example/console/", true],
    [4, "https://client.example/console/", false],
    [4, "https://client.example/admin/", true],
  ] as const)
    assert.throws(() => validateSender(p[0], p[1], p[2], 4, profile));
});
test("external URLs have exact allowlisted origin and no credentials or fragment", () => {
  assert.ok(
    allowedExternal("https://idp.example/authorize?state=public", profile),
  );
  for (const u of [
    "https://idp.example.evil.org",
    "https://evil.example",
    "https://user:secret@idp.example",
    "file:///tmp/secret",
    "https://idp.example#token=bad",
  ])
    assert.equal(allowedExternal(u, profile), false);
});
