// Runner helpers for the e2b-sandbox skill. Import them from a runner script that has the `e2b`
// package installed in its own folder, and pass in its Sandbox class:
//
//   import { Sandbox } from "e2b";
//   import { withSandbox, installNode, uploadGitArchive, sh } from "<skill>/scripts/sandbox.mjs";
//   await withSandbox(Sandbox, { home: "personal", minutes: 30 }, async (sbx) => { ... });
//
// The key is read here, on the machine running the runner, and never written into the sandbox.
import { execFileSync } from "node:child_process";
import { readKey, withPath } from "./e2b.mjs";

/** Creates one sandbox with a hard time limit, runs `work`, and always kills the sandbox. */
export async function withSandbox(Sandbox, { home, minutes = 30, log = console.log }, work) {
  const sbx = await Sandbox.create({ apiKey: readKey(home), timeoutMs: minutes * 60_000 });
  const started = Date.now();
  log(`sandbox ${sbx.sandboxId} created for "${home}", ${minutes} min limit`);
  try {
    return await work(sbx);
  } finally {
    await sbx.kill();
    log(`sandbox ${sbx.sandboxId} killed after ${Math.round((Date.now() - started) / 1000)} s`);
  }
}

/** Runs a shell command with the sandbox's own Node first on PATH. Throws on a non-zero exit. */
export function sh(sbx, command, opts = {}) {
  return sbx.commands.run(withPath(command), { timeoutMs: 10 * 60_000, ...opts });
}

/**
 * Installs Node into /opt/node. Extracting over the image's own Node in /usr/local leaves an npm that
 * exits 1 without a message, so keep the two apart.
 */
export async function installNode(sbx, version) {
  await sbx.commands.run(
    `set -e; mkdir -p /opt/node; curl -fsSL https://nodejs.org/dist/v${version}/node-v${version}-linux-x64.tar.xz | tar -xJ -C /opt/node --strip-components=1`,
    { user: "root", timeoutMs: 5 * 60_000 },
  );
  const { stdout } = await sh(sbx, "node -v");
  if (stdout.trim() !== `v${version}`) throw new Error(`expected Node v${version}, got ${stdout.trim()}`);
}

/**
 * Copies one commit into the sandbox with `git archive`, so a private repository needs no token
 * inside it. The archive holds tracked files only: no .env, no ignored files.
 */
export async function uploadGitArchive(sbx, repoDir, rev, dest = "/home/user/app") {
  const tar = execFileSync("git", ["-C", repoDir, "archive", "--format=tar", rev], { maxBuffer: 512 * 1024 * 1024 });
  await sbx.files.write("/tmp/source.tar", tar);
  await sbx.commands.run(`mkdir -p ${dest} && tar -xf /tmp/source.tar -C ${dest} && rm /tmp/source.tar`);
  return dest;
}
