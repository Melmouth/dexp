// Emits the actual TypeScript client request for backend HTTP contract tests.
// No server, account or model is contacted.
import { ProductClient } from "../packages/harness-mode/client";
import {
  KnowledgeClient,
  type KnowledgeItem,
} from "../packages/harness-mode/knowledge";

const input = JSON.parse(process.argv[2]!);
const requests: { path: string; method: string; body: unknown }[] = [];
const fetcher = (async (url, init) => {
  requests.push({
    path: String(url),
    method: init?.method ?? "GET",
    body: JSON.parse(String(init?.body)),
  });
  return Response.json({ item: input.item });
}) as typeof fetch;
const client = new KnowledgeClient(
  new ProductClient("", fetcher),
  input.workspace,
);
const item = input.item as KnowledgeItem;
if (input.action === "policy")
  await client.policy(item, input.policy, input.key);
else if (input.action === "certify")
  await client.mutate(item, "certify", input.key, input.reason, input.policy);
else throw new Error("Unsupported contract command");
process.stdout.write(JSON.stringify(requests[0]));
