/** Build-time gate over the actual emitted module closure, outside the renderer. */
import { createHash } from "node:crypto";
import { readFileSync, writeFileSync, existsSync } from "node:fs";
import path from "node:path";
import type { Plugin } from "vite";

const forbidden = [
  /(?:^|\/)apps\/web\/src\/(?:state|browser|terminal|terminals|routes|pullRequest)\//,
  /(?:^|\/)apps\/web\/src\/(?:localApi|editorPreferences|rightPanelStore|remoteOpen|browserHistoryStore)\./,
  /(?:^|\/)packages\/(?:client-runtime|server|contracts)\//,
];
export function assertBusinessModules(modules: string[]) {
  const rejected = modules.filter((id) =>
    forbidden.some((pattern) => pattern.test(id.replaceAll("\\", "/"))),
  );
  if (rejected.length)
    throw new Error(
      "Developer service entered the business renderer: " + rejected.join(", "),
    );
}
export function businessModuleInventory(consoleRoot: string): Plugin {
  return {
    name: "harness-business-module-inventory",
    writeBundle(options, bundle) {
      const modules = [
        ...new Set(
          Object.values(bundle).flatMap((item) =>
            item.type === "chunk" ? Object.keys(item.modules) : [],
          ),
        ),
      ];
      assertBusinessModules(modules);
      const files: Record<string, string> = {};
      for (const id of modules) {
        const file = id.split("?")[0]!;
        if (!path.isAbsolute(file) || !existsSync(file)) continue;
        const relative = path.relative(consoleRoot, file).replaceAll("\\", "/");
        if (relative.startsWith("../"))
          throw new Error("Unowned source entered the renderer closure");
        files[relative] = createHash("sha256")
          .update(readFileSync(file))
          .digest("hex");
      }
      const output = {
        schema_version: 1,
        scope: "Actual emitted renderer module closure",
        developer_services_present: false,
        source_sha256: Object.fromEntries(
          Object.entries(files).sort(([a], [b]) => a.localeCompare(b)),
        ),
      };
      if (!options.dir)
        throw new Error(
          "Renderer inventory requires an explicit output directory",
        );
      writeFileSync(
        path.join(options.dir, "..", "web-module-inventory.json"),
        JSON.stringify(output, null, 2) + "\n",
      );
    },
  };
}
