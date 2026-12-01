#!/usr/bin/env python3
import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys

SHA = re.compile(r"[0-9a-f]{40}")
ID = re.compile(r"[A-Za-z0-9_-]{1,128}")
REPO = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
TASK_BRANCH = re.compile(r"task/([1-9][0-9]*)-[a-z0-9][a-z0-9-]*")
GH_PR_FIELDS = ("number,url,title,state,baseRefName,headRefName,headRefOid,"
                "isDraft,isCrossRepository,closingIssuesReferences,assignees")


class Hold(Exception):
    pass


def command(*args, cwd=None, timeout=30):
    result = subprocess.run(args, cwd=cwd, capture_output=True, text=True, timeout=timeout)
    if result.returncode:
        operation = args[3] if args[:2] == ("git", "-C") else args[1]
        raise Hold(f"{args[0]} {operation} failed (exit {result.returncode})")
    return result.stdout.strip()


def identifier(value):
    if not ID.fullmatch(value or ""):
        raise Hold("Missing or invalid session/run identifier")
    return value


def sha(value):
    if not SHA.fullmatch(value or ""):
        raise Hold("A full Git commit SHA is required")
    return value


def repo_key(name):
    if not REPO.fullmatch(name or "") or any(p in (".", "..") for p in name.split("/")):
        raise Hold("Expected a GitHub owner/repo")
    return name.lower()


def config():
    name = os.environ.get("PASEO_FACTORY_CONFIG")
    path = Path(name) if name else Path.home() / ".local/state/paseo-factory/config.json"
    path = path.absolute()
    if path.parent.stat().st_mode & 0o077 or path.stat().st_mode & 0o077:
        raise Hold("Factory config and its containing directory must be private")
    return json.loads(path.read_text()), path.parent / "claims.sqlite"


def gh(*args):
    return json.loads(command("gh", *args))


def git(directory, *args):
    return command("git", "-C", str(directory), *args)


def remote_matches(source, repo):
    url = git(source, "config", "--get", "remote.origin.url")
    paths = ("https://github.com/", "git@github.com:", "ssh://git@github.com/")
    return any(url.lower().removesuffix(".git") == prefix + repo for prefix in paths)


def local_and_remote_branches(source):
    local = git(source, "for-each-ref", "--format=%(refname)", "refs/heads").splitlines()
    remote = dict((ref, sha(oid)) for oid, ref in
                  (line.split() for line in git(source, "ls-remote", "--heads", "origin").splitlines()))
    return set(local), remote


def task_for_pr(repo, pr):
    linked = {int(item["number"]) for item in pr.get("closingIssuesReferences", [])
              if ((item.get("repository") or {}).get("nameWithOwner", "").lower() == repo
                  or (item.get("url") or "").lower() == f"https://github.com/{repo}/issues/{item['number']}")}
    branch = TASK_BRANCH.fullmatch(pr["headRefName"])
    if branch and not pr["isCrossRepository"]:
        linked.add(int(branch[1]))
    return linked


def board_prs(repo, item):
    return {
        int(match[1]) for url in (item.get("linked pull requests") or [])
        if (match := re.fullmatch(rf"https://github\.com/{re.escape(repo)}/pull/([1-9][0-9]*)",
                                  str(url).lower()))
    }


def discover(repo, policy, prs, items, local, remote):
    """Only board items are eligible. Links and refs can narrow scope, never enroll new work."""
    ready_statuses = policy["ready_statuses"]
    blocked_labels = {label.lower() for label in policy.get("blocked_labels", [])}
    rank = {name: pos for pos, name in enumerate(policy.get("priorities", []))}
    priorities = policy.get("priority_field", "priority")
    candidates, skipped = [], []
    issue_items = {int(item["content"]["number"]) for item in items
                   if (item.get("content") or {}).get("type") == "Issue"
                   and item["content"].get("repository", "").lower() == repo}
    for item in items:
        content = item.get("content") or {}
        if content.get("repository", "").lower() != repo:
            continue
        kind = content.get("type")
        if kind not in ("Issue", "PullRequest"):
            continue
        number = int(content["number"])
        issue = number if kind == "Issue" else None
        pr_number = number if kind == "PullRequest" else None
        reasons = []
        if issue is not None:
            explicit_links = board_prs(repo, item)
            linked = [pr for pr in prs if issue in task_for_pr(repo, pr) or pr["number"] in explicit_links]
        else:
            linked = [pr for pr in prs if pr["number"] == pr_number]
            related = task_for_pr(repo, linked[0]) if linked else set()
            if related & issue_items:
                continue
            if len(related) == 1:
                issue = next(iter(related))
            elif related:
                reasons.append("ambiguous issue links")
            if not linked:
                reasons.append("approved PR is no longer open")
        key = f"issue:{issue}" if issue is not None else f"pr:{pr_number}"
        if item.get("status") not in ready_statuses:
            reasons.append("not ready on the approved board")
        if set(label.lower() for label in item.get("labels", [])) & blocked_labels:
            reasons.append("blocked label")
        if item.get("assignees"):
            reasons.append("has an assignee")
        release = (policy.get("continuations") or {}).get(key)
        existing = None
        if linked:
            if len(linked) == 1 and release:
                pr = linked[0]
                if (release.get("pr") == pr["number"] and release.get("head") == pr["headRefOid"]
                        and release.get("prior_owner") and release.get("resolution")
                        and not pr["isCrossRepository"] and pr["baseRefName"] == policy["base"]
                        and not pr["isDraft"] and not pr.get("assignees")):
                    existing = pr
            if not existing:
                reasons.append("open PR requires a recorded ownership release")
        prefixes = (f"refs/heads/task/{issue}-", f"refs/heads/issue-{issue}-")
        branch = existing["headRefName"] if existing else None
        branches = set(local) | remote.keys()
        if issue is not None and any(ref.startswith(prefixes) and ref != f"refs/heads/{branch}" for ref in branches):
            reasons.append("other task branch exists")
        if existing and (f"refs/heads/{branch}" in local or
                         remote.get(f"refs/heads/{branch}") != existing["headRefOid"]):
            reasons.append("existing PR branch not safe to check out from the recorded head")
        if reasons:
            skipped.append({"task": key, "prs": [pr["number"] for pr in linked], "reason": ", ".join(reasons)})
            continue
        if not branch:
            slug = re.sub(r"[^a-z0-9]+", "-", content["title"].lower()).strip("-")[:55].rstrip("-")
            branch = f"task/{issue}-{slug or 'work'}"
        if not TASK_BRANCH.fullmatch(branch):
            skipped.append({"task": key, "reason": "not on a repository task branch"})
            continue
        issue_url = f"https://github.com/{repo}/issues/{issue}" if issue is not None else None
        candidates.append((rank.get(item.get(priorities), len(rank)), {
            "repo": repo, "task": key, "issue": issue, "branch": branch,
            "board_item": {"type": kind, "number": number},
            "issue_url": issue_url, "pr": existing["number"] if existing else None,
            "pr_url": f"https://github.com/{repo}/pull/{existing['number']}" if existing else None,
            "initial_head": existing["headRefOid"] if existing else None,
            "continuation": release if existing else None,
        }))
    # Python's stable sort preserves the project's board order when priorities tie or are absent.
    return [task for _, task in sorted(candidates, key=lambda entry: entry[0])], skipped


class Registry:
    def __init__(self, path):
        self.db = sqlite3.connect(path, timeout=15, isolation_level=None)
        Path(path).chmod(0o600)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
          CREATE TABLE IF NOT EXISTS claims(
            repo TEXT NOT NULL, task TEXT NOT NULL, pr INTEGER, run TEXT UNIQUE,
            state TEXT NOT NULL, branch TEXT, base TEXT, head TEXT, path TEXT,
            builder TEXT, target TEXT, review_run TEXT, verifier TEXT,
            verifier_target TEXT, decision TEXT, packet TEXT NOT NULL,
            PRIMARY KEY(repo, task), UNIQUE(repo, pr));
          CREATE TABLE IF NOT EXISTS history(
            id INTEGER PRIMARY KEY, run TEXT NOT NULL, event TEXT NOT NULL,
            detail TEXT NOT NULL, recorded TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
        """)

    @contextmanager
    def transaction(self):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            self.db.rollback()
            raise
        else:
            self.db.commit()

    def audit(self, run, event, detail):
        self.db.execute("INSERT INTO history(run,event,detail) VALUES(?,?,?)",
                        (run, event, json.dumps(detail)))

    def get(self, run):
        row = self.db.execute("SELECT * FROM claims WHERE run=?", (identifier(run),)).fetchone()
        if row is None:
            raise Hold("This run does not own a claim")
        return dict(row)

    def update(self, run, **fields):
        sql = ", ".join(f"{name}=?" for name in fields)
        self.db.execute(f"UPDATE claims SET {sql} WHERE run=?", (*fields.values(), run))

    def blocked(self, repo, run, task, pr):
        row = self.db.execute(
            "SELECT state FROM claims WHERE repo=? AND (task=? OR pr=?) AND run IS NOT ?",
            (repo, task, pr, run)).fetchone()
        return row["state"] if row else None

    def choose(self, repo, run, policy, candidates):
        with self.transaction():
            for key, hold in policy.get("holds", {}).items():
                self.db.execute(
                    "INSERT INTO claims(repo,task,pr,state,branch,head,packet) VALUES(?,?,?,'held',?,?,?) "
                    "ON CONFLICT(repo,task) DO NOTHING",
                    (repo, key, hold.get("pr"), hold.get("branch"), hold.get("head"), json.dumps(hold)))
                row = self.db.execute("SELECT state FROM claims WHERE repo=? AND task=?",
                                      (repo, key)).fetchone()
                if row["state"] != "held":
                    raise Hold(f"New ownership hold conflicts with active record for {key}")
            existing = self.db.execute("SELECT repo,packet FROM claims WHERE run=?", (run,)).fetchone()
            if existing:
                if existing["repo"] != repo:
                    raise Hold("Run already bound to another repository")
                return json.loads(existing["packet"])
            if policy.get("serialize_repo") and self.db.execute(
                    "SELECT 1 FROM claims WHERE repo=? AND state NOT IN ('held','verified')", (repo,)).fetchone():
                return None
            for task in candidates:
                taken = self.db.execute(
                    "SELECT 1 FROM claims WHERE repo=? AND (task=? OR pr=?)",
                    (repo, task["task"], task["pr"])).fetchone()
                if taken:
                    continue
                self.db.execute(
                    "INSERT INTO claims(repo,task,pr,run,state,branch,base,head,path,packet) "
                    "VALUES(?,?,?,?,'claimed',?,?,?,?,?)",
                    (repo, task["task"], task["pr"], run, task["branch"], task["base"],
                     task["initial_head"], task["path"], json.dumps(task)))
                self.audit(run, "claimed", {"task": task["task"], "base": task["base"], "head": task["initial_head"]})
                return task
            return None


def current_issue_block(repo, issue, policy):
    if issue is None:
        return None
    data = gh("issue", "view", str(issue), "--repo", repo, "--json", "state,assignees,labels")
    if data["state"] != "OPEN":
        return "issue is no longer open"
    if data["assignees"]:
        return "issue has an assignee"
    labels = {label["name"].lower() for label in data["labels"]}
    if labels & {label.lower() for label in policy.get("blocked_labels", [])}:
        return "issue has a blocked label"
    blocked = gh("api", "--method", "GET", f"repos/{repo}/issues/{issue}/dependencies/blocked_by",
                 "--paginate", "--slurp")
    if any(dependency["state"] != "closed" for page in blocked for dependency in page):
        return "open blocking issue"
    return None


def enrolled_policy(config_data, repo, task=None):
    policy = config_data["repos"].get(repo)
    if not policy:
        raise Hold("No approved backlog policy for this repository")
    if policy.get("ownership_reconciled") is not True:
        raise Hold("Existing ownership is not reconciled for this repository")
    if task is not None:
        for key, hold in policy.get("holds", {}).items():
            if key == task["task"] or (task["pr"] is not None and hold.get("pr") == task["pr"]):
                raise Hold("Task is now held in the private ownership record")
        if task["pr"] is not None and (policy.get("continuations") or {}).get(task["task"]) != task.get("continuation"):
            raise Hold("Existing PR continuation approval changed")
        if (policy["base"] != task["base_ref"] or
                str(Path(policy["checkout"]).resolve()) != task["source"]):
            raise Hold("Approved checkout or integration base changed")
    return policy


def board_items(policy):
    board = policy["project"]
    limit = 1000
    data = gh("project", "item-list", str(int(board["number"])), "--owner", board["owner"],
              "--format", "json", "--limit", str(limit))
    if len(data["items"]) != data["totalCount"] or len(data["items"]) >= limit:
        raise Hold("Approved backlog is incomplete")
    return data["items"]


def check_current_approval(config_data, task):
    repo = task["repo"]
    policy = enrolled_policy(config_data, repo, task)
    board_id = task["board_item"]
    if policy["project"] != task["project"]:
        raise Hold("Approved backlog changed")
    ready = next((
        item for item in board_items(policy)
        if (item.get("content") or {}).get("repository", "").lower() == repo and
        (item.get("content") or {}).get("type") == board_id["type"] and
        (item.get("content") or {}).get("number") == board_id["number"] and
        item.get("status") in policy["ready_statuses"] and not item.get("assignees") and not
        ({label.lower() for label in item.get("labels", [])} &
         {label.lower() for label in policy.get("blocked_labels", [])})
    ), None)
    if not ready or current_issue_block(repo, task["issue"], policy):
        raise Hold("Task is no longer ready on the approved backlog")
    if task["pr"]:
        pr = gh("pr", "view", str(task["pr"]), "--repo", repo, "--json", GH_PR_FIELDS)
        if (pr["state"] != "OPEN" or pr["isCrossRepository"] or pr["isDraft"] or pr.get("assignees")
                or pr["headRefOid"] != task["initial_head"] or
                pr["baseRefName"] != task["base_ref"] or pr["headRefName"] != task["branch"]):
            raise Hold("Existing PR no longer matches the approved continuation")
    else:
        prs = gh("pr", "list", "--repo", repo, "--state", "open", "--limit", "1000", "--json", GH_PR_FIELDS)
        linked = board_prs(repo, ready)
        if len(prs) >= 1000 or any(
                pr["number"] in linked or task["issue"] in task_for_pr(repo, pr) for pr in prs):
            raise Hold("Issue acquired a PR or open PR listing was incomplete")


def select(registry, config_data, run, name):
    key = repo_key(name)
    policy = enrolled_policy(config_data, key)
    source = Path(policy["checkout"]).resolve(strict=True)
    if not remote_matches(source, key):
        raise Hold("The enrolled checkout does not match the requested repository")
    items = board_items(policy)
    limit = 1000
    prs = gh("pr", "list", "--repo", key, "--state", "open", "--limit", str(limit), "--json", GH_PR_FIELDS)
    if len(prs) >= limit:
        raise Hold("Open PR listing is incomplete")
    local, remote = local_and_remote_branches(source)
    base = remote.get("refs/heads/" + policy["base"])
    if not base:
        raise Hold("The approved integration branch was not found")
    candidates, skipped = discover(key, policy, prs, items, local, remote)
    today = datetime.now(timezone.utc).strftime("%Y%m%d")
    ready = []
    for item in candidates:
        hold = policy.get("holds", {}).get(item["task"])
        state = registry.blocked(key, run, item["task"], item["pr"])
        reason = (hold.get("reason", "private ownership hold") if hold else
                  (f"private registry state is {state}" if state else current_issue_block(key, item["issue"], policy)))
        if reason:
            skipped.append({"task": item["task"], "reason": reason})
            continue
        suffix = f"t{item['issue']}" if item["issue"] is not None else f"pr{item['pr']}"
        item.update(base=base, base_ref=policy["base"], source=str(source), project=policy["project"],
                    initial_head=item["initial_head"] or base,
                    path=str(Path(config_data["worktree_root"]) / f"{key.split('/')[1]}-{suffix}-{today}"),
                    verifier=policy["verification"])
        ready.append(item)
    task = registry.choose(key, run, policy, ready)
    return {"outcome": "claimed" if task else "no_task",
            "summary": f"Claimed {task['issue_url'] or task['pr_url']}" if task else "No eligible unclaimed task.",
            "outputs": {"selection": json.dumps(task or {"skipped": skipped})}}


def checked_tree(row):
    path = row["path"]
    if (git(path, "rev-parse", "--show-toplevel") != str(Path(path).resolve()) or
            git(path, "symbolic-ref", "--short", "HEAD") != row["branch"]):
        raise Hold("The recorded task worktree or branch no longer matches")
    if git(path, "status", "--porcelain=v1", "--untracked-files=all"):
        raise Hold("Task worktree is not clean")
    return sha(git(path, "rev-parse", "HEAD"))


def prepare(registry, config_data, run):
    with registry.transaction():
        row = registry.get(run)
        task = json.loads(row["packet"])
        if row["state"] != "claimed":
            raise Hold("Only a claimed task can prepare a worktree")
        check_current_approval(config_data, task)
        path, source, base_ref = row["path"], task["source"], task["base_ref"]
        if Path(path).exists():
            if row["decision"] != "prepared" or checked_tree(row) != row["head"]:
                raise Hold("Existing worktree is not the one this run recorded")
            return task
        local, remote = local_and_remote_branches(source)
        ref = "refs/heads/" + row["branch"]
        if remote.get("refs/heads/" + base_ref) != row["base"]:
            raise Hold("Integration base changed since selection")
        if ref in local or (ref in remote and (not row["pr"] or remote[ref] != row["head"])):
            raise Hold("Task branch appeared or moved since selection")
        if not remote_matches(source, row["repo"]):
            raise Hold("Origin no longer points to the enrolled repository")
        if not row["pr"]:
            prefixes = (f"refs/heads/task/{task['issue']}-", f"refs/heads/issue-{task['issue']}-")
            if any(name.startswith(prefixes) for name in local | remote.keys()):
                raise Hold("Issue acquired another branch since selection")
        git(source, "fetch", "--no-tags", "--no-write-fetch-head", "origin", row["head"])
        git(source, "worktree", "add", "-b", row["branch"], path, row["head"])
        if checked_tree(row) != row["head"]:
            raise Hold("Worktree did not start at the exact recorded commit")
        registry.update(run, decision="prepared")
        registry.audit(run, "prepared", {"path": path})
        return task


def observed(run, step):
    entries = json.loads(command("paseo", "ls", "--global", "--all", "--json",
                                 "--label", f"playbooks/run={run}", "--label", f"playbooks/step={step}"))
    if not isinstance(entries, list) or not all(isinstance(record, dict) for record in entries):
        raise Hold("Paseo session lookup returned an unknown shape")
    sessions = {}
    for record in entries:
        labels = record.get("labels", {})
        if labels.get("playbooks/run") != run or labels.get("playbooks/step") != step:
            raise Hold("Paseo session listing was not scoped to this run and step")
        if record.get("archivedAt") is None and not record.get("archived", False):
            agent = identifier(record.get("agentId") or record.get("id"))
            sessions[agent] = record
    return sessions


def available_target(targets):
    providers = json.loads(command("paseo", "provider", "ls", "--json"))
    if not isinstance(providers, list):
        raise Hold("Paseo provider lookup returned an unknown shape")
    live = {record.get("id") or record.get("provider") for record in providers
            if record.get("status") == "available" and record.get("enabled", True) not in (False, "Disabled")}
    for target in targets:
        provider, model = target.split("/", 1)
        if provider not in live:
            continue
        models = json.loads(command("paseo", "provider", "models", provider, "--json"))
        if isinstance(models, dict):
            models = models.get("models", [])
        if any(row.get("id") == model or model in (row.get("aliases") or []) for row in models):
            return target
    raise Hold("No provider/model from this role's allowed list is available")


def dispatch(registry, config_data, run, role, retry=False):
    with registry.transaction():
        row = registry.get(run)
        current = "claimed" if role == "builder" else "reviewing"
        pending = role + "_dispatching"
        child = run if role == "builder" else row["review_run"]
        if not child or row["state"] != (pending if retry else current):
            raise Hold("Dispatch is not in the expected claim state")
        if role == "builder":
            if row["decision"] != "prepared":
                raise Hold("Task worktree is not prepared")
            check_current_approval(config_data, json.loads(row["packet"]))
        if checked_tree(row) != row["head"]:
            raise Hold("Task HEAD moved before dispatch")
        sessions = observed(child, role)
        if sessions or row[role]:
            raise Hold("A matching session already exists, reconcile it without starting another")
        if retry and registry.db.execute("SELECT 1 FROM history WHERE run=? AND event=? AND json_extract(detail,'$.run')=?",
                                          (run, role + "_retried", child)).fetchone():
            raise Hold("One automatic dispatch retry was already used")
        target = available_target(config_data["repos"][row["repo"]]["roles"][role])
        registry.update(run, state=pending, **{"target" if role == "builder" else "verifier_target": target})
        registry.audit(run, role + ("_retried" if retry else "_armed"), {"target": target, "run": child})
        return {"run": child, "step": role, "model": target}


def bind(registry, config_data, run, role, agent):
    agent = identifier(agent)
    with registry.transaction():
        row = registry.get(run)
        if role == "builder":
            check_current_approval(config_data, json.loads(row["packet"]))
        pending = role + "_dispatching"
        bound = "building" if role == "builder" else "verifying"
        if row["state"] == bound and row[role] == agent:
            return {"session": agent}
        if row["state"] != pending:
            raise Hold("No pending dispatch for this role")
        child = run if role == "builder" else row["review_run"]
        sessions = observed(child, role)
        if set(sessions) != {agent} or agent == row["builder"]:
            raise Hold("Cannot reconcile to one distinct Paseo session")
        observed_provider = sessions[agent].get("provider")
        selected = row["target" if role == "builder" else "verifier_target"]
        if observed_provider not in (selected, selected.split("/", 1)[0]):
            raise Hold("Paseo session used a different provider or model")
        registry.update(run, state=bound, **{role: agent})
        registry.audit(run, role + "_bound", {"session": agent, "target": selected})
        return {"session": agent}


def pin(registry, run, head):
    head = sha(head)
    with registry.transaction():
        row = registry.get(run)
        if row["state"] != "building" or checked_tree(row) != head:
            raise Hold("Builder report does not match a clean current worktree")
        start = json.loads(row["packet"])["initial_head"]
        for ancestor in {row["base"], start}:
            git(row["path"], "merge-base", "--is-ancestor", ancestor, head)
        if git(row["path"], "rev-parse", f"{head}^{{tree}}") == git(row["path"], "rev-parse", f"{row['base']}^{{tree}}"):
            raise Hold("Builder did not produce a change against the reviewed base")
        registry.update(run, state="review_pending", head=head)
        registry.audit(run, "pinned", {"head": head, "base": row["base"]})
        return {"head": head, "base": row["base"]}


def admit_review(registry, claim_run, review_run, head):
    identifier(review_run)
    with registry.transaction():
        row = registry.get(claim_run)
        if sha(head) != row["head"] or checked_tree(row) != head:
            raise Hold("Review was not launched at the pinned Git commit")
        if row["review_run"] == review_run and row["state"] == "reviewing":
            pass
        elif row["state"] == "review_pending" and not row["review_run"] and review_run != claim_run:
            registry.update(claim_run, state="reviewing", review_run=review_run)
            registry.audit(claim_run, "review_admitted", {"run": review_run, "head": head})
        else:
            raise Hold("A review already exists or the claim is not ready for review")
        return {"claim_run": claim_run, "path": row["path"], "head": head, "base": row["base"],
                "verification": json.loads(row["packet"])["verifier"]}


def receipt(registry, run, agent, head, verdict, evidence):
    with registry.transaction():
        row = registry.get(run)
        if (row["state"] != "verifying" or row["verifier"] != identifier(agent) or agent == row["builder"]
                or row["head"] != sha(head) or checked_tree(row) != head):
            raise Hold("Receipt is not from the fresh Verifier at the pinned commit")
        if evidence.get("head") != head or evidence.get("base") != row["base"]:
            raise Hold("Receipt head or reviewed base does not match the claim")
        policy = json.loads(row["packet"])["verifier"]
        checks = evidence.get("checks")
        if not isinstance(checks, list) or not checks or not all(
                isinstance(check, dict) and check.get("command") and
                type(check.get("exit")) is int for check in checks):
            raise Hold("Receipt requires commands with observed exit codes")
        if verdict == "pass" and any(check["exit"] != 0 for check in checks):
            raise Hold("A passing receipt cannot contain a failed required check")
        if verdict == "findings" and not evidence.get("findings"):
            raise Hold("A findings receipt must explain the reproducible failure")
        if verdict not in ("pass", "findings"):
            raise Hold("Unknown verdict")
        if policy.get("answer_key_required"):
            sha(evidence.get("answer_key"))
        state = "verified" if verdict == "pass" else "rework_required"
        registry.update(run, state=state)
        registry.audit(run, state, {"head": head, "agent": agent, "review_run": row["review_run"],
                                   "evidence": evidence})
        return {"state": state, "head": head}


def rework(registry, config_data, run):
    with registry.transaction():
        row = registry.get(run)
        if row["state"] != "rework_required":
            raise Hold("No verified findings to return to the Builder")
        check_current_approval(config_data, json.loads(row["packet"]))
        if set(observed(run, "builder")) != {row["builder"]}:
            raise Hold("Original Builder cannot be reconciled, no replacement writer authorised")
        registry.update(run, state="building", review_run=None, verifier=None, verifier_target=None)
        registry.audit(run, "rework", {"session": row["builder"]})
        return {"session": row["builder"]}


def main():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("select-step")
    sub.add_parser("review-step")
    for action in ("prepare", "inspect", "dispatch", "bind", "pin", "receipt", "rework"):
        p = sub.add_parser(action)
        p.add_argument("run", type=identifier)
        if action in ("dispatch", "bind"):
            p.add_argument("role", choices=["builder", "verifier"])
        if action == "dispatch":
            p.add_argument("--retry-after-ready-readback", action="store_true")
        if action in ("bind", "receipt"):
            p.add_argument("agent", type=identifier)
        if action in ("pin", "receipt"):
            p.add_argument("head", type=sha)
        if action == "receipt":
            p.add_argument("verdict", choices=["pass", "findings"])
    a = parser.parse_args()
    os.umask(0o077)
    try:
        settings, database = config()
        reg = Registry(database)
        if a.action == "select-step":
            result = select(reg, settings, identifier(os.environ.get("PLAYBOOK_RUN_ID")),
                            os.environ.get("PLAYBOOK_INPUT_REPO"))
        elif a.action == "review-step":
            data = admit_review(reg, os.environ.get("PLAYBOOK_INPUT_CLAIM_RUN"),
                                os.environ.get("PLAYBOOK_RUN_ID"), os.environ.get("PLAYBOOK_INPUT_HEAD"))
            result = {"summary": "Exact-head review admitted.", "outputs": {"packet": json.dumps(data)}}
        elif a.action == "prepare":
            result = prepare(reg, settings, a.run)
        elif a.action == "inspect":
            result = reg.get(a.run)
        elif a.action == "dispatch":
            result = dispatch(reg, settings, a.run, a.role, a.retry_after_ready_readback)
        elif a.action == "bind":
            result = bind(reg, settings, a.run, a.role, a.agent)
        elif a.action == "pin":
            result = pin(reg, a.run, a.head)
        elif a.action == "receipt":
            result = receipt(reg, a.run, a.agent, a.head, a.verdict, json.load(sys.stdin))
        else:
            result = rework(reg, settings, a.run)
        print(json.dumps(result))
    except (Hold, OSError, ValueError, KeyError, sqlite3.Error, subprocess.TimeoutExpired) as error:
        print(f"Factory held: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
