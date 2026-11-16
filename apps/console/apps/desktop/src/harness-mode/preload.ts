import { contextBridge, ipcRenderer } from "electron";
// Closed bridge: no generic invoke, filesystem, configuration, shell or runtime API.
contextBridge.exposeInMainWorld(
  "harnessDesktop",
  Object.freeze({
    version: () => ipcRenderer.invoke("harness:version"),
    login: () => ipcRenderer.invoke("harness:login"),
    openExternal: (url: string) =>
      ipcRenderer.invoke("harness:open-external", url),
  }),
);
