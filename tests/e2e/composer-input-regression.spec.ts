/** Targeted input lifecycle regression: no account, source or inference. */
import { mkdtemp, writeFile, symlink, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import path from "node:path";
import assert from "node:assert/strict";
import { createServer } from "../../apps/console/node_modules/vite/dist/node/index.js";
import react from "../../apps/console/node_modules/@vitejs/plugin-react/dist/index.js";
import { chromium } from "../../apps/console/node_modules/playwright/index.mjs";
const root = path.resolve("apps/console"),
  temp = await mkdtemp(path.join(tmpdir(), "harness-composer-"));
await symlink(
  path.join(root, "node_modules"),
  path.join(temp, "node_modules"),
  "dir",
);
await writeFile(
  path.join(temp, "index.html"),
  '<div id="root"></div><script type="module" src="/fixture.tsx"></script>',
);
await writeFile(
  path.join(temp, "fixture.tsx"),
  `
import React,{useState} from 'react';import {createRoot} from 'react-dom/client';
import {ChatComposer} from '${root}/apps/web/src/components/chat/ChatComposer';
function App(){const [value,text]=useState(''),[busy,lock]=useState(false),[running,run]=useState(false);
return <><ChatComposer draftKey="same-session" value={value} onChange={text} disabled={busy} running={running} catalog={null} choice={null} onChoice={()=>{}} onUsage={()=>{}} onCancel={()=>run(false)} onSend={()=>{lock(true);setTimeout(()=>{text('');lock(false);run(true)},30)}}/><button data-testid="finish" onClick={()=>run(false)}>Terminer</button><output data-testid="state">{running?'running':'idle'}</output></>};createRoot(document.getElementById('root')!).render(<App/>);`,
);
const server = await createServer({
  configFile: false,
  root: temp,
  plugins: [react()],
  resolve: { alias: { "~": path.join(root, "apps/web/src") } },
  server: { host: "127.0.0.1", port: 0, fs: { allow: [temp, root] } },
});
let browser;
try {
  await server.listen();
  browser = await chromium.launch({ headless: true });
  const page = await browser.newPage();
  await page.goto(server.resolvedUrls!.local[0]);
  const editor = page.getByTestId("composer-editor");
  await editor.fill("Première question");
  await page.getByRole("button", { name: "Envoyer la question" }).click();
  await page.getByTestId("state").filter({ hasText: "running" }).waitFor();
  assert.equal((await editor.innerText()).trim(), "");
  assert.equal(await editor.getAttribute("contenteditable"), "true");
  await editor.fill("Question suivante");
  await page.getByTestId("finish").click();
  assert.equal(await editor.innerText(), "Question suivante");
  await editor.press("Control+Enter");
  await page.getByTestId("state").filter({ hasText: "running" }).waitFor();
  assert.equal((await editor.innerText()).trim(), "");
  console.log(
    "PASS: send clears text; drafting works during response; unlock preserves next draft; keyboard send clears too.",
  );
} finally {
  await browser?.close();
  await server.close();
  await rm(temp, { recursive: true, force: true });
}
