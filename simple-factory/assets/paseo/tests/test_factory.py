import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

KIT = Path(__file__).resolve().parents[1]
CLI = KIT / ".paseo/plugins/playbooks/scripts/factory.py"
REPO = "acme/widgets"


def item(number, *, status="Todo", priority=None, kind="Issue", assignees=()):
    return {
        "content": {"repository": REPO, "type": kind, "number": number, "title": f"Fix widget {number}"},
        "status": status, "priority": priority, "assignees": assignees,
    }


class Fixture:
    def __init__(self, root):
        self.root = Path(root)
        self.home = self.root / "state"
        self.home.mkdir(mode=0o700)
        self.config_path = self.home / "config.json"
        self.data_path = self.root / "fake.json"
        self.checkout = self.root / "checkout"
        self.remote = self.root / "remote.git"
        self.worktrees = self.root / "worktrees"
        self.worktrees.mkdir()
        self.bin = self.root / "bin"
        self.bin.mkdir()
        for name in ["gh", "paseo"]:
            (self.bin / name).symlink_to(KIT / "tests/fixture_cli.py")
        self.env = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1",
                        GIT_ALLOW_PROTOCOL="file", GIT_TERMINAL_PROMPT="0",
                        GIT_AUTHOR_NAME="Factory fixture", GIT_AUTHOR_EMAIL="fixture@example.invalid",
                        GIT_COMMITTER_NAME="Factory fixture", GIT_COMMITTER_EMAIL="fixture@example.invalid",
                        PATH=f"{self.bin}{os.pathsep}{os.environ['PATH']}",
                        PASEO_FACTORY_CONFIG=str(self.config_path), FACTORY_FIXTURE=str(self.data_path))
        self.git("init", "--quiet", "--initial-branch=dev", str(self.checkout))
        (self.checkout / "widget.txt").write_text("before\n")
        self.git("add", "widget.txt", cwd=self.checkout)
        self.git("commit", "-qm", "Begin fixture", cwd=self.checkout)
        self.base = self.git("rev-parse", "HEAD", cwd=self.checkout)
        self.git("clone", "--quiet", "--bare", str(self.checkout), str(self.remote))
        self.git("remote", "add", "origin", f"https://github.com/{REPO}", cwd=self.checkout)
        # Route only Git reads to the local bare fixture. The factory never pushes.
        self.git("config", f"url.{self.remote.as_uri()}.insteadOf", f"https://github.com/{REPO}", cwd=self.checkout)
        self.policy = {
            "checkout": str(self.checkout), "project": {"owner": "acme", "number": 9},
            "base": "dev", "ownership_reconciled": True, "ready_statuses": ["Todo"], "priorities": ["P0", "P1", "P2"],
            "blocked_labels": ["blocked"], "verification": {},
            "roles": {"builder": ["disabled/x", "codex/sol"], "verifier": ["claude/sonnet", "codex/sol"]},
            "holds": {},
        }
        self.data = {
            "items": [], "prs": [], "sessions": [],
            "providers": [{"provider": "disabled", "status": "unavailable", "enabled": "Disabled"},
                          {"provider": "codex", "status": "available", "enabled": "Enabled"},
                          {"provider": "claude", "status": "available", "enabled": "Enabled"}],
            "models": {"codex": ["sol"], "claude": ["sonnet"]},
        }
        self.save()
        self.remote_state = self.refs()

    def refs(self):
        return self.git("--git-dir", str(self.remote), "for-each-ref", "--format=%(refname) %(objectname)")

    def save(self):
        self.config_path.write_text(json.dumps({"worktree_root": str(self.worktrees), "repos": {REPO: self.policy}}))
        self.config_path.chmod(0o600)
        self.data_path.write_text(json.dumps(self.data))

    def git(self, *args, cwd=None):
        return subprocess.check_output(["git", *args], cwd=cwd or self.root, env=self.env, text=True).strip()

    def cli(self, *args, playbook=None, receipt=None, ok=True):
        env = dict(self.env, **(playbook or {}))
        result = subprocess.run([sys.executable, str(CLI), *args], env=env, capture_output=True, text=True,
                                input=json.dumps(receipt) if receipt else None, timeout=20)
        if not ok:
            if not result.returncode:
                raise AssertionError(result.stdout)
            return result.stderr
        if result.returncode:
            raise AssertionError(result.stderr)
        return json.loads(result.stdout)

    def discover(self, run):
        return self.cli("select-step", playbook={"PLAYBOOK_RUN_ID": run, "PLAYBOOK_INPUT_REPO": REPO})

    def admit(self, run, child, head, **kwargs):
        return self.cli("review-step", playbook={"PLAYBOOK_INPUT_CLAIM_RUN": run, "PLAYBOOK_RUN_ID": child,
                                                 "PLAYBOOK_INPUT_HEAD": head}, **kwargs)

    def report_session(self, run, role, agent, provider):
        self.data["sessions"].append({"labels": {"playbooks/run": run, "playbooks/step": role},
                                      "id": agent, "provider": provider, "status": "idle"})
        self.save()

    def commit(self, path, content):
        (Path(path) / "widget.txt").write_text(content)
        self.git("add", "widget.txt", cwd=path)
        self.git("commit", "-qm", "Update widget", cwd=path)
        return self.git("rev-parse", "HEAD", cwd=path)

    def review_setup(self, run, child, agent, head):
        self.admit(run, child, head)
        self.cli("dispatch", run, "verifier")
        self.report_session(child, "verifier", agent, "claude/sonnet")
        self.cli("bind", run, "verifier", agent)

    def claims(self):
        with sqlite3.connect(self.home / "claims.sqlite") as db:
            return db.execute("select task,run,state from claims order by task").fetchall()


class FactoryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="factory-fixture-")
        self.addCleanup(self.temp.cleanup)
        self.f = Fixture(self.temp.name)
        self.addCleanup(self.assert_remote_unchanged)

    def assert_remote_unchanged(self):
        self.assertEqual(self.f.remote_state, self.f.refs())

    def test_repo_only_preserves_priority_and_skips_blocked_dependencies(self):
        self.f.data["items"] = [item(1, priority="P2"), item(2, priority="P0"),
                                item(3, status="Blocked", priority="P0"), item(4, priority="P1")]
        self.f.data["blocked_by"] = {"2": [{"state": "open"}]}
        self.f.save()
        match = self.f.discover("one")
        self.assertEqual(match["outcome"], "claimed")
        claimed = json.loads(match["outputs"]["selection"])
        self.assertEqual((claimed["task"], claimed["base"], claimed["initial_head"]), ("issue:4", self.f.base, self.f.base))
        self.assertEqual(self.f.discover("one"), match)

    def test_two_processes_can_only_claim_one_writer(self):
        self.f.data["items"] = [item(1)]
        self.f.save()
        barrier = self.f.root / "barrier"
        barrier.mkdir()
        procs = [subprocess.Popen([sys.executable, str(CLI), "select-step"], stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, text=True, env=dict(self.f.env,
                                      PLAYBOOK_RUN_ID=run, PLAYBOOK_INPUT_REPO=REPO,
                                      FACTORY_RACE=str(barrier))) for run in ("race-a", "race-b")]
        results = []
        for proc in procs:
            out, err = proc.communicate(timeout=20)
            self.assertEqual(proc.returncode, 0, err)
            results.append(json.loads(out)["outcome"])
        self.assertCountEqual(results, ["claimed", "no_task"])
        self.assertEqual(len(self.f.claims()), 1)

    def test_failed_dispatch_retries_only_when_paseo_has_no_session(self):
        self.f.data["items"] = [item(1)]
        self.f.save()
        self.f.discover("recover")
        self.f.cli("prepare", "recover")
        dispatch = self.f.cli("dispatch", "recover", "builder")
        self.assertEqual(dispatch["model"], "codex/sol")
        retry = self.f.cli("dispatch", "recover", "builder", "--retry-after-ready-readback")
        self.assertEqual(retry, dispatch)
        self.f.report_session("recover", "builder", "builder-1", "codex/sol")
        self.assertIn("matching session already exists", self.f.cli(
            "dispatch", "recover", "builder", "--retry-after-ready-readback", ok=False))
        self.assertEqual(self.f.cli("bind", "recover", "builder", "builder-1"), {"session": "builder-1"})
        self.assertEqual(self.f.cli("inspect", "recover")["state"], "building")

    def test_existing_hold_cannot_be_aliased_or_released_by_age(self):
        self.f.data["items"] = [item(20), item(23, kind="PullRequest"), item(25)]
        self.f.data["prs"] = [{"number": 23, "headRefName": "task/20-existing-check",
                               "headRefOid": self.f.base, "baseRefName": "dev", "isDraft": False,
                               "isCrossRepository": False, "closingIssuesReferences": []}]
        self.f.policy["holds"] = {"issue:20": {"pr": 23, "reason": "Prior writer owns it"}}
        self.f.save()
        self.assertEqual(json.loads(self.f.discover("hold")["outputs"]["selection"])["task"], "issue:25")
        self.f.policy["holds"] = {}
        self.f.save()
        self.assertEqual(self.f.discover("later")["outcome"], "no_task")
        self.assertIn(("issue:20", None, "held"), self.f.claims())

    def test_unreconciled_enrolment_refuses_to_claim(self):
        self.f.data["items"] = [item(1)]
        self.f.policy["ownership_reconciled"] = False
        self.f.save()
        result = self.f.cli("select-step", playbook={"PLAYBOOK_RUN_ID": "unreconciled",
                            "PLAYBOOK_INPUT_REPO": REPO}, ok=False)
        self.assertIn("Existing ownership is not reconciled", result)
        self.assertEqual(self.f.claims(), [])

    def test_prepare_refuses_task_blocked_after_claim(self):
        self.f.data["items"] = [item(1)]
        self.f.save()
        self.f.discover("claim")
        self.f.data["items"] = [item(1, status="Blocked")]
        self.f.save()
        self.assertIn("no longer ready", self.f.cli("prepare", "claim", ok=False))
        self.assertEqual(list(self.f.worktrees.iterdir()), [])
        self.assertEqual(self.f.cli("inspect", "claim")["state"], "claimed")

    def test_builder_dispatch_refuses_new_private_owner_hold(self):
        self.f.data["items"] = [item(1)]
        self.f.save()
        self.f.discover("claim")
        self.f.cli("prepare", "claim")
        self.f.policy["holds"] = {"issue:1": {"reason": "Another writer owns the work"}}
        self.f.save()
        self.assertIn("held in the private ownership record",
                      self.f.cli("dispatch", "claim", "builder", ok=False))
        self.assertEqual(self.f.cli("inspect", "claim")["state"], "claimed")

    def test_existing_pr_refuses_new_assignee_after_claim(self):
        branch = "task/1-existing-check"
        self.f.git("--git-dir", str(self.f.remote), "update-ref", f"refs/heads/{branch}", self.f.base)
        self.f.remote_state = self.f.refs()
        self.f.data["items"] = [item(1)]
        self.f.data["prs"] = [{"number": 2, "headRefName": branch, "headRefOid": self.f.base,
                               "baseRefName": "dev", "isDraft": False, "isCrossRepository": False,
                               "state": "OPEN", "closingIssuesReferences": [], "assignees": []}]
        self.f.policy["continuations"] = {"issue:1": {"pr": 2, "head": self.f.base,
                                                    "prior_owner": "previous", "resolution": "explicit release"}}
        self.f.save()
        self.assertEqual(self.f.discover("continuation")["outcome"], "claimed")
        self.f.data["prs"][0]["assignees"] = [{"login": "another-writer"}]
        self.f.save()
        self.assertIn("approved continuation", self.f.cli("prepare", "continuation", ok=False))
        self.assertEqual(list(self.f.worktrees.iterdir()), [])

    def test_no_ready_task_never_creates_a_build_claim(self):
        self.f.data["items"] = [item(1, status="Done"), item(9, assignees=["another-owner"])]
        self.f.save()
        self.assertEqual(self.f.discover("idle")["outcome"], "no_task")
        self.assertEqual(self.f.claims(), [])

    def test_fresh_verifier_proves_exact_head_and_rework_keeps_builder(self):
        self.f.data["items"] = [item(1)]
        self.f.save()
        self.f.discover("parent")
        task = self.f.cli("prepare", "parent")
        self.f.cli("dispatch", "parent", "builder")
        self.f.report_session("parent", "builder", "builder-1", "codex/sol")
        self.f.cli("bind", "parent", "builder", "builder-1")
        first = self.f.commit(task["path"], "incomplete\n")
        self.f.cli("pin", "parent", first)
        self.assertIn("pinned Git commit", self.f.admit("parent", "stale", self.f.base, ok=False))
        self.f.review_setup("parent", "review-1", "verifier-1", first)
        self.assertIn("not ready", self.f.admit("parent", "duplicate", first, ok=False))
        evidence = {"head": first, "base": self.f.base, "checks": [{"command": "test widget", "exit": 1}],
                    "findings": ["widget is incomplete"]}
        self.assertIn("fresh Verifier", self.f.cli("receipt", "parent", "builder-1", first,
                                                  "findings", receipt=evidence, ok=False))
        self.f.cli("receipt", "parent", "verifier-1", first, "findings", receipt=evidence)
        self.assertEqual(self.f.cli("rework", "parent")["session"], "builder-1")
        final = self.f.commit(task["path"], "done\n")
        self.f.cli("pin", "parent", final)
        self.f.review_setup("parent", "review-2", "verifier-2", final)
        seen = self.f.git("show", f"{final}:widget.txt", cwd=task["path"])
        self.assertEqual(seen, "done")
        evidence = {"head": final, "base": self.f.base, "checks": [
            {"command": f"git show {final}:widget.txt", "exit": 0}]}
        self.assertIn("fresh Verifier", self.f.cli("receipt", "parent", "verifier-1", final,
                                                  "pass", receipt=evidence, ok=False))
        self.assertEqual(self.f.cli("receipt", "parent", "verifier-2", final, "pass", receipt=evidence),
                         {"state": "verified", "head": final})


if __name__ == "__main__":
    unittest.main(verbosity=2)
