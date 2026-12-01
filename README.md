# GitHub skills

Agent skills for GitHub work. Each is a folder with a `SKILL.md` that Claude Code, Codex, OpenCode and other agents that read Agent Skills can load.

| Skill | What it does |
|---|---|
| [`simple-factory`](simple-factory/SKILL.md) | Run one GitHub or Entire task with project templates, agent handoffs and revision checks |
| [`github-flow`](github-flow/SKILL.md) | Take an independent change from a fresh branch through review, checks and safe cleanup |
| [`git-flow`](git-flow/SKILL.md) | Choose the development, promotion, isolated release or urgent hotfix route and track each destination |
| [`commit`](commit/SKILL.md) | Writes commits and merge messages with one logical change, a subject that stands alone, a body that says why, and trailers |
| [`pr-template`](pr-template/SKILL.md) | Writes every pull request in one format: ELI5, before and after, proof, testing, risk and a checklist, with evidence attached |
| [`review-gate`](review-gate/SKILL.md) | Sets a pull request's risk level from its diff and says how much review it needs |
| [`issues-and-releases`](issues-and-releases/SKILL.md) | Files issues a maintainer can act on, writes issue comments, and cuts releases people can trust |
| [`readme`](readme/SKILL.md) | Writes or rewrites a repository README that shows the project on its first screen and proves every claim |
| [`contributing`](contributing/SKILL.md) | Writes a CONTRIBUTING.md that takes a first-time contributor from a fresh clone to a merged PR |
| [`babysit-pr`](babysit-pr/SKILL.md) | Watches your PR through CI and review, fixes failing checks, and answers each review thread |
| [`review-comments`](review-comments/SKILL.md) | Writes a reviewer's inline comments, suggested changes and review summary, each labeled and actionable |
| [`discussions`](discussions/SKILL.md) | Writes Discussions announcements, proposals, questions, answers and category forms |
| [`repo-docs`](repo-docs/SKILL.md) | Lays out a docs folder or wiki, writes each page from its type's template, and checks links and freshness |
| [`repo-standards`](repo-standards/SKILL.md) | Audits a repo against these skills and installs the templates, forms and blocking CI check that enforce them |
| [`e2b-sandbox`](e2b-sandbox/SKILL.md) | Runs a build or test in a clean E2B sandbox, billed to the right home's workspace, with the key kept outside the sandbox |

## Repository workflow

This repository uses the lightweight development and production route. Start a fresh `task/<id>-<slug>` from `origin/dev` and target `dev`. Use the GitHub flow skill for the PR and the Git flow promotion route from `dev` to `prod`. Follow the existing PR template, review gate and exact-text approval requirement. Every merge needs Jeff's approval of the checked head.

## Install

Install both branching folders from the same reviewed revision, including their `references/` directories. Each runtime or hosted workspace needs access to that revision. On a managed machine with a shared skill catalogue, use its existing discovery links. Check the two names in a fresh session.

Copy or link a skill folder into your agent's skills folder. For Claude Code:

```sh
git clone https://github.com/Jeff-Kazzee/github-skills
cp -r github-skills/pr-template ~/.claude/skills/
```

## Tests

Every skill with a script ships tests. The `ci` workflow runs them on Linux and Windows for each pull request. Run them from the repo root:

```sh
node --test */scripts/*.test.mjs
(cd babysit-pr/scripts && python -m unittest)
```

CI uses Node 24 and Python 3.13. The `pr-wait` tests stub every `gh` call, so they never call GitHub.

The Node scripts need Node 22.18 or later on the 22 line, or Node 24.2 or later. Older versions lack `import.meta.main`, so a checker started through a loader that maps its path can exit 0 without running.

## Notes

These skills were written for one person's workflow. Some rules name that owner, for example the GitHub account that `review-gate` trusts. Change those lines for your own setup.

## License

MIT. See [LICENSE](LICENSE).
