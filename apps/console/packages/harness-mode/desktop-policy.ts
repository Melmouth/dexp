/** Pure policy consumed by the Electron main composition and adversarial tests. */
export interface DesktopProfile {
  server_url: string;
  external_link_origins: string[];
}
export function validateProfile(
  raw: unknown,
  allowLoopback = false,
): DesktopProfile {
  if (!raw || typeof raw !== "object" || Array.isArray(raw))
    throw new Error("Profil serveur invalide.");
  const r = raw as Record<string, unknown>;
  if (
    Object.keys(r).some(
      (k) => !["server_url", "external_link_origins"].includes(k),
    ) ||
    typeof r.server_url !== "string"
  )
    throw new Error("Configuration bureau non reconnue.");
  const u = new URL(r.server_url);
  const loopback =
    allowLoopback &&
    u.protocol === "http:" &&
    ["localhost", "127.0.0.1", "[::1]"].includes(u.hostname);
  if (u.protocol !== "https:" && !loopback)
    throw new Error("Le serveur doit utiliser HTTPS.");
  if (
    u.username ||
    u.password ||
    u.search ||
    u.hash ||
    !["", "/"].includes(u.pathname)
  )
    throw new Error(
      "Une origine serveur sans credential ni chemin est requise.",
    );
  const origins = r.external_link_origins ?? [];
  if (
    !Array.isArray(origins) ||
    origins.length > 50 ||
    origins.some((o) => typeof o !== "string")
  )
    throw new Error("Origines externes invalides.");
  const allowed = origins.map((o) => {
    const v = new URL(o);
    if (
      v.protocol !== "https:" ||
      v.username ||
      v.password ||
      v.search ||
      v.hash ||
      !["", "/"].includes(v.pathname)
    )
      throw new Error("Origine externe invalide.");
    return v.origin;
  });
  return { server_url: u.origin, external_link_origins: [...new Set(allowed)] };
}
export function allowedNavigation(
  value: string,
  profile: DesktopProfile,
): boolean {
  try {
    const u = new URL(value);
    return (
      u.origin === profile.server_url &&
      !u.username &&
      !u.password &&
      (u.pathname === "/console" || u.pathname.startsWith("/console/"))
    );
  } catch {
    return false;
  }
}
export function allowedExternal(
  value: string,
  profile: DesktopProfile,
): boolean {
  try {
    const u = new URL(value);
    return (
      !u.username &&
      !u.password &&
      !u.hash &&
      (u.protocol === "https:" || u.origin === profile.server_url) &&
      [profile.server_url, ...profile.external_link_origins].includes(u.origin)
    );
  } catch {
    return false;
  }
}
export function validateSender(
  senderId: number,
  frameURL: string,
  isMainFrame: boolean,
  windowId: number,
  profile: DesktopProfile,
): void {
  if (
    senderId !== windowId ||
    !isMainFrame ||
    !allowedNavigation(frameURL, profile)
  )
    throw new Error("Émetteur IPC non autorisé.");
}
