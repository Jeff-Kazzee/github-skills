# Repo-only Factory with Paseo

Say **“run the factory for this repo.”** The orchestrator resolves the repository
from its trusted checkout or project and starts the `factory` Playbook with the
canonical GitHub `owner/repo` as its only input. No issue number, PR number, or
agent choice is needed. For a manual launch, choose **Run the Factory** in the
Paseo Playbooks panel.

The workflow pack is in [assets/paseo/](../assets/paseo/). Copy its
`.paseo/` directory into a dedicated private Git checkout, then register that
checkout as a Paseo project on the shared host. Commit the Playbook files so
Paseo can load them in new workspaces. The Factory checkout holds the run, not
the source being changed. Validate it with Paseo's `validate_playbooks` before
use. There is no OpenBot dependency and no need to patch the plugin.

Keep agents in their normal permission modes. If a provider cannot write the
assigned worktree with those permissions, stop without widening its access.

## Private policy and registry

Keep `config.json` (mode 600) and `claims.sqlite` in one directory (mode 700)
at `~/.local/state/paseo-factory/` on the shared host. Every real Factory
invocation must use this one private registry. `PASEO_FACTORY_CONFIG` is for isolated
fixtures only. No data from the config or registry should be committed to a
public repository. Keep and back up the database independently of code
checkouts. Do not remove or rotate it to unlock work.

Use [config.example.json](../assets/paseo/config.example.json) as the enrolment template. Set the approved GitHub
Projects board, statuses, base, role allowlists, verification contract and
pre-existing holds for each approved repository. The private assigning authority
must reconcile existing owners and holds before setting `ownership_reconciled`
to `true`. The example disables claims. For boards with a designated
priority field set `priority_field` and the ordered `priorities`; otherwise the
board's item order breaks ties. Keep real repository policy, owner records and
credentials out of this catalogue.

Only items on the approved board are candidates. The orchestrator also reads
open PRs to find links and existing work. It checks issue state, assignees and blocking dependencies, local and
remote task branches, and open PRs. PR links use GitHub closing references
or the repository's task branch convention. It de-duplicates a board's PR and
issue rows, and skips foreign or ambiguous work. Continuing an already-open
PR requires private `continuations` approval for the canonical task with
`pr`, exact `head`, `prior_owner` and `resolution`. That configuration cannot
clear an already-imported hold. A hold stays until the assigning authority
resolves the old claim and records that transfer; the runtime intentionally
has no ownership override or TTL release.

## What happens during a run

The first Playbook step claims at most one item in a SQLite transaction keyed by
canonical repository and task, with a separate PR uniqueness check. For a repo
with `serialize_repo: true`, another nonterminal Factory claim keeps new work
out. The registry records the run, branch, worktree, base, initial and reviewed
heads, role targets, bound sessions, and transitions. Two orchestration
instances can discover the same item, but at most one gets a claim.

The claim owner rechecks the current approved board and private holds before
preparing a worktree, starting the Builder, or returning findings to it.
The manager uses the role's first available allowed provider and model. On a
failed or unknown start it reads the actual Playbooks attempt and the labelled
Paseo sessions, including hidden and archived ones, before a retry. An existing
attempt is reconciled to its original session. A confirmed absent attempt
allows one retry. Unknown or conflicting state preserves the claim.

The Builder's reported commit must match a clean Git checkout and contain the
recorded integration base. A separate Playbook admits one exact-head Verifier
per review cycle. Its registered session must differ from the Builder, and its
report must include observed checks, reviewed base and the exact head. Findings
go back to the same Builder conversation, then a fresh Verifier gets its new
head. The Factory stops at a private local receipt. Publication, merge,
deployment, spending and settings changes remain separate human decisions.
Keep a retained branch or verified bundle before closing an unpushed worktree.

## Disposable proof

Run the Python suite from `assets/paseo/` or the copied kit directory on Linux:

```sh
python3 -B -m unittest discover -s tests -v
```

The tests use separate processes for the race, a temporary SQLite registry, a
local bare Git fixture, and strict fake GitHub/Paseo command adapters. The
fixture allows only the `file` Git transport, and it checks the remote refs
before and after every test.

To exercise the same Playbooks runtime installed on the host, set
`PASEO_PLAYBOOKS_SOURCE` to that installation's checkout and
`PASEO_NODE_MODULES` to the installed Paseo CLI's `node_modules` containing
esbuild. Then run:

```sh
node tests/playbook-fixture.cjs
```

This uses the real Playbook loader, runtime, scripts, and local Git operations.
It substitutes deterministic providers and a fake daemon so no live sessions,
provider spending, or remote writes occur. It demonstrates a failed Builder
start, retry after an absent session, a distinct Verifier, and recording the
receipt for the commit passed to that Verifier.
