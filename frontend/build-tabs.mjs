import {readFile, readdir, writeFile} from "node:fs/promises";
import {join} from "node:path";
import {build} from "esbuild";

const web = "src/yoinkfont/web";
const result = await build({
  entryPoints: ["frontend/workspace-tabs.jsx"],
  outfile: join(web, "workspace-tabs.bundle.js"),
  bundle: true,
  minify: true,
  format: "esm",
  legalComments: "eof",
  metafile: true,
});

const packages = new Set();
for (const path of Object.keys(result.metafile.inputs)) {
  const match = path.match(/^(.*node_modules\/(?:@[^/]+\/)?[^/]+)\//);
  if (match) packages.add(match[1]);
}
const notices = await Promise.all([...packages].sort().map(async (path) => {
  const files = await readdir(path);
  const license = files.find((file) => /^(license|licence)(\.[a-z]+)?$/i.test(file))
    // The icon definitions ship from the same repository as the icon components.
    ?? (path.endsWith("/@ant-design/icons-svg") ? "../icons/LICENSE" : null);
  if (!license) throw new Error("License file missing for " + path);
  return path.split("node_modules/").at(-1) + "\n\n" + (await readFile(join(path, license), "utf8")).trim();
}));
await writeFile(join(web, "workspace-tabs-licenses.txt"), notices.join("\n\n--------\n\n") + "\n");
