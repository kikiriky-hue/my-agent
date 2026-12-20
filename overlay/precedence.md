# Team overlay — read this first

This team spec is installed next to a project that already has its own `AGENTS.md`. It lives in `.claude/rules/team.md` and is not committed. Where the two disagree, **the project's `AGENTS.md` wins**, root and nested. Before you touch a file, read the root `AGENTS.md` and every `AGENTS.md` on the path to that file.

Overrides of the spec below:
1. **Commits and git.** There is no standing approval: skip Orchestrator step 1b and apply 3e.5 (workers leave changes uncommitted and list the exact files in the Work Log). Commit, push, merge, and rebase only when the human asks for that exact action in the current turn, and never bypass hooks or signing.
2. **Branches.** Use the base branch and the branch prefixes from the project's `AGENTS.md`. `[BASE_BRANCH]` is `base_branch` in `.claude/scope.json`. The `<type>/` examples in 3d (`feat/`, `fix/`) do not apply when the project lists other prefixes.
3. **PR review.** Before the first finding, read the PR description and every comment (`gh pr view <n> --json title,body,comments,reviews` and `gh api repos/{owner}/{repo}/pulls/<n>/comments`). A finding that collides with a rationale the author already gave must say so. Also follow the project's own Code Review section.
4. **No `CLAUDE.md`.** Never create `CLAUDE.md` or `CLAUDE.local.md`. This file loads through `.claude/rules/`.
5. **Project skills.** Skills in the project's `.claude/skills/` count as extra conditional skills: load one only when its description matches your task, and name it plus the trigger in the Work Log. For evidence, use the project's documented gate commands (lint, typecheck, test), not generic ones.

---

