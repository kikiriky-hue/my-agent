#!/usr/bin/env python3
"""Table test for guard.py. Run: python3 .claude/hooks/test_guard.py"""
import json
import os
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
GUARD = os.path.join(HERE, "guard.py")
SCOPE = {"frontend_dirs": ["web"], "backend_dirs": ["api"], "test_dirs": ["tests"],
         "migration_dirs": ["api/db/migrations"], "heavy_command_lock": False}


def run(project, role, tool, tool_input):
    env = dict(os.environ, CLAUDE_PROJECT_DIR=project)
    payload = {"agent_type": role, "tool_name": tool, "tool_input": tool_input, "cwd": project}
    p = subprocess.run([sys.executable, GUARD], input=json.dumps(payload), capture_output=True, text=True, env=env)
    if p.returncode == 2:
        return "deny"
    if p.stdout.strip():
        return json.loads(p.stdout)["hookSpecificOutput"]["permissionDecision"]
    return "allow"


def B(cmd):
    return ("Bash", {"command": cmd})


def W(path):
    return ("Write", {"file_path": path, "content": "x"})


CASES = [
    # Bash, all roles
    ("backend-dev", *B("git commit -m 'T-01: add login'"), "allow"),
    ("backend-dev", *B("git commit -m 'x\n\nCo-Authored-By: Claude <noreply@anthropic.com>'"), "deny"),
    ("backend-dev", *B("gh pr create --title t --body '\U0001F916 Generated with [Claude Code](https://claude.com/claude-code)'"), "deny"),
    ("backend-dev", *B("git add -A"), "deny"),
    ("backend-dev", *B("git add ."), "deny"),
    ("backend-dev", *B("git add api/users.py"), "allow"),
    ("backend-dev", *B("git add .blackboard/tasks/T-01.md"), "deny"),
    ("frontend-dev", *B("git reset --hard HEAD~1"), "deny"),
    ("frontend-dev", *B("git checkout -- web/app.tsx"), "deny"),
    ("frontend-dev", *B("git checkout -b feat/T-01-login"), "allow"),
    ("frontend-dev", *B("git commit -m 'note: never run git reset --hard'"), "allow"),
    ("orchestrator", *B("git push origin feat/x"), "ask"),
    ("orchestrator", *B("git push --force origin feat/x"), "ask"),
    ("orchestrator", *B("git pull origin main"), "allow"),
    ("orchestrator", *B("gh pr merge 3"), "deny"),
    ("orchestrator", *B("gh pr create --title t --body b"), "ask"),
    ("frontend-dev", *B("rm -rf web/old"), "ask"),
    ("frontend-dev", *B("npm install lodash"), "ask"),
    ("frontend-dev", *B("npm install"), "allow"),
    ("backend-dev", *B("pip install requests"), "ask"),
    ("backend-dev", *B("alembic upgrade head"), "ask"),
    ("backend-dev", *B("python3 ~/.claude/skills/ui-ux-pro-max/scripts/search.py 'x' --persist"), "ask"),
    ("frontend-dev", *B("python3 ~/.claude/skills/ui-ux-pro-max/scripts/search.py 'x' --domain ux --force"), "deny"),
    ("backend-dev", *B("pytest -q"), "allow"),
    # PR review commands
    ("reviewer", *B("gh pr diff 3"), "allow"),
    ("reviewer", *B("gh api repos/o/r/pulls/3/reviews --input review.json"), "allow"),
    ("reviewer", *B("gh pr review 3 --approve"), "deny"),
    ("reviewer", *B("gh api repos/o/r/pulls/3/reviews -f event=APPROVE"), "deny"),
    ("reviewer", *B("gh pr review 3 --comment --body-file b.md"), "allow"),
    ("frontend-dev", *B("gh pr comment 3 --body hi"), "deny"),
    # reviewer is read-only
    ("reviewer", *B("git show abc123"), "allow"),
    ("reviewer", *B("git diff abc..def"), "allow"),
    ("reviewer", *B("git commit -m x"), "deny"),
    ("reviewer", *B("sed -i 's/a/b/' api/x.py"), "deny"),
    ("reviewer", *B("echo hi > api/x.py"), "deny"),
    ("reviewer", *B("cat >> .blackboard/tasks/T-01.md <<'EOF'\nfinding\nEOF"), "allow"),
    ("reviewer", *B("gh pr diff 3 2>/dev/null | head"), "allow"),
    # paths
    ("frontend-dev", *W("web/src/App.tsx"), "allow"),
    ("frontend-dev", *W("api/users.py"), "deny"),
    ("frontend-dev", *W("web/src/App.test.tsx"), "deny"),
    ("frontend-dev", *W("web/package.json"), "ask"),
    ("frontend-dev", *W(".blackboard/tasks/T-01.md"), "allow"),
    ("frontend-dev", *W(".blackboard/BOARD.md"), "deny"),
    ("frontend-dev", *W("AGENTS.md"), "deny"),
    ("frontend-dev", *W(".claude/settings.json"), "deny"),
    ("frontend-dev", *W("web/../api/users.py"), "deny"),
    ("frontend-dev", *W("/etc/hosts"), "deny"),
    ("backend-dev", *W("api/users.py"), "allow"),
    ("backend-dev", *W("api/db/migrations/001.sql"), "ask"),
    ("backend-dev", *W("api/test_users.py"), "deny"),
    ("backend-dev", *W(".github/workflows/ci.yml"), "deny"),
    ("tester", *W("tests/test_users.py"), "allow"),
    ("tester", *W("web/src/App.test.tsx"), "allow"),
    ("tester", *W("api/users.py"), "deny"),
    ("reviewer", *W(".blackboard/tasks/T-01.md"), "allow"),
    ("reviewer", *W("api/users.py"), "deny"),
    ("orchestrator", *W(".blackboard/BOARD.md"), "allow"),
    ("orchestrator", *W(".blackboard/BOARD.template.md"), "ask"),
    ("orchestrator", *W("api/users.py"), "deny"),
    # graphify (3g)
    ("backend-dev", *B("graphify query 'patient registration' --budget 800"), "allow"),
    ("frontend-dev", *B("graphify affected \"PatientService\""), "allow"),
    ("tester", *B("graphify path A B"), "allow"),
    ("reviewer", *B("graphify update ."), "deny"),
    ("frontend-dev", *B("graphify update ."), "deny"),
    ("orchestrator", *B("graphify update ."), "allow"),
    ("orchestrator", *B("graphify claude install"), "ask"),
    ("backend-dev", *B("graphify hook install"), "ask"),
    ("orchestrator", *B("graphify extract . --code-only"), "ask"),
    # resource limits (3h): long-running / background commands
    ("frontend-dev", *B("npm test -- --watch"), "deny"),
    ("tester", *B("npx vitest --watch"), "deny"),
    ("frontend-dev", *B("npm run dev"), "deny"),
    ("backend-dev", *B("nohup python3 app.py"), "deny"),
    ("backend-dev", *B("python3 app.py &"), "deny"),
    ("backend-dev", *B("python3 app.py && echo done"), "allow"),
    ("backend-dev", *B("pytest -q 2>&1 | tail -5"), "allow"),
    ("backend-dev", *B("git commit -m 'note: do not use --watch'"), "allow"),
    ("tester", "Bash", {"command": "pytest -q", "run_in_background": True}, "deny"),
    # unknown agent / plain session: never interfered with
    ("", *B("git push --force"), "allow"),
    ("general-purpose", *W("api/users.py"), "allow"),
    ("plugin:frontend-dev", *W("api/users.py"), "deny"),
]


def resource_tests():
    """Worker slots (Agent dispatch) and the heavy-command lock. Returns (failures, count)."""
    bad = n = 0

    def check(name, got, want):
        nonlocal bad, n
        n += 1
        if got != want:
            bad += 1
            print("FAIL resource %s want=%s got=%s" % (name, want, got))

    def agent(project, event, tid, **extra):
        env = dict(os.environ, CLAUDE_PROJECT_DIR=project)
        payload = {"agent_type": "orchestrator", "tool_name": "Agent", "hook_event_name": event,
                   "tool_use_id": tid, "tool_input": dict({"subagent_type": "backend-dev"}, **extra), "cwd": project}
        p = subprocess.run([sys.executable, GUARD], input=json.dumps(payload), capture_output=True, text=True, env=env)
        return "deny" if p.returncode == 2 else "allow"

    with tempfile.TemporaryDirectory() as tmp:
        project = os.path.realpath(tmp)
        os.makedirs(os.path.join(project, ".claude"))
        scope_path = os.path.join(project, ".claude", "scope.json")
        with open(scope_path, "w") as f:
            json.dump(SCOPE, f)
        check("first worker", agent(project, "PreToolUse", "t1"), "allow")
        check("second worker while first runs", agent(project, "PreToolUse", "t2"), "deny")
        check("release first", agent(project, "PostToolUse", "t1"), "allow")
        check("second worker after release", agent(project, "PreToolUse", "t2"), "allow")
        check("background dispatch", agent(project, "PreToolUse", "t3", run_in_background=True), "deny")
        agent(project, "PostToolUse", "t2")
        with open(scope_path, "w") as f:
            json.dump(dict(SCOPE, max_parallel_workers=2), f)
        check("limit 2: first", agent(project, "PreToolUse", "a1"), "allow")
        check("limit 2: second", agent(project, "PreToolUse", "a2"), "allow")
        check("limit 2: third", agent(project, "PreToolUse", "a3"), "deny")
        os.environ["MEM_GATE"] = "/nonexistent"  # results must not depend on this machine's memory
        # heavy-command lock: a real process whose command line looks like a test runner
        with open(scope_path, "w") as f:
            json.dump(dict(SCOPE, heavy_command_lock=True), f)
        fake = os.path.join(project, "jest")
        with open(fake, "w") as f:
            f.write("sleep 60\n")
        check("lock free: test runs", run(project, "tester", *B("npm test")), "allow")
        runner = subprocess.Popen(["sh", fake])
        try:
            time.sleep(0.3)
            check("lock held: second test denied", run(project, "tester", *B("npm test")), "deny")
            check("lock held: lint denied", run(project, "frontend-dev", *B("npm run lint")), "deny")
            check("lock held: non-heavy allowed", run(project, "frontend-dev", *B("git status")), "allow")
            check("lock held, no mem-gate: gated command denied",
                  run(project, "tester", *B("~/bin/mem-gate 600 -- npm test")), "deny")
            # with mem-gate: its --probe decides, and a gated command waits by itself
            gate = os.path.join(project, "mem-gate")
            os.environ["MEM_GATE"] = gate
            for code, cmd, want in [(0, "npm test", "allow"), (1, "npm test", "deny"),
                                    (1, "~/bin/mem-gate 600 -- npm test", "allow"),
                                    (1, "npm test -- mem-gate", "deny")]:
                with open(gate, "w") as f:
                    f.write("#!/bin/sh\nexit %d\n" % code)
                os.chmod(gate, 0o755)
                check("lock held, probe exit %d: %s" % (code, cmd), run(project, "tester", *B(cmd)), want)
            os.environ["MEM_GATE"] = "/nonexistent"
        finally:
            runner.kill()
            runner.wait()
        with open(scope_path, "w") as f:
            json.dump(dict(SCOPE, heavy_command_lock=False), f)
        runner = subprocess.Popen(["sh", fake])
        try:
            time.sleep(0.3)
            check("lock disabled", run(project, "tester", *B("npm test")), "allow")
        finally:
            runner.kill()
            runner.wait()
    return bad, n


def branch_tests():
    """blackboard_dir with {branch}: every branch (worktree) gets its own board."""
    bad = n = 0

    def check(name, got, want):
        nonlocal bad, n
        n += 1
        if got != want:
            bad += 1
            print("FAIL branch %s: want=%r got=%r" % (name, want, got))

    def hook(project, event, role):
        env = dict(os.environ, CLAUDE_PROJECT_DIR=project)
        payload = {"hook_event_name": event, "agent_type": role, "cwd": project}
        p = subprocess.run([sys.executable, GUARD], input=json.dumps(payload), capture_output=True, text=True, env=env)
        return json.loads(p.stdout)["hookSpecificOutput"]["additionalContext"] if p.stdout.strip() else ""

    with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as team:
        project, team = os.path.realpath(tmp), os.path.realpath(team)
        subprocess.run(["git", "init", "-q", "-b", "feature/form-validation", project], check=True)
        os.makedirs(os.path.join(project, ".claude"))
        root = os.path.join(team, "blackboard")
        with open(os.path.join(project, ".claude", "scope.json"), "w") as f:
            json.dump(dict(SCOPE, blackboard_dir=root + "/{branch}"), f)
        mine, other = root + "/feature-form-validation", root + "/fix-plane-backlog"
        for role, tool, tin, want in [
            ("orchestrator", *W(mine + "/BOARD.md"), "allow"),
            ("orchestrator", *W(mine + "/archive/2026-12-20-x/BOARD.md"), "allow"),
            ("backend-dev", *W(mine + "/tasks/T-01.md"), "allow"),
            ("backend-dev", *W(mine + "/BOARD.md"), "deny"),
            ("orchestrator", *W(other + "/BOARD.md"), "deny"),
            ("backend-dev", *W(other + "/tasks/T-01.md"), "deny"),
            ("orchestrator", *W(root + "/BOARD.md"), "deny"),
            ("orchestrator", *W(root + "/BOARD.template.md"), "ask"),
            ("tester", *W(root + "/TASK.template.md"), "deny"),
            ("reviewer", *B("echo x >> " + mine + "/tasks/T-01.md"), "allow"),
            ("reviewer", *B("echo x >> " + other + "/tasks/T-01.md"), "deny"),
        ]:
            check("%s %s" % (role, tin.get("file_path") or tin.get("command")), run(project, role, tool, tin), want)
        ctx = hook(project, "SubagentStart", "backend-dev")
        check("SubagentStart names this branch's board", mine in ctx and root in ctx, True)
        check("SessionStart works without agent_type", mine in hook(project, "SessionStart", ""), True)
        p = subprocess.run([sys.executable, GUARD, "--board"], capture_output=True, text=True,
                           env=dict(os.environ, CLAUDE_PROJECT_DIR=project))
        check("--board prints this branch's board", p.stdout.strip(), mine)
        # another worktree of the same repo on another branch gets the other board
        wt = os.path.join(tmp, "wt")
        subprocess.run(["git", "-C", project, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q",
                        "--allow-empty", "-m", "init"], check=True)
        subprocess.run(["git", "-C", project, "worktree", "add", "-q", "-b", "fix/plane-backlog", wt], check=True)
        os.makedirs(os.path.join(wt, ".claude"), exist_ok=True)
        with open(os.path.join(wt, ".claude", "scope.json"), "w") as f:
            json.dump(dict(SCOPE, blackboard_dir=root + "/{branch}"), f)
        check("worktree writes its own board", run(wt, "orchestrator", *W(root + "/fix-plane-backlog/BOARD.md")), "allow")
        check("worktree cannot write the first branch's board", run(wt, "orchestrator", *W(mine + "/BOARD.md")), "deny")
        # plain board (no token): no context for plain sessions, unchanged paths
        with open(os.path.join(project, ".claude", "scope.json"), "w") as f:
            json.dump(SCOPE, f)
        check("no token, plain session: no context", hook(project, "SessionStart", ""), "")
        check("no token, role gets .blackboard", os.path.join(project, ".blackboard") in hook(project, "SubagentStart", "tester"), True)
    return bad, n


def user_tests():
    """User install: nothing in the repo; registry + one board per worktree; main thread = Orchestrator once BOARD.md exists."""
    bad = n = 0

    def check(name, got, want):
        nonlocal bad, n
        n += 1
        if got != want:
            bad += 1
            print("FAIL user %s: want=%r got=%r" % (name, want, got))

    with tempfile.TemporaryDirectory() as home, tempfile.TemporaryDirectory() as tmp:
        home, tmp = os.path.realpath(home), os.path.realpath(tmp)
        env0 = dict(os.environ, HOME=home)

        def call(project, payload, *args):
            env = dict(env0, CLAUDE_PROJECT_DIR=project)
            payload = dict({"cwd": project}, **payload)
            return subprocess.run([sys.executable, GUARD] + list(args), input=json.dumps(payload),
                                  capture_output=True, text=True, env=env)

        def tool(project, role, name, tin, event="PreToolUse"):
            p = call(project, {"agent_type": role, "tool_name": name, "tool_input": tin, "hook_event_name": event,
                               "tool_use_id": "t-" + name})
            if p.returncode == 2:
                return "deny"
            return json.loads(p.stdout)["hookSpecificOutput"]["permissionDecision"] if p.stdout.strip() else "allow"

        def ctx(project, event, role=""):
            p = call(project, {"agent_type": role, "hook_event_name": event})
            return json.loads(p.stdout)["hookSpecificOutput"]["additionalContext"] if p.stdout.strip() else ""

        def cli(project, *args):
            p = subprocess.run([sys.executable, GUARD] + list(args), capture_output=True, text=True,
                               env=dict(env0, CLAUDE_PROJECT_DIR=project))
            return p.returncode, p.stdout.strip()

        g = ["git", "-c", "user.name=t", "-c", "user.email=t@t"]
        repo, wt1, wt2 = os.path.join(tmp, "repo"), os.path.join(tmp, "repo-a"), os.path.join(tmp, "t3", "feature-b-1f2e")
        subprocess.run(["git", "init", "-q", "-b", "main", repo], check=True)
        subprocess.run(g + ["-C", repo, "commit", "-q", "--allow-empty", "-m", "init"], check=True)
        subprocess.run(["git", "-C", repo, "worktree", "add", "-q", "-b", "fix/a", wt1], check=True)
        subprocess.run(["git", "-C", repo, "worktree", "add", "-q", "-b", "feature/b", wt2], check=True)
        team = os.path.join(tmp, "_team")
        os.makedirs(os.path.join(team, "blackboard"))
        os.makedirs(os.path.join(home, ".claude", "team"))
        with open(os.path.join(home, ".claude", "team", "projects.json"), "w") as f:
            json.dump({os.path.realpath(os.path.join(repo, ".git")): team}, f)
        with open(os.path.join(team, "scope.json"), "w") as f:
            json.dump(SCOPE, f)
        bb1, bb2 = os.path.join(team, "blackboard", "repo-a"), os.path.join(team, "blackboard", "feature-b-1f2e")
        app = {"file_path": os.path.join(wt1, "api", "x.py"), "content": "x"}

        check("no board: main thread is a plain session", tool(wt1, "", "Write", app), "allow")
        check("no board: context says plain", "plain session" in ctx(wt1, "SessionStart"), True)
        check("nothing written into the repo", os.path.exists(os.path.join(wt1, ".claude")), False)
        os.makedirs(bb1)
        open(os.path.join(bb1, "BOARD.md"), "w").write("# board\n")
        check("board: main thread may not write app code", tool(wt1, "", "Write", app), "deny")
        check("board: main thread writes its board",
              tool(wt1, "", "Write", {"file_path": bb1 + "/tasks/T-01.md", "content": "x"}), "allow")
        check("board: main thread keeps its memory",
              tool(wt1, "", "Write", {"file_path": home + "/.claude/projects/p/memory/m.md", "content": "x"}), "allow")
        check("board: context names the Orchestrator", "Orchestrator" in ctx(wt1, "SessionStart") and bb1 in ctx(wt1, "SessionStart"), True)
        check("board: dispatch general-purpose denied", tool(wt1, "", "Agent", {"subagent_type": "general-purpose"}), "deny")
        check("board: dispatch backend-dev allowed", tool(wt1, "", "Agent", {"subagent_type": "backend-dev"}), "allow")
        tool(wt1, "", "Agent", {"subagent_type": "backend-dev"}, event="PostToolUse")
        check("T3 delegate denied", tool(wt1, "", "mcp__t3-code__delegate_task", {}), "deny")
        check("T3 PR merge denied", tool(wt1, "backend-dev", "mcp__t3-code__pull_request_merge", {}), "deny")
        check("T3 PR create asks", tool(wt1, "", "mcp__t3-code__pull_request_create", {}), "ask")
        check("worker writes its task file", tool(wt1, "backend-dev", "Write", {"file_path": bb1 + "/tasks/T-01.md", "content": "x"}), "allow")
        check("worker writes in scope", tool(wt1, "backend-dev", "Write", app), "allow")
        check("worker cannot write another worktree's board",
              tool(wt1, "backend-dev", "Write", {"file_path": bb2 + "/tasks/T-01.md", "content": "x"}), "deny")
        check("subagent context names the board", bb1 in ctx(wt1, "SubagentStart", "tester"), True)
        check("other worktree has its own (empty) board: plain",
              tool(wt2, "", "Write", {"file_path": os.path.join(wt2, "api", "y.py"), "content": "x"}), "allow")
        check("--board", cli(wt2, "--board"), (0, bb2))
        check("--name-board", cli(wt2, "--name-board", "plane"), (0, os.path.join(team, "blackboard", "plane")))
        check("name in use by a live worktree", cli(wt1, "--name-board", "plane")[0] != 0, True)
        check("bad name", cli(wt1, "--name-board", "../x")[0] != 0, True)
        subprocess.run(["git", "-C", repo, "worktree", "remove", "--force", wt2], check=True)
        check("name of a removed worktree can be taken over", cli(wt1, "--name-board", "plane"), (0, os.path.join(team, "blackboard", "plane")))
        check("renamed board has no BOARD.md: plain again", tool(wt1, "", "Write", app), "allow")
        # /worktree-baru-with-board: the board is mandatory, also when the launcher left the board step out of the prompt
        wt3 = os.path.join(tmp, "t3", "feature-c-9a8b")
        subprocess.run(["git", "-C", repo, "worktree", "add", "-q", "-b", "feature/c", wt3], check=True)
        src, bb3 = os.path.join(wt3, "api", "x.py"), os.path.join(team, "blackboard", "c-board")
        tpl = os.path.join(team, "blackboard", "BOARD.template.md")

        def prompt(project, text):
            p = call(project, {"hook_event_name": "UserPromptSubmit", "prompt": text})
            return p.returncode, "mandatory" in p.stdout

        def bash(cmd):
            return tool(wt3, "", "Bash", {"command": cmd})

        opening = "[T3 Code: sent by an agent]\n\nWorktree baru + board untuk feature/c. Kerjakan berurutan, berhenti kalau ada yang gagal:\n1. Cek"
        check("other prompt: no mark", prompt(wt3, "buat worktree baru untuk feature/c ya"), (0, False))
        check("other prompt: still plain", tool(wt3, "", "Write", {"file_path": src, "content": "x"}), "allow")
        check("/worktree-baru without board: no mark", prompt(wt3, opening.replace(" + board", "")), (0, False))
        check("/worktree-baru without board: still plain", tool(wt3, "", "Write", {"file_path": src, "content": "x"}), "allow")
        check("opening prompt marks the worktree", prompt(wt3, opening), (0, True))
        check("opening prompt in an unregistered repo", prompt(tmp, opening), (0, False))
        check("context says mandatory", "mandatory" in ctx(wt3, "SessionStart") and "plain session" not in ctx(wt3, "SessionStart"), True)
        check("other worktree is not affected", tool(wt1, "", "Write", app), "allow")
        check("pending: Write code", tool(wt3, "", "Write", {"file_path": src, "content": "x"}), "deny")
        check("pending: worker dispatch", tool(wt3, "", "Agent", {"subagent_type": "backend-dev"}), "deny")
        check("pending: T3 delegate", tool(wt3, "", "mcp__t3-code__delegate_task", {}), "deny")
        check("pending: Write the mark", tool(wt3, "", "Write", {"file_path": team + "/board-required/x", "content": ""}), "deny")
        for cmd in ("echo x > api/x.py", "cat > api/x.py <<'E'\nit's\nE", "sed -i '' s/a/b/ api/x.py", "cd api && touch x.py",
                    "cp /tmp/x api/x.py 2>/dev/null", "F=%s; echo x >> $F" % src, 'echo x > "$UNKNOWN/x.py"', "python3 - <<'E'\nopen('x','w')\nE",
                    "python3 /tmp/edit.py", "ls\ncp a api/b", "(cd api; tee x.py < /tmp/x)", "pnpm run format", "npx prettier -w .",
                    "git -C %s commit -m x" % wt3, "git checkout -b y", "find . -name x -delete", "ls | xargs sed -i s/a/b/",
                    "rm %s/board-required/*" % team, "cp %s %s/BOARD.md" % (tpl, bb1), "diff <(cp a api/b) c"):
            check("pending denies: " + cmd, bash(cmd), "deny")
        for cmd in ("git status && git log --oneline -3", "cat api/x.py | head -5 2>&1", "grep -rn 'a > b' . 2>/dev/null",
                    "~/bin/mem-gate 600 -- pnpm install --frozen-lockfile", "perl -e 'alarm shift; exec @ARGV' 60 pnpm install",
                    "python3 %s --board" % GUARD, "node --version", "pnpm install --frozen-lockfile > /dev/null 2>&1; echo $?",
                    "python3 %s --name-board c-board && mkdir -p %s/tasks && cp %s %s/BOARD.md" % (GUARD, bb3, tpl, bb3),
                    "B=%s/blackboard/feature-c-9a8b; mkdir -p $B/tasks; cat > \"$B/BOARD.md\" <<'E'\n# it's a board\nE" % team):
            check("pending allows: " + cmd, bash(cmd), "allow")
        check("name the board", cli(wt3, "--name-board", "c-board"), (0, bb3))
        check("pending: Write BOARD.md", tool(wt3, "", "Write", {"file_path": bb3 + "/BOARD.md", "content": "x"}), "allow")
        os.makedirs(bb3)
        open(os.path.join(bb3, "BOARD.md"), "w").close()
        check("board exists: worker dispatch", tool(wt3, "", "Agent", {"subagent_type": "backend-dev"}), "allow")
        check("board exists: Orchestrator writes no code", tool(wt3, "", "Write", {"file_path": src, "content": "x"}), "deny")
        check("board exists: context names the Orchestrator", "so this session is the team's Orchestrator" in ctx(wt3, "SessionStart"), True)
        check("board exists: worker writes in scope", tool(wt3, "backend-dev", "Write", {"file_path": src, "content": "x"}), "allow")
        os.rename(os.path.join(bb3, "BOARD.md"), os.path.join(bb3, "old.md"))
        check("goal archived: plain again", tool(wt3, "", "Write", {"file_path": src, "content": "x"}), "allow")
        check("unregistered repo is never touched",
              tool(tmp, "", "Write", {"file_path": os.path.join(tmp, "z.py"), "content": "x"}), "allow")
    return bad, n


def main():
    bad = 0
    with tempfile.TemporaryDirectory() as tmp:
        project = os.path.realpath(tmp)
        os.makedirs(os.path.join(project, ".claude"))
        with open(os.path.join(project, ".claude", "scope.json"), "w") as f:
            json.dump(SCOPE, f)
        for role, tool, tin, want in CASES:
            got = run(project, role, tool, tin)
            if got != want:
                bad += 1
                print("FAIL %-14s %-5s want=%-5s got=%-5s %s" % (role, tool, want, got, json.dumps(tin)[:90]))
        # unconfigured scope.json must fail closed for workers
        with open(os.path.join(project, ".claude", "scope.json"), "w") as f:
            json.dump({"frontend_dirs": ["[FRONTEND_DIR]"]}, f)
        got = run(project, "frontend-dev", *W("web/src/App.tsx"))
        if got != "deny":
            bad += 1
            print("FAIL placeholder scope should deny, got", got)
        # blackboard kept outside the repo (scope.blackboard_dir)
        with tempfile.TemporaryDirectory() as team:
            team = os.path.realpath(team)
            bb = os.path.join(team, "blackboard")
            with open(os.path.join(project, ".claude", "scope.json"), "w") as f:
                json.dump(dict(SCOPE, blackboard_dir=bb), f)
            ext = [
                ("orchestrator", *W(bb + "/BOARD.md"), "allow"),
                ("orchestrator", *W(bb + "/tasks/T-01.md"), "allow"),
                ("orchestrator", *W(bb + "/BOARD.template.md"), "ask"),
                ("backend-dev", *W(bb + "/tasks/T-01.md"), "allow"),
                ("reviewer", *W(bb + "/tasks/T-01.md"), "allow"),
                ("backend-dev", *W(bb + "/BOARD.md"), "deny"),
                ("frontend-dev", *W(bb + "/archive/old.md"), "deny"),
                ("backend-dev", *W(team + "/elsewhere.md"), "deny"),
                ("reviewer", *B("echo x >> " + bb + "/tasks/T-01.md"), "allow"),
                ("reviewer", *B("echo x > " + bb + "/BOARD.md"), "deny"),
                ("orchestrator", *W("api/users.py"), "deny"),
            ]
            for role, tool, tin, want in ext:
                got = run(project, role, tool, tin)
                if got != want:
                    bad += 1
                    print("FAIL ext %-14s %-5s want=%-5s got=%-5s %s" % (role, tool, want, got, json.dumps(tin)[:90]))
            nxt = len(ext)
    nres = resource_tests()
    nbr = branch_tests()
    nus = user_tests()
    bad += nres[0] + nbr[0] + nus[0]
    total = len(CASES) + 1 + nxt + nres[1] + nbr[1] + nus[1]
    print("%d/%d passed" % (total - bad, total))
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
