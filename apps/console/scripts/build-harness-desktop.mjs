import { build } from "esbuild";
import { mkdir, copyFile, readFile, writeFile } from "node:fs/promises";
await mkdir("dist/desktop", { recursive: true });
await build({
  entryPoints: ["apps/desktop/src/harness-mode/main.ts"],
  outfile: "dist/desktop/main.cjs",
  bundle: true,
  platform: "node",
  target: "node24",
  format: "cjs",
  external: ["electron"],
  sourcemap: false,
});
await build({
  entryPoints: ["apps/desktop/src/harness-mode/preload.ts"],
  outfile: "dist/desktop/preload.cjs",
  bundle: true,
  platform: "node",
  target: "node24",
  format: "cjs",
  external: ["electron"],
  sourcemap: false,
});
await copyFile("LICENSE", "dist/desktop/LICENSE-T3");
await copyFile("UPSTREAM.md", "dist/desktop/UPSTREAM.md");
console.log(
  "Closed Harnais composition built; upstream developer handlers are excluded.",
);

await copyFile(
  "apps/desktop/resources/product/icon.png",
  "dist/desktop/icon.png",
);
// Desktop code is bundled above. The remote renderer owns its own dependency
// closure; none of its packages is required in the native main/preload archive.
const packageInfo = JSON.parse(await readFile("package.json", "utf8"));
await writeFile(
  "dist/desktop/package.json",
  JSON.stringify(
    {
      name: packageInfo.name,
      productName: "Data Explorer",
      version: packageInfo.version,
      main: "main.cjs",
      description: packageInfo.description,
      author: packageInfo.author,
      license: packageInfo.license,
      private: true,
    },
    null,
    2,
  ) + "\n",
);
