/** Native Windows portable qualification. Only the PID created below may be stopped. */
const fs = require("node:fs/promises");
const path = require("node:path");
const http = require("node:http");
const { spawn } = require("node:child_process");
const assert = require("node:assert/strict");
(async () => {
  const root = path.resolve(process.argv[2] || "");
  assert.equal(
    await fs.readFile(
      path.join(root, ".harness-windows-qualification"),
      "utf8",
    ),
    "data-harness-windows-qualification-v1\n",
  );
  const { chromium } = require(path.join(root, "tools/playwright-core"));
  const fixtureSessionId = 'windows-session';
  const choice = {provider_instance_id:'native-primary',model_id:'fixture-model',
    model_options:{reasoning_effort:'medium'},catalog_revision:'windows-fixture-v2'};
  let session = {id:fixtureSessionId,user_id:'native-windows-fixture',workspace_id:'qualification',
    provider:'codex',account_id:'fixture-account',binding_id:'fixture-binding-1',status:'active',
    title:'Analyse des contrats',title_source:'auto',title_revision:1,title_status:'ready',
    selection:{...choice,driver_kind:'codex',requested:choice,effective:{...choice,status:'submitted_not_confirmed'}}};
  const catalogue = {presentation_version:2,catalog_revision:choice.catalog_revision,defaults:choice,instances:[{
    id:'native-primary',driver_kind:'codex',label:'Compte de recette',connection_mode:'native_subscription',billing_mode:'subscription',status:'ready',
    models:[{id:'fixture-model',label:'Modèle de recette',is_default:true,qualified:true,access_status:'not_verified',
      options:[{id:'reasoning_effort',type:'select',role:'reasoning',label:'Raisonnement',default:'medium',
        options:[{value:'medium',label:'Standard'},{value:'high',label:'Approfondi'}]}]}]}]};
  const markdown = '# Résultat de recette\n\nUne réponse **métier** et lisible.\n\n| Organisation | Contrats |\n|---|---:|\n| Genève | 12 |\n\n```sql\nSELECT organisation FROM contracts;\n```\n\n```mermaid\nflowchart LR\n A[Contrat] --> B[Fournisseur]\n```';
  const history = {presentation_version:2,snapshot_sequence:100,items:[
    {kind:'message',id:'fixture-user',role:'user',channel:'user',text:'Analyser les contrats',complete:true,first_sequence:1,last_sequence:1,task_id:'fixture-task'},
    ...Array.from({length:6},(_,i)=>({kind:'activity',id:`fixture-call-${i}`,activity_id:`fixture-call-${i}`,group_id:'fixture-group',
      task_id:'fixture-task',name:'describe_schema',label:'Lecture des contrats',status:i===2?'failed':'completed',
      details:{resource:'reporting.contracts',ordinal:i},first_sequence:10+i,last_sequence:20+i})),
    {kind:'message',id:'fixture-final',role:'assistant',channel:'final',text:markdown,complete:true,first_sequence:90,last_sequence:90,task_id:'fixture-task'}
  ],has_more:false,next_cursor:null};
  const streamEvents = [], messageBodies = [];
  let usageReads=0,titleWrites=0,selectionWrites=0,streamChunks=0;
  const contentSecurityPolicy="default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; font-src 'self'; connect-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'";
  const requests=[];
  async function waitFixture(predicate,label){
    const deadline=Date.now()+10000;
    while(!predicate()&&Date.now()<deadline)await new Promise(resolve=>setTimeout(resolve,25));
    assert.ok(predicate(),label);
  }
  async function requestOwnedQuit(url){
    assert.ok(url,'Owned main inspector is missing');
    await new Promise((resolve,reject)=>{
      const socket=new WebSocket(url);
      const timer=setTimeout(()=>{socket.close();reject(Error('Owned app.quit acknowledgement timed out'));},5000);
      socket.addEventListener('open',()=>socket.send(JSON.stringify({id:91,method:'Runtime.evaluate',params:{returnByValue:true,
        expression:"(()=>{const e=process.mainModule.require('electron');setImmediate(()=>e.app.quit());return true;})()"}})));
      socket.addEventListener('message',event=>{const result=JSON.parse(String(event.data));if(result.id!==91)return;
        clearTimeout(timer);socket.close();if(result.result?.exceptionDetails)reject(Error('Owned app.quit rejected'));else resolve();});
      socket.addEventListener('error',error=>{clearTimeout(timer);reject(error);});
    });
  }
  function event(type,payload){const e={presentation_version:2,sequence:101+streamEvents.length,session_id:fixtureSessionId,
    task_id:'fixture-live-task',type,payload,created_at:1};streamEvents.push(e);return e;}
  const server = http.createServer(async (req, res) => {
    res.setHeader('Content-Security-Policy',contentSecurityPolicy);
    const url = new URL(req.url, "http://127.0.0.1");
    requests.push(`${req.method} ${url.pathname}`);
    const json = (v,status=200) => {
      res.writeHead(status, { "Content-Type": "application/json" });
      res.end(JSON.stringify(v));
    };
    if (url.pathname === "/api/v1/status")
      return json({
        schema_version: 1,
        presentation_version: 2,
        status: "ready",
        version: "0.5.0",
        authentication: {
          mode: "qualification_fixture",
          configured: false,
          login_url: "/auth/login",
        },
        providers: [
          { id: "codex", status: "ready" },
          { id: "claude", status: "disabled" },
        ],
      });
    if (url.pathname === "/api/v1/me")
      return json({
        user_id: "native-windows-fixture",
        display_name: "Recette Windows",
        workspaces: [{ id: "qualification", label: "Qualification" }],
        accounts: [{account_id:'fixture-account',provider:'codex',provider_instance_id:'native-primary',label:'Compte de recette',status:'connected'}],
      });
    if (url.pathname === "/api/v1/model-catalog") return json(catalogue);
    if (url.pathname === "/api/v1/sessions") return json({ sessions: [session] });
    if (url.pathname.endsWith('/history')) return json(history);
    if (url.pathname.endsWith('/stream')) {
      res.writeHead(200,{'Content-Type':'text/event-stream'});
      res.socket?.setNoDelay(true);res.flushHeaders();
      for(const e of streamEvents.filter(e=>e.sequence>Number(url.searchParams.get('after')||0))){
        const bytes=Buffer.from(`data: ${JSON.stringify(e)}\n\n`);
        for(let i=0;i<bytes.length;i+=7){
          if(res.destroyed)break;
          res.write(bytes.subarray(i,i+7));streamChunks++;
          await new Promise(resolve=>setTimeout(resolve,1));
        }
      }
      res.end();return;
    }
    if (url.pathname === '/api/v1/usage') {
      usageReads++;
      return json({presentation_version:2,scope:{workspace_id:'qualification',session_id:fixtureSessionId},
        usage:{status:'reported',input_tokens:1234,output_tokens:567,source:'qualification_fixture',observed_at:1},
        cost:{status:'unavailable',amount:null,currency:null,source:null},
        quota:{status:'unavailable',windows:[],observed_at:null},limits:[]});
    }
    if (req.method==='POST') {
      let raw='';for await(const chunk of req)raw+=chunk;
      const body=raw?JSON.parse(raw):{};
      if(url.pathname.endsWith('/messages')) {
        messageBodies.push(body);
        event('user.message',{message_id:'live-user',channel:'user',text:body.text});
        event('assistant.delta',{message_id:'live-final',channel:'final',text:'Résultat confirmé 👩‍💻',complete:false});
        event('assistant.final',{message_id:'live-final',channel:'final',text:'Résultat confirmé 👩‍💻',complete:true});
        event('task.completed',{});
        return json({task_id:'fixture-live-task',replayed:false},202);
      }
      if(url.pathname.endsWith('/title')) {
        if(body.expected_revision!==session.title_revision)return json({detail:{code:'title_revision_conflict'}},409);
        titleWrites++;
        session={...session,title:body.title,title_source:'manual',title_revision:session.title_revision+1};
        return json(session);
      }
      if(url.pathname.endsWith('/readmit')) {
        selectionWrites++;
        session={...session,binding_id:`fixture-binding-${selectionWrites+1}`,selection:{...body,driver_kind:'codex',requested:body,
          effective:{...body,status:'submitted_not_confirmed'}}};
        return json(session);
      }
    }
    if (url.pathname.startsWith("/console/")) {
      const name = url.pathname.slice("/console/".length) || "index.html";
      const file = path.resolve(root, "web", decodeURIComponent(name));
      if (!file.startsWith(path.join(root, "web") + path.sep)) {
        res.writeHead(403);
        return res.end();
      }
      try {
        const bytes = await fs.readFile(file);
        res.writeHead(200, {
          "Content-Type": name.endsWith(".js")
            ? "application/javascript"
            : name.endsWith(".css")
              ? "text/css"
              : name.endsWith('.woff2') ? 'font/woff2' : name.endsWith('.woff') ? 'font/woff' : "text/html",
          "Cache-Control": "no-store",
        });
        return res.end(bytes);
      } catch {
        res.writeHead(404);
        return res.end();
      }
    }
    res.writeHead(404);
    res.end();
  });
  await new Promise((r) => server.listen(0, "127.0.0.1", r));
  const origin = "http://127.0.0.1:" + server.address().port;
  const state = path.join(root, "state");
  await fs.mkdir(state);
  await fs.writeFile(
    path.join(state, ".harness-qualification-state"),
    "data-harness-qualification-state-v1\n",
  );
  const profile = path.join(root, "backend.json");
  await fs.writeFile(
    profile,
    JSON.stringify({ server_url: origin, external_link_origins: [] }),
  );
  await fs.mkdir(path.join(root, "tmp"), { recursive: true });
  const env = {
    HARNESS_DESKTOP_PROFILE: profile,
    HARNESS_ALLOW_LOCAL_BACKEND: "1",
    HARNESS_DESKTOP_QUALIFICATION: "1",
    HARNESS_DESKTOP_QUALIFICATION_STATE: state,
    TEMP: path.join(root, "tmp"),
    TMP: path.join(root, "tmp"),
  };
  for (const key of ["SystemRoot", "SystemDrive", "WINDIR", "COMSPEC"])
    if (process.env[key]) env[key] = process.env[key];
  env.PATH = path.join(process.env.SystemRoot || "C:\\Windows", "System32");
  let child,
    browser,
    stderr = "",
    browserURL = "",
    nodeURL = "";
  const receipt = {
    schema_version: 1,
    platform: process.platform,
    version: "0.5.0",
    presentation_version:2,
    scope: "native_packaged_windows_desktop_with_local_http_identity_fixture",
    real_identity_provider: false,
    real_provider_account: false,
    source_connections: false,
    publisher_signed: false,
    checks: [],
  };
  try {
    child = spawn(
      path.join(root, "app/data-harness.exe"),
      ["--inspect=0", "--remote-debugging-port=0"],
      { env, cwd: root, stdio: ["ignore", "pipe", "pipe"], windowsHide: false },
    );
    receipt.created_pid = child.pid;
    child.stderr.on("data", (chunk) => {
      stderr = (stderr + String(chunk)).slice(-100000);
      browserURL =
        stderr.match(/DevTools listening on (ws:\/\/[^\s]+)/)?.[1] ||
        browserURL;
      nodeURL =
        stderr.match(/Debugger listening on (ws:\/\/[^\s]+)/)?.[1] || nodeURL;
    });
    child.on("error", (error) => {
      stderr += "\n" + error.message;
    });
    const deadline = Date.now() + 25000;
    while (!browserURL && Date.now() < deadline && child.exitCode === null)
      await new Promise((r) => setTimeout(r, 100));
    if (!browserURL)
      throw new Error(
        "Native Windows process did not expose the qualification transport: " +
          stderr.slice(-2000),
      );
    browser = await chromium.connectOverCDP(browserURL);
    let page = browser.contexts()[0]?.pages()[0];
    for (let i = 0; !page && i < 100; i++) {
      await new Promise((r) => setTimeout(r, 100));
      page = browser.contexts()[0]?.pages()[0];
    }
    assert.ok(page, "Native Windows window created");
    await page
      .getByRole("heading", { name: "Que souhaitez-vous comprendre ?" })
      .waitFor({ timeout: 15000 });
    receipt.checks.push({
      name: "windows_native_window_and_remote_renderer",
      status: "passed",
    });
    const observed = await new Promise((resolve, reject) => {
      const socket = new WebSocket(nodeURL);
      const timer = setTimeout(() => {
        socket.close();
        reject(new Error("Main inspection timed out"));
      }, 5000);
      socket.addEventListener("open", () =>
        socket.send(
          JSON.stringify({
            id: 1,
            method: "Runtime.evaluate",
            params: {
              expression:
                "(()=>{const e=process.mainModule.require('electron');const p=e.BrowserWindow.getAllWindows()[0].webContents.getLastWebPreferences();return {sandbox:p.sandbox,nodeIntegration:p.nodeIntegration,contextIsolation:p.contextIsolation,webviewTag:p.webviewTag,userData:e.app.getPath('userData'),argv:process.argv};})()",
              returnByValue: true,
            },
          }),
        ),
      );
      socket.addEventListener("message", (e) => {
        const data = JSON.parse(String(e.data));
        if (data.id !== 1) return;
        clearTimeout(timer);
        socket.close();
        if (data.result?.exceptionDetails)
          reject(new Error("Main inspection failed"));
        else resolve(data.result?.result?.value);
      });
      socket.addEventListener("error", reject);
    });
    assert.equal(observed.sandbox, true);
    assert.equal(observed.contextIsolation, true);
    assert.equal(observed.nodeIntegration, false);
    assert.equal(observed.webviewTag, false);
    assert.equal(
      path.resolve(observed.userData).toLowerCase(),
      state.toLowerCase(),
    );
    assert.ok(!observed.argv.includes("--no-sandbox"));
    receipt.observed = observed;
    receipt.checks.push({
      name: "windows_sandbox_and_fresh_profile_isolation",
      status: "passed",
    });
    assert.equal(
      await page.evaluate(() => typeof globalThis.require),
      "undefined",
    );
    assert.equal(
      await page.evaluate(() => typeof globalThis.process),
      "undefined",
    );
    assert.equal(
      await page.evaluate(() =>
        Object.keys(globalThis.harnessDesktop).sort().join(","),
      ),
      "login,openExternal,version",
    );
    assert.equal(
      await page.evaluate(() => globalThis.harnessDesktop.version()),
      "0.5.0",
    );
    const denied = await page.evaluate(async () => {
      try {
        await globalThis.harnessDesktop.openExternal(
          "file:///C:/Windows/win.ini",
        );
        return false;
      } catch {
        return true;
      }
    });
    assert.equal(denied, true);
    receipt.checks.push({
      name: "windows_closed_bridge_and_forbidden_file_link",
      status: "passed",
    });
    const pageErrors=[];
    page.on('pageerror',error=>pageErrors.push(String(error)));
    await page.getByRole('button',{name:/Analyse des contrats/}).click();
    const editor=page.getByTestId('composer-editor');await editor.waitFor();
    await page.getByRole('heading',{name:'Résultat de recette',exact:true}).waitFor();
    await page.locator('[data-markdown-mermaid] svg').waitFor({timeout:15000});
    await page.locator('.t3-highlight span').first().waitFor({timeout:15000});
    assert.equal(await page.locator('.chat-markdown table').count(),1);
    assert.equal(await page.locator('.chat-markdown pre code').count()>=1,true);
    await page.getByRole('button',{name:/6 consultations/}).click();
    await page.getByRole('button',{name:/Lecture des contrats/}).first().click();
    await page.locator('[data-activity-details]').waitFor();
    assert.match(await page.locator('[data-activity-details]').first().innerText(),/reporting.contracts/);
    assert.match(await page.getByTestId('t3-timeline').innerText(),/à vérifier/);
    receipt.checks.push({name:'windows_t3_markdown_mermaid_and_durable_tool_activity',status:'passed'});
    await editor.fill('Quelle est la situation ?');await editor.press('Shift+Enter');await editor.press('a');
    assert.equal(messageBodies.length,0);await editor.press('Control+Enter');
    await page.waitForFunction(()=>document.body.textContent.includes('Résultat confirmé 👩‍💻'));
    await page.locator('[data-message-id="live-final"]').getByRole('button',{name:'Copier la réponse',exact:true}).waitFor();
    assert.equal(messageBodies.length,1);assert.match(messageBodies[0].text,/situation \?\na$/);
    assert.equal(typeof messageBodies[0].idempotency_key,'string');
    assert.ok(streamChunks>1);
    receipt.checks.push({name:'windows_composer_keyboard_and_scheduled_utf8_stream',status:'passed'});
    await editor.fill('/usage');await editor.press('Control+Enter');
    await page.getByRole('dialog',{name:'Utilisation',exact:true}).waitFor();
    assert.match(await page.getByRole('dialog').innerText(),/1234/);
    await page.getByRole('button',{name:'Fermer',exact:true}).click();
    await editor.fill('/cost');await editor.press('Control+Enter');
    await page.getByRole('dialog',{name:'Coût',exact:true}).waitFor();
    assert.match(await page.getByRole('dialog').innerText(),/Non disponible/);
    await page.getByRole('button',{name:'Fermer',exact:true}).click();
    assert.equal(messageBodies.length,1);assert.equal(usageReads,2);
    receipt.checks.push({name:'windows_usage_and_cost_commands_without_model_call',status:'passed'});
    await page.keyboard.press('F2');
    await page.getByRole('dialog',{name:'Renommer la conversation'}).getByRole('textbox').fill('Contrats — février 👩‍💻');
    await page.getByRole('button',{name:'Enregistrer le titre'}).click();
    await page.getByRole('heading',{name:'Contrats — février 👩‍💻'}).waitFor();assert.equal(titleWrites,1);
    await page.getByRole('button',{name:'Réglages',exact:true}).click();
    await page.getByRole('menuitemradio',{name:'Approfondi'}).click();
    await waitFixture(()=>selectionWrites===1,'Effort update reached backend once');
    assert.equal(selectionWrites,1);await page.keyboard.press('Escape');
    receipt.checks.push({name:'windows_title_cas_and_model_effort',status:'passed'});
    await page.reload();await page.getByRole('button',{name:/Contrats — février/}).click();
    await page.getByRole('heading',{name:'Résultat de recette',exact:true}).waitFor();
    await page.locator('[data-markdown-mermaid] svg').waitFor({timeout:15000});
    await page.locator('.t3-highlight span').first().waitFor({timeout:15000});
    await page.waitForFunction(()=>document.body.textContent.includes('Résultat confirmé 👩‍💻'));
    await page.locator('[data-message-id="live-final"]').getByRole('button',{name:'Copier la réponse',exact:true}).waitFor();
    assert.equal(messageBodies.length,1);assert.equal(titleWrites,1);assert.equal(selectionWrites,1);
    assert.deepEqual(pageErrors,[]);
    receipt.checks.push({name:'windows_reopen_history_does_not_repeat_actions',status:'passed'});
    receipt.fixture_counts={messages:messageBodies.length,usage_reads:usageReads,title_writes:titleWrites,selection_writes:selectionWrites,stream_write_chunks:streamChunks};
    receipt.content_security_policy=contentSecurityPolicy;
    receipt.requests=requests;receipt.page_errors=pageErrors;
    receipt.limits=['Deterministic local presentation fixture; no real IdP, provider account, source or model qualification is inferred.'];
    await page.screenshot({ path: path.join(root, "windows-desktop.png") });
    receipt.status = "passed";
  } catch (error) {
    receipt.status = "failed";
    receipt.error = error.message;
  } finally {
    receipt.graceful_exit=false;receipt.forced_cleanup=false;
    if(child&&Number.isInteger(child.pid)&&child.exitCode===null){
      try{
        await requestOwnedQuit(nodeURL);
        if(browser){await browser.close().catch(()=>{});browser=null;}
        await waitFixture(()=>child.exitCode!==null,'Owned application exits after app.quit');
        assert.equal(child.exitCode,0,'Owned application normal exit');
        receipt.graceful_exit=true;
      }catch(error){
        receipt.graceful_exit_error=error.message;receipt.status='failed';
      }
    }
    if (browser) await browser.close().catch(() => {});
    if (child && Number.isInteger(child.pid) && child.exitCode === null) {
      receipt.forced_cleanup=true;
      await new Promise((resolve) => {
        const stop = spawn(
          path.join(
            process.env.SystemRoot || "C:\\Windows",
            "System32/taskkill.exe",
          ),
          ["/PID", String(child.pid), "/T", "/F"],
          { windowsHide: true, stdio: "ignore" },
        );
        stop.once("close", resolve);
        stop.once("error", resolve);
      });
    }
    receipt.only_created_process_stopped = true;
    const response = await fetch(origin + "/api/v1/status");
    assert.equal(response.status, 200);
    receipt.checks.push({
      name: "closing_client_does_not_stop_backend_fixture",
      status: receipt.graceful_exit?'passed':'failed',
    });
    if(!receipt.graceful_exit)receipt.status='failed';
    await new Promise((r) => server.close(r));
    await fs.writeFile(
      path.join(root, "windows-qualification.json"),
      JSON.stringify(receipt, null, 2) + "\n",
    );
    console.log(JSON.stringify(receipt));
    if (receipt.status !== "passed") process.exitCode = 1;
  }
})().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
