import type { Account, ProviderStatus } from "./contracts";
export const accountKey = (account: Account) =>
  JSON.stringify([account.provider, account.account_id]);
export function selectableAccounts(
  accounts: Account[],
  workspace: string,
  providers: ProviderStatus[],
  deploymentMode?: string,
): Account[] {
  return accounts.filter((account) => {
    const scope = (account as Account & { workspace_id?: string }).workspace_id;
    if (scope && scope !== workspace) return false;
    const provider = providers.find((p) => p.id === account.provider);
    const admitted =
      [
        "ready",
        "available",
        "pilot_authorized",
        "production_authorized",
      ].includes(provider?.status ?? "") ||
      (deploymentMode === "private_local_demo" &&
        provider?.status === "private_local_demo");
    return (
      admitted &&
      (provider?.status !== "private_local_demo" ||
        account.status === "connected") &&
      [
        "ready",
        "available",
        "connected",
        "configured_requires_native_verification",
      ].includes(account.status ?? "")
    );
  });
}
