/** Closed product composition of the upstream Electron desktop entry.
 * No upstream developer service, IPC, local engine, Clerk, relay or updater loads.
 */
import { app, BrowserWindow, dialog, ipcMain, shell, session } from "electron";
import { readFile } from "node:fs/promises";
import { lstatSync, realpathSync, readdirSync, readFileSync } from "node:fs";
import path from "node:path";
import { randomBytes, createHash } from "node:crypto";
import {
  validateProfile,
  allowedNavigation,
  allowedExternal,
  validateSender,
  type DesktopProfile,
} from "../../../../packages/harness-mode/desktop-policy";
import { privateDemoState } from "../../../../packages/harness-mode/desktop-demo-state";

app.setName("Data Explorer");
app.setAppUserModelId("com.dataharness.console");
const qualificationState = process.env.HARNESS_DESKTOP_QUALIFICATION_STATE;
const demoState = privateDemoState(
  process.env.HARNESS_DESKTOP_DEMO_STATE,
  process.env.HARNESS_DESKTOP_MODE,
  process.env.HARNESS_ALLOW_LOCAL_BACKEND,
);
if (demoState && qualificationState)
  throw new Error(
    "Les profils de démonstration et de qualification sont distincts.",
  );
if (qualificationState) {
  if (
    process.env.HARNESS_DESKTOP_QUALIFICATION !== "1" ||
    !path.isAbsolute(qualificationState) ||
    realpathSync(qualificationState) !== path.resolve(qualificationState)
  )
    throw new Error("Le répertoire de qualification n’est pas admis.");
  const marker = path.join(qualificationState, ".harness-qualification-state");
  if (
    !lstatSync(marker).isFile() ||
    lstatSync(marker).isSymbolicLink() ||
    readFileSync(marker, "utf8") !== "data-harness-qualification-state-v1\n" ||
    readdirSync(qualificationState).some(
      (name) => name !== ".harness-qualification-state",
    )
  )
    throw new Error(
      "La qualification nécessite un répertoire neuf explicitement marqué.",
    );
  app.setPath("userData", qualificationState);
} else if (demoState) {
  app.setName("Data Explorer — Démo privée locale");
  app.setAppUserModelId("com.dataharness.console.private-local-demo");
  app.setPath("userData", demoState);
} else {
  app.setPath(
    "userData",
    path.join(app.getPath("appData"), "data-harness-desktop"),
  );
}
if (
  process.argv.includes("--no-sandbox") ||
  process.argv.includes("--disable-web-security")
)
  throw new Error("La désactivation du confinement Chromium est interdite.");
if (!app.requestSingleInstanceLock()) {
  app.quit();
} else {
  let window: BrowserWindow | null = null,
    profile: DesktopProfile | null = null,
    authFlight: Promise<void> | null = null;
  const abort = new AbortController();
  const profilePath =
    process.env.HARNESS_DESKTOP_PROFILE ??
    path.join(process.resourcesPath, "harness-backend.json");
  async function start() {
    profile = validateProfile(
      JSON.parse(await readFile(profilePath, "utf8")),
      process.env.HARNESS_ALLOW_LOCAL_BACKEND === "1",
    );
    if (demoState) {
      const url = new URL(profile.server_url);
      if (
        url.protocol !== "http:" ||
        !["localhost", "127.0.0.1", "[::1]"].includes(url.hostname)
      )
        throw new Error(
          "La démonstration privée nécessite un serveur sur ce poste.",
        );
    }
    const desktopSession = session.fromPartition(
      "persist:data-harness-product",
    );
    desktopSession.setPermissionRequestHandler((_wc, _permission, callback) =>
      callback(false),
    );
    desktopSession.setPermissionCheckHandler(() => false);
    window = new BrowserWindow({
      width: 1280,
      height: 860,
      minWidth: 650,
      minHeight: 450,
      title: demoState
        ? "Data Explorer · mc2i — Démo privée locale"
        : "Data Explorer · mc2i",
      icon: path.join(__dirname, "icon.png"),
      backgroundColor: "#ffffff",
      show: false,
      autoHideMenuBar: true,
      webPreferences: {
        preload: path.join(__dirname, "preload.cjs"),
        partition: "persist:data-harness-product",
        sandbox: true,
        contextIsolation: true,
        nodeIntegration: false,
        nodeIntegrationInWorker: false,
        webviewTag: false,
        webSecurity: true,
        allowRunningInsecureContent: false,
        devTools: process.env.HARNESS_DESKTOP_QUALIFICATION === "1",
      },
    });
    window.removeMenu();
    window.once("ready-to-show", () => window?.show());
    window.webContents.on("will-attach-webview", (e) => e.preventDefault());
    window.webContents.on("will-navigate", (event, url) => {
      if (!profile || !allowedNavigation(url, profile)) event.preventDefault();
    });
    window.webContents.on("will-redirect", (event, url) => {
      if (!profile || !allowedNavigation(url, profile)) event.preventDefault();
    });
    window.webContents.setWindowOpenHandler(() => ({ action: "deny" }));
    window.on("closed", () => {
      window = null;
    });
    await window.loadURL(`${profile.server_url}/console/`);
  }
  function check(event: Electron.IpcMainInvokeEvent) {
    if (!window || !profile) throw new Error("Fenêtre indisponible.");
    validateSender(
      event.sender.id,
      event.senderFrame?.url ?? "",
      event.senderFrame === event.sender.mainFrame,
      window.webContents.id,
      profile,
    );
  }
  async function request(route: string, body: unknown) {
    if (!profile) throw new Error("Serveur non configuré.");
    const result = await session
      .fromPartition("persist:data-harness-product")
      .fetch(`${profile.server_url}${route}`, {
        method: "POST",
        credentials: "include",
        headers: {
          "Content-Type": "application/json",
          Origin: profile.server_url,
        },
        body: JSON.stringify(body),
        signal: abort.signal,
      });
    const data = (await result.json()) as Record<string, unknown>;
    if (!result.ok && result.status !== 202)
      throw new Error("La connexion n’a pas pu être terminée.");
    return { status: result.status, data };
  }
  async function login() {
    const verifier = randomBytes(48).toString("base64url"),
      challenge = createHash("sha256").update(verifier).digest("base64url");
    const { data } = await request("/auth/desktop/start", { challenge });
    if (
      !profile ||
      typeof data.flow_id !== "string" ||
      typeof data.login_url !== "string"
    )
      throw new Error("Réponse de connexion invalide.");
    const loginURL = new URL(data.login_url, profile.server_url);
    if (
      loginURL.origin !== profile.server_url ||
      !loginURL.pathname.startsWith("/auth/")
    )
      throw new Error("Origine de connexion non autorisée.");
    const code = String(data.comparison_code ?? "");
    if (!/^[A-Z0-9 -]{4,40}$/i.test(code))
      throw new Error("Code de comparaison de connexion invalide.");
    const confirmation = await dialog.showMessageBox(window!, {
      type: "info",
      title: "Connexion à votre espace",
      message: `Code de connexion : ${code}`,
      detail:
        "Votre navigateur va s’ouvrir. Vérifiez que ce même code apparaît avant de connecter cette application bureau.",
      buttons: ["Continuer", "Annuler"],
      defaultId: 0,
      cancelId: 1,
    });
    if (confirmation.response !== 0) throw new Error("Connexion annulée.");
    await shell.openExternal(loginURL.href);
    const end = Date.now() + 300_000;
    while (Date.now() < end && !abort.signal.aborted) {
      const result = await request("/auth/desktop/exchange", {
        flow_id: data.flow_id,
        verifier,
      });
      if (result.status === 200) return;
      await new Promise((resolve) => setTimeout(resolve, 1000));
    }
    throw new Error("La demande de connexion a expiré.");
  }
  ipcMain.handle("harness:version", (event, ...args) => {
    check(event);
    if (args.length) throw new Error("Arguments invalides.");
    return app.getVersion();
  });
  ipcMain.handle("harness:login", (event, ...args) => {
    check(event);
    if (args.length) throw new Error("Arguments invalides.");
    if (authFlight) throw new Error("Une connexion est déjà en cours.");
    authFlight = login().finally(() => {
      authFlight = null;
    });
    return authFlight;
  });
  ipcMain.handle("harness:open-external", async (event, value, ...extra) => {
    check(event);
    if (
      extra.length ||
      typeof value !== "string" ||
      value.length > 4096 ||
      !allowedExternal(value, profile!)
    )
      throw new Error("Lien externe non autorisé.");
    await shell.openExternal(value);
  });
  app.on("second-instance", () => {
    window?.show();
    window?.focus();
  });
  app.on("window-all-closed", () => app.quit()); // Server and remote tasks are never owned by this process.
  app.on("before-quit", () => abort.abort());
  app
    .whenReady()
    .then(start)
    .catch((error) => {
      if (process.env.HARNESS_DESKTOP_QUALIFICATION === "1")
        console.error(
          "Desktop startup failed:",
          error instanceof Error ? error.message : "unknown",
        );
      dialog.showErrorBox(
        "Connexion à Data Explorer impossible",
        error instanceof Error ? error.message : "Configuration indisponible.",
      );
      app.quit();
    });
}
