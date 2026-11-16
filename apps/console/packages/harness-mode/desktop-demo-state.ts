/** Explicitly isolated, persistent desktop state for the private local demo. */
import { lstatSync, readFileSync, realpathSync } from "node:fs";
import path from "node:path";

export function privateDemoState(
  directory: string | undefined,
  mode: string | undefined,
  allowLocal: string | undefined,
): string | null {
  if (!directory && mode !== "private_local_demo") return null;
  if (
    !directory ||
    mode !== "private_local_demo" ||
    allowLocal !== "1" ||
    !path.isAbsolute(directory) ||
    realpathSync(directory) !== path.resolve(directory)
  )
    throw new Error("Le profil de démonstration locale n’est pas admis.");
  const marker = path.join(directory, ".harness-private-local-demo");
  if (
    !lstatSync(marker).isFile() ||
    lstatSync(marker).isSymbolicLink() ||
    readFileSync(marker, "utf8") !== "data-harness-private-local-demo-v1\n"
  )
    throw new Error(
      "Le profil local doit être explicitement marqué pour la démonstration.",
    );
  return directory;
}
