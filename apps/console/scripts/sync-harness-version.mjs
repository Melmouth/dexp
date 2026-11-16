import { readFile, writeFile } from "node:fs/promises";
const manifest = JSON.parse(
  await readFile(
    new URL("../../../src/harness/product_manifest.json", import.meta.url),
    "utf8",
  ),
);
if (
  typeof manifest.version !== "string" ||
  !/^[0-9]+\.[0-9]+\.[0-9]+$/.test(manifest.version)
)
  throw new Error("Invalid product manifest");
for (const name of ["package.json", "package-lock.json"]) {
  const location = new URL(`../${name}`, import.meta.url);
  const value = JSON.parse(await readFile(location, "utf8"));
  value.version = manifest.version;
  if (value.packages?.[""]) value.packages[""].version = manifest.version;
  await writeFile(location, JSON.stringify(value, null, 2) + "\n");
}
console.log(
  `Product version ${manifest.version} synchronized from canonical manifest.`,
);
