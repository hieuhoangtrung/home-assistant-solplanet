// Creates the tokens and keys the Worker and the Mac controller share, without printing them.
//
//   node scripts/setup.mjs --local    .dev.vars for `npm run dev`; points the controller at http://127.0.0.1:8787
//   node scripts/setup.mjs --deploy   creates the D1 database if needed, deploys, stores fresh secrets in the
//                                     Worker, and points the controller at the deployed URL
//
// Secrets go only to cloud/.dev.vars, the Worker's secret store, and mac_controller/config.json (all git-ignored).

import { spawnSync } from "node:child_process";
import { existsSync, readFileSync, writeFileSync, chmodSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const here = dirname(dirname(fileURLToPath(import.meta.url)));
const controllerConfig = join(here, "..", "mac_controller", "config.json");
const wranglerConfig = join(here, "wrangler.jsonc");

const b64url = (bytes) => Buffer.from(bytes).toString("base64url");
const token = () => b64url(crypto.getRandomValues(new Uint8Array(32)));

async function vapidKeys() {
  const pair = await crypto.subtle.generateKey({ name: "ECDSA", namedCurve: "P-256" }, true, ["sign", "verify"]);
  const jwk = await crypto.subtle.exportKey("jwk", pair.privateKey);
  const pub = new Uint8Array(await crypto.subtle.exportKey("raw", pair.publicKey));
  return { VAPID_PUBLIC_KEY: b64url(pub), VAPID_PRIVATE_JWK: JSON.stringify({ kty: "EC", crv: "P-256", d: jwk.d, x: jwk.x, y: jwk.y }) };
}

async function newSecrets(subject) {
  return { DEVICE_TOKEN: token(), APP_TOKEN: token(), ...(await vapidKeys()), VAPID_SUBJECT: subject };
}

function updateController(url, s) {
  const cfg = JSON.parse(readFileSync(controllerConfig, "utf8"));
  Object.assign(cfg, { cloud_url: url, cloud_token: s.DEVICE_TOKEN, cloud_app_token: s.APP_TOKEN });
  writeFileSync(controllerConfig, JSON.stringify(cfg, null, 2) + "\n");
  chmodSync(controllerConfig, 0o600);
}

function wrangler(args, input) {
  const r = spawnSync("npx", ["--no-install", "wrangler", ...args], { cwd: here, input, encoding: "utf8" });
  if (r.status !== 0) {
    process.stderr.write(r.stdout + r.stderr);
    throw new Error(`wrangler ${args[0]} failed`);
  }
  return r.stdout;
}

async function local() {
  const vars = join(here, ".dev.vars");
  if (existsSync(vars) && !process.argv.includes("--force")) {
    console.log(".dev.vars already exists; pass --force to replace it.");
    return;
  }
  const s = await newSecrets("https://localhost");
  writeFileSync(vars, Object.entries(s).map(([k, v]) => `${k}=${JSON.stringify(v)}`).join("\n") + "\n", { mode: 0o600 });
  updateController("http://127.0.0.1:8787", s);
  console.log("Wrote cloud/.dev.vars and pointed the controller at http://127.0.0.1:8787 (restart it to apply).");
}

async function deploy() {
  let conf = readFileSync(wranglerConfig, "utf8");
  if (conf.includes("00000000-0000-0000-0000-000000000000")) {
    const out = wrangler(["d1", "create", "solar-battery"]);
    const id = (out.match(/"database_id":\s*"([0-9a-f-]{36})"/) || out.match(/database_id\s*=\s*"([0-9a-f-]{36})"/) || [])[1];
    if (!id) throw new Error("could not read the new database id from wrangler output");
    conf = conf.replace("00000000-0000-0000-0000-000000000000", id);
    writeFileSync(wranglerConfig, conf);
    console.log("Created D1 database solar-battery.");
  }
  wrangler(["d1", "migrations", "apply", "solar-battery", "--remote"]);
  const out = wrangler(["deploy"]);
  const url = (out.match(/https:\/\/[a-z0-9.-]+\.workers\.dev/) || [])[0];
  if (!url) throw new Error("could not read the deployed URL from wrangler output");
  const s = await newSecrets(url);
  for (const [k, v] of Object.entries(s)) wrangler(["secret", "put", k], v);
  updateController(url, s);
  console.log(`Deployed to ${url}, stored the secrets, and pointed the controller at it (restart it to apply).`);
}

if (process.argv.includes("--local")) await local();
else if (process.argv.includes("--deploy")) await deploy();
else console.log("Usage: node scripts/setup.mjs --local | --deploy");
