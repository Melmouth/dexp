import type { Session, Workspace } from "./contracts";
export function workspaceCanCreate(workspace: Workspace | string): boolean {
  if (typeof workspace === "string") return true;
  if (workspace.permissions === undefined) return workspace.role !== "viewer";
  return (
    workspace.permissions.includes("conversation.execute") &&
    workspace.permissions.includes("connection.use")
  );
}
export function workspaceAllows(
  workspaces: readonly (Workspace | string)[],
  workspaceId: string,
  permission: string,
): boolean {
  const workspace = workspaces.find((item) =>
    typeof item === "string" ? item === workspaceId : item.id === workspaceId,
  );
  if (!workspace) return false;
  return (
    typeof workspace === "string" ||
    workspace.permissions === undefined ||
    workspace.permissions.includes(permission)
  );
}
export function conversationAllows(
  session: Session,
  workspaces: readonly (Workspace | string)[],
  permission: "conversation.rename" | "conversation.delete",
): boolean {
  if (session.access && session.access.access !== "owner")
    return permission === "conversation.delete";
  return workspaceAllows(workspaces, session.workspace_id, permission);
}
