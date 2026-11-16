/** Engineering Linux cross-build: extract the generated NSIS uninstaller with
 * electron-builder's own PE reader instead of executing its stub through Wine.
 * No installed application or user's Windows profile is opened by this hook.
 */
const path = require("node:path");
const { version } = require("app-builder-lib/package.json");
if (process.platform !== "linux" || version !== "26.18.0")
  throw new Error(
    "The NSIS reader hook requires the reviewed Linux builder version.",
  );
const { WineVmManager } = require("app-builder-lib/out/vm/WineVm");
const {
  UninstallerReader,
} = require("app-builder-lib/out/targets/nsis/nsisUtil");
const original = WineVmManager.prototype.exec;
WineVmManager.prototype.exec = function (file, args = [], options, log) {
  const candidate = path.resolve(file);
  const relative = path.relative(path.resolve("dist/installers"), candidate);
  if (
    args.length === 0 &&
    relative &&
    !relative.startsWith("..") &&
    !path.isAbsolute(relative) &&
    /^data-harness-\d+\.\d+\.\d+-win-x64\.exe$/.test(path.basename(candidate))
  )
    return UninstallerReader.exec(
      candidate,
      path.join(
        path.dirname(candidate),
        `${path.basename(candidate, "exe")}__uninstaller.exe`,
      ),
    );
  return original.call(this, file, args, options, log);
};
