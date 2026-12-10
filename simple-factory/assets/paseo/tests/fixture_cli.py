#!/usr/bin/env python3
import json
import os
from pathlib import Path
import sys
import time

d = json.loads(Path(os.environ["FACTORY_FIXTURE"]).read_text())
name, args = Path(sys.argv[0]).name, sys.argv[1:]
key = " ".join(args[:2])
if name == "gh":
    if key == "project item-list":
        if os.environ.get("FACTORY_RACE"):
            barrier = Path(os.environ["FACTORY_RACE"])
            (barrier / os.environ["PLAYBOOK_RUN_ID"]).touch()
            stop = time.monotonic() + 5
            while len(list(barrier.iterdir())) < 2:
                if time.monotonic() >= stop:
                    sys.exit("Race fixture did not start both orchestrators")
                time.sleep(0.02)
        result = {"items": d["items"], "totalCount": len(d["items"])}
    elif key == "pr list":
        result = d["prs"]
    elif key == "pr view":
        result = next(pr for pr in d["prs"] if pr["number"] == int(args[2]))
    elif key == "issue view":
        result = d.get("issues", {}).get(args[2], {"state": "OPEN", "assignees": [], "labels": []})
    elif key == "api --method" and args[2] == "GET" and "/dependencies/blocked_by" in args[3]:
        issue = args[3].split("/")[-3]
        result = [d.get("blocked_by", {}).get(issue, [])]
    else:
        sys.exit("Fixture refused GitHub command")
elif name == "paseo":
    if args and args[0] == "ls":
        labels = dict(arg.split("=", 1) for option, arg in zip(args, args[1:]) if option == "--label")
        result = [row for row in d.get("sessions", [])
                  if all(row["labels"].get(k) == v for k, v in labels.items())]
    elif key == "provider ls":
        result = d["providers"]
    elif key == "provider models":
        result = [{"id": model, "aliases": None} for model in d["models"][args[2]]]
    else:
        sys.exit("Fixture refused Paseo command")
else:
    sys.exit("Use only the gh or paseo fixture entry point")
print(json.dumps(result))
