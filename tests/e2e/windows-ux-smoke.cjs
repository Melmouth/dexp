/** Read-only packaged Windows UX smoke. Only its new QA process may be closed. */
const fs = require('node:fs/promises');
const path = require('node:path');
const crypto = require('node:crypto');
const { spawn } = require('node:child_process');
const assert = require('node:assert/strict');
(async () => {
  assert.equal(process.platform, 'win32', 'Run with native Windows Node');
  const [qaArg, portableArg, playwrightArg, expectedAsar, expectedVersion] = process.argv.slice(2);
  assert(qaArg && portableArg && playwrightArg && expectedAsar && expectedVersion,
    'Pass new QA root, prepared portable, public playwright-core, admitted ASAR SHA-256 and admitted product version');
  assert.match(expectedAsar, /^[a-f0-9]{64}$/, 'Expected ASAR hash must come from the admitted distribution');
  assert.match(expectedVersion, /^\d+\.\d+\.\d+(?:[-+][A-Za-z0-9.-]+)?$/, 'Expected product version is required');
  const qa = path.resolve(qaArg), portable = path.resolve(portableArg);
  const { chromium } = require(path.resolve(playwrightArg));
  const asar = await fs.readFile(path.join(portable, 'app/resources/app.asar'));
  assert.equal(crypto.createHash('sha256').update(asar).digest('hex'), expectedAsar);
  await fs.mkdir(qa); // Never adopt or copy an existing profile.
  const state = path.join(qa, 'state'); await fs.mkdir(state);
  await fs.writeFile(path.join(state, '.harness-qualification-state'), 'data-harness-qualification-state-v1\n');
  const profile = JSON.parse(await fs.readFile(path.join(portable, 'backend.json'), 'utf8'));
  assert.match(profile.server_url, /^http:\/\/127\.0\.0\.1:\d{1,5}$/, 'Only an explicit local qualification backend is allowed');
  const profilePath = path.join(qa, 'backend.json'); await fs.writeFile(profilePath, JSON.stringify(profile));
  const origin = profile.server_url;
  const initialStatus = await fetch(origin + '/api/v1/status');
  assert.equal(initialStatus.status, 200);
  const serviceStatus = await initialStatus.json();
  assert.equal(serviceStatus.presentation_version, 2); assert.equal(serviceStatus.version, expectedVersion);
  const env = { HARNESS_DESKTOP_PROFILE: profilePath, HARNESS_ALLOW_LOCAL_BACKEND: '1',
    HARNESS_DESKTOP_QUALIFICATION: '1', HARNESS_DESKTOP_QUALIFICATION_STATE: state,
    TEMP: path.join(qa, 'tmp'), TMP: path.join(qa, 'tmp') };
  await fs.mkdir(env.TEMP);
  for (const key of ['SystemRoot', 'SystemDrive', 'WINDIR', 'COMSPEC']) if (process.env[key]) env[key] = process.env[key];
  env.PATH = path.join(process.env.SystemRoot || 'C:\\Windows', 'System32');
  const receipt = { schema_version: 1, product_version: expectedVersion, status: 'not_run',
    scope: 'Packaged Windows login screen, read-only against local deployed backend',
    asar_sha256: expectedAsar, no_account_connected: true, no_message_sent: true,
    no_user_state_copied: true, existing_user_processes_touched: false, forced_cleanup: false, checks: [] };
  let child, browser, stderr = '', browserURL = '', nodeURL = '';
  async function wait(predicate, timeout = 15000) {
    const end = Date.now() + timeout;
    while (!predicate() && Date.now() < end) await new Promise(resolve => setTimeout(resolve, 50));
    assert(predicate(), 'Owned process readiness/termination timed out');
  }
  async function mainEvaluate(expression) {
    assert(nodeURL, 'Owned main inspector missing');
    return new Promise((resolve, reject) => {
      const socket = new WebSocket(nodeURL);
      const timer = setTimeout(() => { socket.close(); reject(Error('Owned main inspector timed out')); }, 5000);
      socket.addEventListener('open', () => socket.send(JSON.stringify({ id: 1, method: 'Runtime.evaluate', params: { expression, returnByValue: true } })));
      socket.addEventListener('message', event => { const result = JSON.parse(String(event.data)); if (result.id !== 1) return;
        clearTimeout(timer); socket.close();
        if (result.result?.exceptionDetails) reject(Error('Owned main evaluation rejected'));
        else resolve(result.result?.result?.value);
      });
      socket.addEventListener('error', () => { clearTimeout(timer); reject(Error('Owned inspector connection failed')); });
    });
  }
  try {
    child = spawn(path.join(portable, 'app/data-harness.exe'), ['--inspect=0', '--remote-debugging-port=0'],
      { env, cwd: qa, stdio: ['ignore', 'pipe', 'pipe'], windowsHide: false });
    receipt.created_pid = child.pid;
    child.stderr.on('data', chunk => { stderr = (stderr + String(chunk)).slice(-40000);
      browserURL = stderr.match(/DevTools listening on (ws:\/\/[^\s]+)/)?.[1] || browserURL;
      nodeURL = stderr.match(/Debugger listening on (ws:\/\/[^\s]+)/)?.[1] || nodeURL;
    });
    child.on('error', () => { receipt.process_launch_error = true; });
    await wait(() => Boolean(browserURL && nodeURL) || child.exitCode !== null, 25000);
    assert(browserURL && nodeURL, 'Native QA inspector unavailable');
    browser = await chromium.connectOverCDP(browserURL);
    let page;
    await wait(() => Boolean(page = browser.contexts().flatMap(context => context.pages())[0]));
    const unsafeRequests = [], errors = [];
    page.on('pageerror', error => errors.push(error.name));
    page.on('request', request => { if (!['GET', 'HEAD', 'OPTIONS'].includes(request.method())) unsafeRequests.push(request.method()); });
    await page.getByRole('button', { name: 'Se connecter dans le navigateur', exact: true }).waitFor({ timeout: 15000 });
    assert.equal(await page.locator('input[type="password"]').count(), 0);
    assert.match(await page.title(), /mc2i/i);
    const observation = await mainEvaluate("(()=>{const e=process.mainModule.require('electron');const w=e.BrowserWindow.getAllWindows()[0];const p=w.webContents.getLastWebPreferences();return {version:e.app.getVersion(),userData:e.app.getPath('userData'),title:w.getTitle(),sandbox:p.sandbox,contextIsolation:p.contextIsolation,nodeIntegration:p.nodeIntegration,webviewTag:p.webviewTag};})()");
    assert.equal(observation.version, expectedVersion);
    assert.equal(path.resolve(observation.userData).toLowerCase(), state.toLowerCase());
    assert.match(observation.title, /mc2i/i);
    assert.equal(observation.sandbox, true); assert.equal(observation.contextIsolation, true);
    assert.equal(observation.nodeIntegration, false); assert.equal(observation.webviewTag, false);
    receipt.checks.push('fresh_profile_native_window_and_mc2i_title');
    const logo = page.locator('.brand-logo:visible').first(); await logo.waitFor();
    await logo.evaluate(image => image.decode());
    assert(await logo.evaluate(image => image.complete && image.naturalWidth > 0));
    receipt.checks.push('supplied_logo_decodes');
    const look = await page.evaluate(() => {
      const surface = document.querySelector('.workspace'); const css = getComputedStyle(surface);
      const canvas = document.createElement('canvas'); canvas.width = canvas.height = 1;
      const context = canvas.getContext('2d'); context.fillStyle = css.backgroundColor; context.fillRect(0, 0, 1, 1);
      return { background: [...context.getImageData(0, 0, 1, 1).data], font: css.fontFamily,
        require: typeof globalThis.require, process: typeof globalThis.process,
        bridge: Object.keys(globalThis.harnessDesktop || {}).sort(), pageDarkClass: document.documentElement.classList.contains('dark') };
    });
    assert(look.background.slice(0, 3).every(channel => channel >= 235));
    assert.equal(look.pageDarkClass, false);
    assert.match(look.font, /system-ui|Segoe UI|Arial|BlinkMacSystemFont|-apple-system/i);
    assert.doesNotMatch(look.font, /Inter/i);
    assert.equal(look.require, 'undefined'); assert.equal(look.process, 'undefined');
    assert.deepEqual(look.bridge, ['login', 'openExternal', 'version']);
    receipt.checks.push('light_theme_system_font_and_closed_renderer_bridge');
    assert.deepEqual(unsafeRequests, []); assert.deepEqual(errors, []);
    receipt.visual_observations = { background_rgba: look.background, font_family: look.font };
    receipt.checks.push('login_screen_only_no_mutation'); receipt.status = 'passed';
  } catch (error) { receipt.status = 'failed'; receipt.failure = error.message; }
  finally {
    receipt.graceful_exit = false;
    if (child && child.exitCode === null && nodeURL) {
      try {
        // The endpoint came only from this spawn; also verify its fresh userData before quitting it.
        const owned = await mainEvaluate("process.mainModule.require('electron').app.getPath('userData')");
        assert.equal(path.resolve(owned).toLowerCase(), state.toLowerCase());
        await mainEvaluate("(()=>{setImmediate(()=>process.mainModule.require('electron').app.quit());return true;})()");
        await browser?.close().catch(() => {}); browser = null;
        await wait(() => child.exitCode !== null); assert.equal(child.exitCode, 0);
        receipt.graceful_exit = true;
      } catch (error) { receipt.status = 'failed'; receipt.cleanup_failure = error.message; }
    }
    if (browser) await browser.close().catch(() => {});
    receipt.owned_process_still_running = Boolean(child && child.exitCode === null);
    if (receipt.owned_process_still_running) receipt.status = 'failed';
    try { assert.equal((await fetch(origin + '/api/v1/status')).status, 200); receipt.backend_alive_after_client_close = true; }
    catch { receipt.status = 'failed'; receipt.backend_alive_after_client_close = false; }
    await fs.writeFile(path.join(qa, 'windows-smoke.json'), JSON.stringify(receipt, null, 2) + '\n');
    console.log(JSON.stringify(receipt)); if (receipt.status !== 'passed') process.exitCode = 1;
  }
})().catch(error => { console.error(error.message); process.exitCode = 1; });
