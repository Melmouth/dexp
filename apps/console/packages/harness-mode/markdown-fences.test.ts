import { test } from "node:test";
import assert from "node:assert/strict";
import {
  presentFenceTitle,
  extractPreCodeMeta,
} from "../../apps/web/src/components/chat/MarkdownCodeBlock.logic";
test("fence headers retain a plain business title without exposing the other metadata", () => {
  const node = {
    children: [
      {
        type: "element",
        tagName: "code",
        properties: {
          dataCodeMeta: 'title="Contrats actifs" internal_id="qa-private"',
        },
      },
    ],
  };
  assert.equal(presentFenceTitle(extractPreCodeMeta(node)), "Contrats actifs");
  assert.equal(presentFenceTitle("contracts.sql"), "contracts.sql");
  assert.equal(presentFenceTitle('title="Électricité 👩‍💻"'), "Électricité 👩‍💻");
});
test("fence headers reject private paths, credentials, markup and control characters", () => {
  for (const meta of [
    'file="/private/operator.env"',
    'title="C:\\Users\\private.txt"',
    'title="Bearer qa-canary"',
    'title="api_key=qa-canary"',
    'title="<img src=x>"',
    'title="Line\nbreak"',
  ])
    assert.equal(presentFenceTitle(meta), null, meta);
});
