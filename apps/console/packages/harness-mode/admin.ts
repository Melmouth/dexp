export interface AdminAssignment {
  workspace_id: string;
  profile_ids: string[];
  sources: string[];
  connections: string[];
  revision: number;
  active?: boolean;
  status?: string;
}
export interface AdminUser {
  id: string;
  display_name: string;
  status: string;
  assignments: AdminAssignment[];
}
export interface AdminWorkspace {
  permissions?: string[];
  actions?: {
    manage_members: boolean;
    manage_workspace: boolean;
    manage_policy: boolean;
    manage_verification: boolean;
  };
  can_manage_policy?: boolean;
  id: string;
  label: string;
  sources: string[];
  connections: string[];
  managed: boolean;
  status: string;
  revision: number;
}
export interface AdminProfile {
  can_manage?: boolean;
  id: string;
  label: string;
  permissions: string[];
  system: boolean;
  revision: number;
}
export interface VerificationProfile {
  workspace_id: string;
  provider?: string;
  connection_id?: string;
  provider_instance_id?: string;
  model_id?: string;
  model_options?: Record<string, unknown>;
  revision: number;
}
export interface AdminState {
  actions?: { manage_profiles: boolean; create_workspace: boolean };
  revision: number;
  permissions: { id: string; label: string; description?: string }[];
  profiles: AdminProfile[];
  users: AdminUser[];
  workspaces: AdminWorkspace[];
  policies: {
    can_manage_policy?: boolean;
    workspace_id: string;
    consult: string[];
    exploit: string[];
    revision: number;
  }[];
  verification_profiles: VerificationProfile[];
  source_catalog: { id: string; label: string }[];
  connection_catalog: {
    id: string;
    label: string;
    provider: string;
    mode: string;
  }[];
}

export interface ProductIdentity {
  user_id: string;
  username?: string;
  display_name?: string;
  authentication_method: string;
  password_change_required: boolean;
  status: string;
  credential_admin: boolean;
  revision: number;
}
export interface IdentityAdministration {
  mode: string;
  can_manage_credentials: boolean;
  users: ProductIdentity[];
  revision: number;
}

/** No legacy fallback grants an administrative action absent from the server. */
export function adminWorkspaceAction(
  state: AdminState | null,
  workspaceId: string,
  action: keyof NonNullable<AdminWorkspace["actions"]>,
): boolean {
  return (
    state?.workspaces.find((workspace) => workspace.id === workspaceId)
      ?.actions?.[action] === true
  );
}
