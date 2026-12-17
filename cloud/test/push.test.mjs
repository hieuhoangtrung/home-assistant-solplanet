// Checks push.js against a separate RFC 8291 decryptor written with node:crypto (HKDF, ECDH, AES-GCM), and
// verifies the VAPID signature with node:crypto. Run: npm test
import assert from "node:assert/strict";
import { createDecipheriv, createECDH, createPublicKey, hkdfSync, verify } from "node:crypto";
import { allowedEndpoint, b64urlEncode, encryptPayload, vapidJwt } from "../src/push.js";

/** What a browser does with an aes128gcm push body (RFC 8188 + RFC 8291), single record. */
function decrypt(body, uaPrivateD, uaPublicRaw, authSecret) {
  const salt = body.subarray(0, 16);
  const rs = body.readUInt32BE(16);
  const idlen = body[20];
  const asPub = body.subarray(21, 21 + idlen);
  const sealed = body.subarray(21 + idlen);
  assert.equal(rs, 4096);
  const ecdh = createECDH("prime256v1");
  ecdh.setPrivateKey(uaPrivateD);
  const shared = ecdh.computeSecret(asPub);
  const info = Buffer.concat([Buffer.from("WebPush: info\0"), uaPublicRaw, asPub]);
  const ikm = Buffer.from(hkdfSync("sha256", shared, authSecret, info, 32));
  const cek = Buffer.from(hkdfSync("sha256", ikm, salt, Buffer.from("Content-Encoding: aes128gcm\0"), 16));
  const nonce = Buffer.from(hkdfSync("sha256", ikm, salt, Buffer.from("Content-Encoding: nonce\0"), 12));
  const d = createDecipheriv("aes-128-gcm", cek, nonce);
  d.setAuthTag(sealed.subarray(sealed.length - 16));
  const padded = Buffer.concat([d.update(sealed.subarray(0, sealed.length - 16)), d.final()]);
  let end = padded.length - 1;
  while (padded[end] === 0) end--;
  assert.equal(padded[end], 2, "last-record delimiter");
  return padded.subarray(0, end).toString();
}

const ua = await crypto.subtle.generateKey({ name: "ECDH", namedCurve: "P-256" }, true, ["deriveBits"]);
const uaRaw = Buffer.from(await crypto.subtle.exportKey("raw", ua.publicKey));
const uaD = Buffer.from((await crypto.subtle.exportKey("jwk", ua.privateKey)).d, "base64url");
const auth = crypto.getRandomValues(new Uint8Array(16));
const message = JSON.stringify({ title: "Solar battery", body: "Export starting: battery 99%, 6.9 kW" });
const body = Buffer.from(await encryptPayload(b64urlEncode(uaRaw), b64urlEncode(auth), new TextEncoder().encode(message)));
assert.equal(decrypt(body, uaD, uaRaw, Buffer.from(auth)), message);
console.log("ok  payload decrypts with a node:crypto RFC 8291 decryptor");

const pair = await crypto.subtle.generateKey({ name: "ECDSA", namedCurve: "P-256" }, true, ["sign", "verify"]);
const jwk = await crypto.subtle.exportKey("jwk", pair.privateKey);
const jwt = await vapidJwt(jwk, "https://fcm.googleapis.com", "https://example.com");
const [h, p, s] = jwt.split(".");
const pub = createPublicKey({ key: { kty: "EC", crv: "P-256", x: jwk.x, y: jwk.y }, format: "jwk" });
assert.ok(verify("sha256", Buffer.from(`${h}.${p}`), { key: pub, dsaEncoding: "ieee-p1363" }, Buffer.from(s, "base64url")));
const claims = JSON.parse(Buffer.from(p, "base64url"));
assert.equal(claims.aud, "https://fcm.googleapis.com");
assert.ok(claims.exp > Date.now() / 1000 && claims.exp <= Date.now() / 1000 + 24 * 3600);
console.log("ok  VAPID JWT verifies");

assert.ok(allowedEndpoint("https://fcm.googleapis.com/fcm/send/abc"));
assert.ok(allowedEndpoint("https://web.push.apple.com/QK123"));
assert.ok(!allowedEndpoint("https://evil.example/push"));
assert.ok(!allowedEndpoint("http://fcm.googleapis.com/x"));
assert.ok(!allowedEndpoint("https://push.apple.com.evil.example/x"));
console.log("ok  endpoint allowlist");
