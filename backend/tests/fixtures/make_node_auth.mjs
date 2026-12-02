// Writes node_auth.json: a session token and password hash made by the Next.js
// app's own libraries (jose, bcryptjs), with a fixed test secret. The Python tests
// check that the backend reads both. Re-run from the repository root:
//   node backend/tests/fixtures/make_node_auth.mjs
import { createRequire } from "node:module";
import { writeFileSync } from "node:fs";

const require = createRequire(new URL("../../../package.json", import.meta.url));
const { SignJWT } = require("jose");
const bcrypt = require("bcryptjs");

const secret = "fixture-auth-secret-not-real-0123456789-abcdefghij";
const userId = "11111111-2222-4333-8444-555555555555";
const password = "Correct horse battery staple";
const longPassword = "x".repeat(72) + "-ignored-by-bcryptjs";

const token = await new SignJWT({ sub: userId }).setProtectedHeader({ alg: "HS256" }).setIssuedAt().setExpirationTime("100y").sign(new TextEncoder().encode(secret));
const expired = await new SignJWT({ sub: userId }).setProtectedHeader({ alg: "HS256" }).setIssuedAt(1000).setExpirationTime(2000).sign(new TextEncoder().encode(secret));

writeFileSync(
  new URL("./node_auth.json", import.meta.url),
  JSON.stringify({
    secret, userId, password, longPassword,
    token, expiredToken: expired,
    passwordHash: bcrypt.hashSync(password, 10),
    longPasswordHash: bcrypt.hashSync(longPassword, 10),
  }, null, 2) + "\n",
);
console.log("wrote node_auth.json");
