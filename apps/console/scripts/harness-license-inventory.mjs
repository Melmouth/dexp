import { readFile, writeFile, mkdir, readdir } from "node:fs/promises";
import { execFileSync } from "node:child_process";
import path from "node:path";
await mkdir("dist/notices", { recursive: true });
const lock = JSON.parse(await readFile("package-lock.json", "utf8"));
const inventory = [],
  notices = [];
for (const [directory, entry] of Object.entries(lock.packages ?? {})) {
  if (!directory) continue;
  let pkg;
  try {
    pkg = JSON.parse(
      await readFile(path.join(directory, "package.json"), "utf8"),
    );
  } catch {
    if (entry.optional) {
      inventory.push({
        name: directory.split("node_modules/").at(-1),
        version: entry.version,
        license: entry.license ?? "UNDECLARED",
        integrity: entry.integrity ?? null,
        development: Boolean(entry.dev),
        installed: false,
        reason: "optional_platform_dependency",
      });
      continue;
    }
    throw new Error(`Missing installed dependency: ${directory}`);
  }
  const record = {
    name: pkg.name,
    version: pkg.version,
    license: pkg.license ?? "UNDECLARED",
    integrity: entry.integrity ?? null,
    development: Boolean(entry.dev),
  };
  inventory.push(record);
  for (const name of await readdir(directory)) {
    if (/^(licen[sc]e|copying|notice)(\.|$)/i.test(name)) {
      try {
        notices.push(
          `\n===== ${pkg.name}@${pkg.version} / ${name} =====\n${await readFile(path.join(directory, name), "utf8")}\n`,
        );
      } catch {}
    }
  }
}
await writeFile(
  "dist/notices/dependencies.json",
  JSON.stringify(
    { schema_version: 1, source: "package-lock.json", dependencies: inventory },
    null,
    2,
  ) + "\n",
);
await writeFile(
  "dist/notices/THIRD-PARTY-NOTICES.txt",
  (await readFile("LICENSE", "utf8")) + notices.join(""),
);
const sbom = execFileSync(
  process.platform === "win32" ? "npm.cmd" : "npm",
  ["sbom", "--sbom-format", "cyclonedx"],
  { encoding: "utf8", maxBuffer: 20_000_000 },
);
await writeFile("dist/notices/sbom.cdx.json", sbom);
console.log(
  `License inventory: ${inventory.length} dependency records; installed/optional and production/tooling scopes preserved.`,
);
