import { build } from "esbuild";
import { mkdir, copyFile } from "node:fs/promises";

await mkdir("dist/assets", { recursive: true });
await build({
  entryPoints: ["app.js"],
  bundle: true,
  format: "esm",
  target: "es2022",
  outfile: "dist/assets/app.js",
  minify: true,
  legalComments: "eof"
});
await copyFile("index.html", "dist/index.html");
await copyFile("node_modules/@azure/msal-browser/LICENSE", "dist/assets/LICENSE-msal-browser.txt");
await copyFile("node_modules/@azure/msal-common/LICENSE", "dist/assets/LICENSE-msal-common.txt");
