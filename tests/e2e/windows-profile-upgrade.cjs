/** Persistent Chromium profile upgrade in a NEW, explicitly marked local fixture.
 * Only supplied binaries inside the QA root are launched, never the user demo.
 */
const fs=require('node:fs/promises');
const path=require('node:path');
const http=require('node:http');
const crypto=require('node:crypto');
const {spawn}=require('node:child_process');
const assert=require('node:assert/strict');

(async()=>{
  const root=path.resolve(process.argv[2]||'');
  assert.equal(await fs.readFile(path.join(root,'.harness-t3-qualification'),'utf8'),'data-harness-t3-qualification-v1\n');
  const {chromium}=require(path.join(root,'tools/playwright-core'));
  const previous=path.join(root,'profile-previous/app/data-harness.exe');
  const candidate=path.join(root,'portable/app/data-harness.exe');
  const state=path.join(root,'persistent-profile-fixture-'+crypto.randomUUID());
  await fs.mkdir(state);
  await fs.writeFile(path.join(state,'.harness-private-local-demo'),'data-harness-private-local-demo-v1\n');
  const server=http.createServer((req,res)=>{
    res.setHeader('Content-Security-Policy',"default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; font-src 'self'; connect-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'");
    if(req.url==='/console/fixture.js'){
      res.writeHead(200,{'Content-Type':'application/javascript','Cache-Control':'no-store'});
      return res.end('globalThis.fixtureReady=true;');
    }
    if(req.url==='/api/v1/status'){
      res.writeHead(200,{'Content-Type':'application/json'});
      return res.end(JSON.stringify({schema_version:1,presentation_version:2,version:'0.5.0',status:'ready',
        authentication:{configured:false,mode:'qualification_fixture'},providers:[]}));
    }
    if(req.url.startsWith('/console/')){
      res.writeHead(200,{'Content-Type':'text/html','Cache-Control':'no-store'});
      return res.end('<!doctype html><html lang="fr"><title>Recette de profil isolé</title><h1>Recette de profil isolé</h1><script src="/console/fixture.js"></script></html>');
    }
    res.writeHead(404);res.end();
  });
  await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
  const origin='http://127.0.0.1:'+server.address().port;
  const profile=path.join(root,'persistent-profile-backend.json');
  await fs.writeFile(profile,JSON.stringify({server_url:origin,external_link_origins:[]}));
  const receipt={schema_version:1,platform:process.platform,version:'0.5.0',status:'not_run',
    scope:'portable_0_4_1_to_0_5_0_persistent_chromium_profile_on_same_local_fixture_origin',
    mode:'explicit_private_local_demo_in_new_qa_directory',real_identity_provider:false,real_provider_account:false,
    source_connections:false,publisher_signed:false,user_demo_state_copied:false,checks:[],created_processes:[],
    limits:['This supplements actual NSIS0.4.0→0.5.0 installation tests; the0.4.1 profile is a new fixture, not a copied client profile.']};
  const hash=async file=>crypto.createHash('sha256').update(await fs.readFile(file)).digest('hex');
  let child,browser,childMainURL='',childRecord;
  async function requestOwnedQuit(url){
    assert.ok(url,'Owned main inspector is missing');
    await new Promise((resolve,reject)=>{
      const socket=new WebSocket(url);
      const timer=setTimeout(()=>{socket.close();reject(Error('Owned app.quit acknowledgement timed out'));},5000);
      socket.addEventListener('open',()=>socket.send(JSON.stringify({id:91,method:'Runtime.evaluate',params:{returnByValue:true,
        expression:"(()=>{const e=process.mainModule.require('electron');setImmediate(()=>e.app.quit());return true;})()"}})));
      socket.addEventListener('message',event=>{const frame=JSON.parse(String(event.data));if(frame.id!==91)return;
        clearTimeout(timer);socket.close();if(frame.result?.exceptionDetails)reject(Error('Owned app.quit rejected'));else resolve();});
      socket.addEventListener('error',error=>{clearTimeout(timer);reject(error);});
    });
  }
  async function closeOwned(strict=true){
    if(!child)return;
    let error;
    try{
      assert.equal(child.exitCode,null,'Owned application unexpectedly exited before app.quit');
      await requestOwnedQuit(childMainURL);
      if(browser){await browser.close().catch(()=>{});browser=null;}
      const deadline=Date.now()+10000;
      while(child.exitCode===null&&Date.now()<deadline)await new Promise(resolve=>setTimeout(resolve,25));
      assert.equal(child.exitCode,0,'Owned application exits normally after app.quit');
      childRecord.graceful_exit=true;
    }catch(failure){error=failure;childRecord.graceful_exit=false;childRecord.quit_error=failure.message;}
    if(browser){await browser.close().catch(()=>{});browser=null;}
    if(Number.isInteger(child.pid)&&child.exitCode===null){
      childRecord.forced_cleanup=true;
      await new Promise(resolve=>{
        const stop=spawn(path.join(process.env.SystemRoot||'C:\\Windows','System32/taskkill.exe'),['/PID',String(child.pid),'/T','/F'],{windowsHide:true,stdio:'ignore'});
        stop.once('close',resolve);stop.once('error',resolve);
      });
    }
    child=null;childMainURL='';
    if(error&&strict)throw error;
  }
  async function launch(executable,version){
    assert.ok(executable.startsWith(root+path.sep));
    const env={HARNESS_DESKTOP_PROFILE:profile,HARNESS_ALLOW_LOCAL_BACKEND:'1',HARNESS_DESKTOP_MODE:'private_local_demo',
      HARNESS_DESKTOP_DEMO_STATE:state,HARNESS_DESKTOP_QUALIFICATION:'1',TEMP:path.join(root,'tmp'),TMP:path.join(root,'tmp')};
    for(const key of ['SystemRoot','SystemDrive','WINDIR','COMSPEC'])if(process.env[key])env[key]=process.env[key];
    env.PATH=path.join(process.env.SystemRoot||'C:\\Windows','System32');
    let stderr='',browserURL='',mainURL='';
    child=spawn(executable,['--inspect=0','--remote-debugging-port=0'],{env,cwd:root,stdio:['ignore','pipe','pipe'],windowsHide:false});
    childRecord={pid:child.pid,executable,expected_version:version,graceful_exit:false,forced_cleanup:false};
    receipt.created_processes.push(childRecord);
    child.on('error',error=>{stderr+='\n'+error.message;});
    child.stderr.on('data',chunk=>{stderr=(stderr+String(chunk)).slice(-50000);
      browserURL=stderr.match(/DevTools listening on (ws:\/\/[^\s]+)/)?.[1]||browserURL;
      mainURL=stderr.match(/Debugger listening on (ws:\/\/[^\s]+)/)?.[1]||mainURL;});
    const deadline=Date.now()+25000;
    while((!browserURL||!mainURL)&&Date.now()<deadline&&child.exitCode===null)await new Promise(resolve=>setTimeout(resolve,50));
    assert.ok(browserURL&&mainURL,'Owned application debugging transports missing: '+stderr.slice(-1000));
    childMainURL=mainURL;
    browser=await chromium.connectOverCDP(browserURL);
    let page;
    for(let i=0;i<100&&!page;i++){page=browser.contexts()[0]?.pages()[0];if(!page)await new Promise(resolve=>setTimeout(resolve,50));}
    assert.ok(page);await page.waitForFunction(()=>globalThis.fixtureReady===true);
    assert.equal(await page.evaluate(()=>globalThis.harnessDesktop.version()),version);
    const observed=await new Promise((resolve,reject)=>{
      const socket=new WebSocket(mainURL),timer=setTimeout(()=>{socket.close();reject(Error('Main profile inspection timeout'));},5000);
      socket.addEventListener('open',()=>socket.send(JSON.stringify({id:1,method:'Runtime.evaluate',params:{returnByValue:true,
        expression:"(()=>{const e=process.mainModule.require('electron');const p=e.BrowserWindow.getAllWindows()[0].webContents.getLastWebPreferences();return {sandbox:p.sandbox,nodeIntegration:p.nodeIntegration,contextIsolation:p.contextIsolation,userData:e.app.getPath('userData')};})()"}})));
      socket.addEventListener('message',event=>{const frame=JSON.parse(String(event.data));if(frame.id!==1)return;
        clearTimeout(timer);socket.close();if(frame.result?.exceptionDetails)reject(Error('Main profile inspection failed'));else resolve(frame.result?.result?.value);});
      socket.addEventListener('error',reject);
    });
    assert.equal(path.resolve(observed.userData).toLowerCase(),state.toLowerCase());
    assert.equal(observed.sandbox,true);assert.equal(observed.contextIsolation,true);assert.equal(observed.nodeIntegration,false);
    assert.equal(await page.evaluate(()=>typeof globalThis.require),'undefined');
    receipt.checks.push({name:'isolated_persistent_profile_and_closed_sandbox_'+version,status:'passed'});
    return page;
  }
  try{
    receipt.previous_payload_sha256=await hash(path.join(root,'profile-previous/app/resources/app.asar'));
    receipt.candidate_payload_sha256=await hash(path.join(root,'portable/app/resources/app.asar'));
    let page=await launch(previous,'0.4.1');
    await page.evaluate(()=>localStorage.setItem('qa-business-display-preference','condensed-fr-dark'));
    // Electron uses its own persistent partition. CDP's default BrowserContext
    // cookie API can point elsewhere; use the actual owned renderer session.
    await page.evaluate(()=>{document.cookie='qa-profile-canary=nonsecret-qualification; Path=/; Max-Age=3600; SameSite=Strict';});
    assert.equal(await page.evaluate(()=>localStorage.getItem('qa-business-display-preference')),'condensed-fr-dark');
    assert.match(await page.evaluate(()=>document.cookie),/qa-profile-canary=nonsecret-qualification/);
    await closeOwned();assert.equal((await fetch(origin+'/api/v1/status')).status,200);
    receipt.checks.push({name:'previous_client_closes_and_backend_stays_available',status:'passed'});
    page=await launch(candidate,'0.5.0');
    assert.equal(await page.evaluate(()=>localStorage.getItem('qa-business-display-preference')),'condensed-fr-dark');
    assert.match(await page.evaluate(()=>document.cookie),/qa-profile-canary=nonsecret-qualification/);
    receipt.checks.push({name:'new_version_reloads_same_origin_local_storage_preference_and_persistent_cookie',status:'passed'});
    await closeOwned();assert.equal((await fetch(origin+'/api/v1/status')).status,200);
    receipt.checks.push({name:'new_client_closes_and_backend_stays_available',status:'passed'});
    receipt.status='passed';receipt.persistent_profile_path=state;receipt.backend_origin_unchanged=true;
    receipt.cookie_verification='actual_renderer_partition_before_and_after_upgrade';
  }catch(error){receipt.status='failed';receipt.failure=error.message;}
  finally{
    await closeOwned(false);await new Promise(resolve=>server.close(resolve));
    receipt.only_created_processes_stopped=true;
    await fs.writeFile(path.join(root,'profile-upgrade-qualification.json'),JSON.stringify(receipt,null,2)+'\n');
    console.log(JSON.stringify(receipt));if(receipt.status!=='passed')process.exitCode=1;
  }
})().catch(error=>{console.error(error);process.exitCode=1;});
