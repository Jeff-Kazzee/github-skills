const assert = require("node:assert/strict");
const { execFile } = require("node:child_process");
const { promisify } = require("node:util");
const execute = promisify(execFile);
const { mkdtempSync, readFileSync, rmSync, writeFileSync } = require("node:fs");
const { tmpdir } = require("node:os");
const path = require("node:path");

const kit = path.resolve(__dirname, "..");
const plugin = process.env.PASEO_PLAYBOOKS_SOURCE;
const modules = process.env.PASEO_NODE_MODULES;
if (!plugin || !modules) throw new Error("Supply the installed Playbooks source and Paseo CLI node_modules.");
const esbuild = require(path.join(modules, "esbuild"));

async function json(command, args, options = {}) {
  const { input, ...opts } = options;
  const result = execute(command, args, { encoding: "utf8", ...opts });
  result.child.stdin.end(input);
  return JSON.parse((await result).stdout);
}

async function until(check) {
  const end = Date.now() + 6000;
  while (!check()) {
    if (Date.now() > end) throw new Error("Timed out waiting for Playbooks state");
    await new Promise((resolve) => setTimeout(resolve, 25));
  }
}

async function main() {
  const fixture = mkdtempSync(path.join(tmpdir(), "paseo-factory-engine-"));
  let runtime;
  try {
    const data = await json("python3", ["-B", "-c", [
      "import json, sys", "from test_factory import Fixture, item",
      "f = Fixture(sys.argv[1])", "f.data['items'] = [item(5)]", "f.save()",
      "print(json.dumps({ 'checkout': str(f.checkout), 'remote': str(f.remote), 'base': f.base,",
      "'env': {k: v for k, v in f.env.items() if k.startswith(('FACTORY_', 'GIT_', 'PASEO_FACTORY_')) or k == 'PATH'} }))",
    ].join("\n"), fixture], { cwd: __dirname });
    Object.assign(process.env, data.env);
    const moduleFile = path.join(fixture, "installed-playbooks.cjs");
    await esbuild.build({
      stdin: {
        resolveDir: plugin,
        contents: ["runtime", "store", "loader"].map(
          (file) => `export * from "./server/${file}.ts";`).join("\n"),
      },
      bundle: true, platform: "node", format: "cjs", outfile: moduleFile,
      nodePaths: [modules], logLevel: "silent",
    });
    const { Runtime, RunStore, loadPlaybooks } = require(moduleFile);
    const loaded = (await loadPlaybooks(kit)).entries;
    assert.deepEqual(loaded.flatMap((entry) => entry.errors), []);
    const playbook = (id) => loaded.find((entry) => entry.id === id).playbook;
    const store = new RunStore(path.join(fixture, "runs"));
    await store.init();
    const sent = new Map(), agents = new Map();
    let failCreate = true;
    const workspaceFor = (id) => ({
      id, projectId: "fixture", workspaceDirectory: kit, projectRootPath: kit,
      agents: {
        create: async (input) => {
          if (failCreate) {
            failCreate = false;
            throw new Error("fixture dispatch failed before session creation");
          }
          const id = "fixture-agent-" + (agents.size + 1);
          const chosen = input.config.provider;
          const provider = chosen.includes("/") ? chosen : `${chosen}/${input.config.model}`;
          const record = { id, provider, status: "idle", labels: input.labels };
          agents.set(id, record);
          const file = process.env.FACTORY_FIXTURE;
          const data = JSON.parse(readFileSync(file));
          data.sessions = [...agents.values()];
          writeFileSync(file, JSON.stringify(data));
          return { id, send: async (text) => sent.set(id, text) };
        },
      },
    });
    const stub = {
      workspaces: {
        ref: (id) => ({ ...workspaceFor(id), refresh: async () => workspaceFor(id) }),
        list: async () => ({ entries: ["main", "review"].map(workspaceFor), pageInfo: { nextCursor: null } }),
      },
      providers: { listModels: async (id) => ({ models: [{ id: id === "codex" ? "sol" : "sonnet" }] }) },
      agents: {
        list: async () => ({ entries: [] }),
        ref: (id) => ({
          refresh: async () => ({ agent: {
            id, status: "idle", provider: "codex", model: "sol", pendingPermissions: [], archivedAt: null,
          }}),
          send: async (text) => sent.set(id, text),
          archive: async () => undefined,
        }),
      },
    };
    runtime = new Runtime(store);
    await runtime.attach(stub);
    const ledger = (args, input) => json("python3", [path.join(kit, ".paseo/plugins/playbooks/scripts/factory.py"),
      ...args], input ? { input: JSON.stringify(input) } : {});
    const git = async (cwd, ...args) => (await execute("git", args, { cwd, encoding: "utf8" })).stdout.trim();
    const parent = await runtime.startPlaybook({ id: "manager", workspaceId: "main", cwd: kit },
      "factory", { repo: "acme/widgets" }, { playbook: playbook("factory") });
    await until(() => store.get(parent.id)?.steps.builder.status === "ready");
    assert.equal(agents.size, 0);
    const task = await ledger(["prepare", parent.id]);
    let dispatch = await ledger(["dispatch", parent.id, "builder"]);
    await assert.rejects(runtime.startStep("manager", parent.id, "builder", "", { target: dispatch.model }),
      /failed before session creation/);
    assert.equal(store.get(parent.id).steps.builder.attempts.length, 0);
    assert.equal(agents.size, 0);
    dispatch = await ledger(["dispatch", parent.id, "builder", "--retry-after-ready-readback"]);
    const builder = await runtime.startStep("manager", parent.id, "builder", "", { target: dispatch.model });
    await ledger(["bind", parent.id, "builder", builder.agentId]);
    assert.match(sent.get(builder.agentId), /issue:5/);
    writeFileSync(path.join(task.path, "widget.txt"), "verified in fixture\n");
    await git(task.path, "add", "widget.txt");
    await git(task.path, "commit", "-qm", "Fix widget");
    const head = await git(task.path, "rev-parse", "HEAD");
    await runtime.report(builder.agentId, { outcome: "success", summary: "Fixture build done", outputs: { head } });
    await runtime.onStepTurnEnded(parent.id, builder.agentId, "completed");
    await ledger(["pin", parent.id, head]);

    const child = await runtime.startPlaybook({ id: "review-manager", workspaceId: "review", cwd: kit },
      "factory-review", { claim_run: parent.id, head }, { playbook: playbook("factory-review") });
    await until(() => store.get(child.id)?.steps.verifier.status === "ready");
    const review = await ledger(["dispatch", parent.id, "verifier"]);
    assert.equal(review.run, child.id);
    const verifier = await runtime.startStep("review-manager", child.id, "verifier", "", { target: review.model });
    assert.notEqual(verifier.agentId, builder.agentId);
    assert.match(sent.get(verifier.agentId), new RegExp(head));
    await ledger(["bind", parent.id, "verifier", verifier.agentId]);
    assert.equal(await git(task.path, "show", `${head}:widget.txt`), "verified in fixture");
    const receipt = { head, base: data.base, checks: [{ command: `git show ${head}:widget.txt`, exit: 0 }] };
    await runtime.report(verifier.agentId, { outcome: "pass", summary: "Exact commit checked",
      outputs: { receipt: JSON.stringify(receipt) } });
    await runtime.onStepTurnEnded(child.id, verifier.agentId, "completed");
    await ledger(["receipt", parent.id, verifier.agentId, head, "pass"], receipt);
    await runtime.completeStep("review-manager", child.id, "verifier", { outcome: "pass" });
    await runtime.completeStep("manager", parent.id, "builder", { outcome: "success" });
    assert.equal((await ledger(["inspect", parent.id])).state, "verified");
    assert.equal(store.get(child.id).status, "completed");
    assert.equal(store.get(parent.id).status, "completed");
    assert.equal(agents.size, 2);
    assert.equal(await git(data.checkout, "--git-dir", data.remote, "show-ref"), `${data.base} refs/heads/dev`);
    console.log("Installed Playbooks runtime passed: repo-only discovery, failed dispatch and reconciled retry, distinct exact-head Verifier, unchanged remote refs.");
  } finally {
    if (runtime) await runtime.dispose();
    rmSync(fixture, { recursive: true, force: true });
  }
}

main().catch((error) => { console.error(error); process.exitCode = 1; });
