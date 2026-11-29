// Fails if any secret from the repo's .env appears in the built console (dist/).
// The browser must never receive the bank API key or any other secret.
// Run after `npm run build`:  npm run check:bundle   (prints names only, never values)
import { readFileSync, readdirSync, statSync } from "node:fs";
import { join } from "node:path";

const SECRET_KEYS = /KEY|SECRET|PASSWORD|TOKEN|HASH/;
const env = Object.fromEntries(
  readFileSync(new URL("../../.env", import.meta.url), "utf8")
    .split("\n")
    .filter((line) => line.includes("=") && !line.trimStart().startsWith("#"))
    .map((line) => {
      const i = line.indexOf("=");
      return [line.slice(0, i).trim(), line.slice(i + 1).trim().replace(/^['"]|['"]$/g, "")];
    }),
);
const secrets = Object.entries(env).filter(([k, v]) => SECRET_KEYS.test(k) && v.length >= 8);

function files(dir) {
  return readdirSync(dir).flatMap((name) => {
    const path = join(dir, name);
    return statSync(path).isDirectory() ? files(path) : [path];
  });
}

const dist = new URL("../dist/", import.meta.url).pathname;
const built = files(dist);
const leaks = [];
for (const file of built) {
  const content = readFileSync(file, "utf8");
  for (const [name, value] of secrets) if (content.includes(value)) leaks.push(`${name} in ${file}`);
}
if (leaks.length) {
  console.error(`SECRET LEAK: ${leaks.join(", ")}`);
  process.exit(1);
}
console.log(`checked ${built.length} built files against ${secrets.length} secrets from .env: none found`);
