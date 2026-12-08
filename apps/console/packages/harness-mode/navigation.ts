export type ProductRoute = {
  page: "home" | "chat" | "knowledge" | "proposals" | "admin" | "account";
  sessionId?: string;
  workspaceId?: string;
};
export function readProductRoute(hash: string): ProductRoute {
  const [path, query = ""] = hash.replace(/^#\/?/, "").split("?");
  const [page, encoded] = path.split("/");
  const workspaceId = new URLSearchParams(query).get("workspace") ?? undefined;
  if (page === "chat" && encoded) {
    try {
      return { page, sessionId: decodeURIComponent(encoded), workspaceId };
    } catch {
      return { page: "home" };
    }
  }
  if (
    page === "knowledge" ||
    page === "proposals" ||
    page === "admin" ||
    page === "account"
  )
    return { page, workspaceId };
  return { page: "home", workspaceId };
}
export function productRouteHash(route: ProductRoute): string {
  const path =
    route.page === "chat" && route.sessionId
      ? `chat/${encodeURIComponent(route.sessionId)}`
      : route.page;
  return `#/${path}${route.workspaceId ? `?workspace=${encodeURIComponent(route.workspaceId)}` : ""}`;
}
