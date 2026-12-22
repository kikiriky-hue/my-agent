#!/usr/bin/env python3
"""PreToolUse guard that enforces AGENTS.md (section 3f) for the five roles.

Reads the hook JSON on stdin and acts only when `agent_type` is one of ROLES, so plain
Claude Code sessions are not affected.
  exit 0, no output : no decision (normal permission flow)
  exit 0, JSON      : ask the human
  exit 2, stderr    : deny; the message goes back to the agent
Bash checks are best-effort hardening, not a sandbox.

Resource limits (AGENTS.md 3h), keys in .claude/scope.json:
  max_parallel_workers (default 1)   Agent dispatches allowed at once; extra ones are denied
  heavy_command_lock   (default true) while a build/test/typecheck runs, another one is denied, unless
                       ~/bin/mem-gate is installed and says there is memory for it (MAX_HEAVY_JOBS);
                       a command that already runs through mem-gate waits for its own slot and is allowed
Background Agent/Bash calls, watch mode, dev servers, nohup and trailing & are always denied.

Board per branch: a {branch} token in blackboard_dir (e.g. DIR/blackboard/{branch}) gives every
branch, and so every worktree, its own board. Templates stay in the part before the token. Writes
into another branch's board are denied. On SessionStart / SubagentStart the board path is added to
the agent's context; `python3 guard.py --board` prints it.

Board required (user install): a prompt that opens with the /worktree-baru-with-board line (REQUIRE_BOARD) marks the
worktree in DIR/board-required/. Until its board has a BOARD.md, the main thread may only read, install
dependencies and create the board. The mark goes away once BOARD.md exists; only the human removes it earlier.
"""
import fnmatch
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import time

ROLES = {"orchestrator", "frontend-dev", "backend-dev", "reviewer", "tester"}
STOP = " Do not retry or work around it. Write the request to `## Open Questions` or `## Approvals Needed` in your task file and stop."
PROTECTED = {"AGENTS.md", "CLAUDE.md", ".gitignore"}
MANIFESTS = {
    "package.json", "package-lock.json", "yarn.lock", "pnpm-lock.yaml", "bun.lockb",
    "requirements.txt", "requirements-dev.txt", "pyproject.toml", "poetry.lock", "uv.lock",
    "Pipfile", "Pipfile.lock", "go.mod", "go.sum", "Cargo.toml", "Cargo.lock",
    "composer.json", "composer.lock", "Gemfile", "Gemfile.lock",
}
INFRA_GLOBS = [".github/*", ".gitlab-ci.yml", "Jenkinsfile", "Dockerfile*", "docker-compose*",
               ".env*", "*.tf", "k8s/*", "helm/*", "terraform/*"]
MEM_GATE = os.environ.get("MEM_GATE") or os.path.expanduser("~/bin/mem-gate")  # optional, per machine
SLOT_TTL = 1800  # seconds; a slot older than this is treated as left over from a crash
HEAVY = [
    r"(?:^|[/\s])(?:jest|vitest|pytest|mocha|playwright|cypress|tsc|webpack|rollup|turbo|nx|gradle|gradlew|mvn)(?:\s|$)",
    r"\b(?:npm|pnpm|yarn|bun)\s+(?:run\s+)?(?:build|test|lint|typecheck|e2e)\b",
    r"\b(?:next|vite|nuxt|astro)\s+build\b", r"\bgo\s+(?:test|build)\b", r"\bcargo\s+(?:build|test|check)\b",
    r"\bgraphify\s+update\b", r"\bpython3?\s+-m\s+(?:pytest|unittest|mypy)\b",
]
LONG_RUNNING = [
    r"\s--watch(?:All|man)?\b", r"\bnohup\b", r"(?<![&>])&\s*$", r"\bnodemon\b", r"\bnext\s+dev\b",
    r"\b(?:npm|pnpm|yarn|bun)\s+(?:run\s+)?(?:dev|start|serve|watch)\b",
]
DEFAULT_TEST_GLOBS = ["*.test.*", "*.spec.*", "test_*.py", "*_test.py", "*_test.go", "*/__tests__/*", "__tests__/*"]


def deny(role, why):
    sys.stderr.write("BLOCKED (%s): %s.%s\n" % (role, why, STOP))
    sys.exit(2)


def ask(why):
    json.dump({"hookSpecificOutput": {"hookEventName": "PreToolUse",
                                      "permissionDecision": "ask",
                                      "permissionDecisionReason": why}}, sys.stdout)
    sys.exit(0)


def blank_quotes(cmd):
    pattern = r"'[^']*'|" + '"(?:[^"\\\\]|\\\\.)*"'
    return re.sub(pattern, lambda m: " " * len(m.group(0)), cmd, flags=re.S)


def heavy_running():
    """True if a build/test/typecheck is already running. Looks at the first four words of each process."""
    try:
        out = subprocess.run(["ps", "-axo", "command="], capture_output=True, text=True, timeout=5).stdout
    except Exception:
        return False
    for line in out.splitlines():
        if "guard.py" in line:
            continue
        head = " ".join(line.split()[:4])
        if any(re.search(p, head) for p in HEAVY):
            return True
    return False


def room_for_heavy(plain):
    """True if one more heavy command may start next to the running one. No mem-gate on this machine: never."""
    if not os.access(MEM_GATE, os.X_OK):
        return False
    if re.search(r"(?:^|[/\s])mem-gate\s+(?:\d+\s+)?--\s", plain):
        return True  # mem-gate itself waits for the slot
    try:
        return subprocess.run([MEM_GATE, "--probe"], capture_output=True, timeout=15).returncode == 0
    except Exception:
        return False


def bash_check(role, cmd, tasks_dir=None, cwd=None, limits=None):
    plain = blank_quotes(cmd)
    limits = limits or {}

    def has(p):
        return re.search(p, plain, re.I | re.S)

    # attribution: scan the original text, quotes included
    if re.search(r"git\s+commit|gh\s+pr\s+|gh\s+api", cmd, re.I) and (
            re.search(r"co-authored-by\s*:", cmd, re.I)
            or re.search(r"generated with\s*\[?claude|\U0001F916\s*generated", cmd, re.I)):
        deny(role, "AI attribution (Co-Authored-By / 'Generated with') is not allowed in commits, PRs, or comments")

    if has(r"\bgit\s+reset\s+--hard") or has(r"\bgit\s+checkout\b[^|;&]*\s--\s") or has(r"\bgit\s+clean\b"):
        deny(role, "discarding work (git reset --hard / checkout -- / clean) is not allowed")
    if has(r"\bgit\s+add\b[^|;&]*(\s-A\b|\s--all\b|\s-u\b|\s\.(\s|$))"):
        deny(role, "stage by explicit path (git add <paths>), never git add -A / . / -u (3e)")
    if re.search(r"\bgit\s+add\b[^|;&]*\.blackboard", cmd):
        deny(role, ".blackboard/ is git-ignored and must never be staged (3e)")
    if has(r"\bgh\s+pr\s+merge\b"):
        deny(role, "merging a PR is the human's")
    if (has(r"\bgh\s+pr\s+review\b[^|;&]*(--approve|\s-a\b|--request-changes|\s-r\b)")
            or re.search(r"event\W{1,5}(APPROVE|REQUEST_CHANGES)", cmd, re.I)):
        deny(role, "approving or requesting changes on a PR is the human's; use COMMENT only (3c)")
    if role != "reviewer" and (has(r"\bgh\s+pr\s+(review|comment)\b")
                               or has(r"\bgh\s+api\b[^|;&]*pulls/[^\s]*/(reviews|comments)")):
        deny(role, "only the Reviewer posts PR reviews and comments (3c)")
    if has(r"search\.py[^|;&]*--force"):
        deny(role, "ui-ux-pro-max --force is never allowed")
    if has(r"\bgraphify\s+(update|watch|cluster-only|label)\b") and role != "orchestrator":
        deny(role, "only the Orchestrator refreshes the code graph (3g); run read-only graphify queries")

    if any(has(p) for p in LONG_RUNNING):
        deny(role, "watch mode, dev servers, nohup and background (&) commands are not allowed; run one-shot commands in the foreground (3h)")
    if limits.get("heavy_command_lock", True) and any(has(p) for p in HEAVY) and heavy_running() \
            and not room_for_heavy(plain):
        sys.stderr.write("BLOCKED (%s): another build/test/typecheck is already running on this machine and there is "
                         "no room for one more (3h). Do not start it now. Wait for it to finish (run `sleep 30` and retry), "
                         "or write it to `## Open Questions` and stop.\n" % role)
        sys.exit(2)

    if role == "reviewer":
        if (has(r"\bgit\s+(add|commit|apply|am|merge|cherry-pick|stash|switch|checkout|reset|restore|mv|pull)\b")
                or has(r"\b(sed|perl)\s+(-\w*i\b|--in-place)")
                or has(r"(?:^|[|;&(])\s*(?:sudo\s+)?(tee|mv|cp|touch|truncate|patch)\b")):
            deny(role, "the Reviewer is read-only (only its own task file may be written)")
        for target in re.findall(r"(?<![0-9&<>])>>?\s*(?![&>])([^\s;|&)]+)", plain):
            if target == "/dev/null":
                continue
            full = os.path.realpath(os.path.join(cwd or os.getcwd(), os.path.expanduser(target)))
            if not (tasks_dir and full.startswith(tasks_dir + os.sep)):
                deny(role, "the Reviewer may redirect output only into the blackboard tasks/ directory")

    if has(r"\bgit\s+push\b[^|;&]*(--force|--force-with-lease|\s-f\b|\s\+)"):
        ask("force-push rewrites remote history and needs your approval")
    if has(r"\bgit\s+(rebase|filter-branch)\b") or has(r"\bgit\s+commit\b[^|;&]*--amend"):
        ask("rebase / amend rewrites history and needs your approval")
    if has(r"\bgit\s+push\b") or has(r"\bgh\s+(pr|repo)\s+create\b"):
        ask("push / PR creation needs your approval (Hard Rules)")
    if has(r"(?:^|[\s;&|(])(rm|rmdir|unlink)\s") or has(r"\bgit\s+rm\b"):
        ask("deleting files needs your approval (Hard Rules)")
    deps = [r"\b(npm|pnpm|yarn|bun)\s+(add|remove|uninstall|upgrade|update|up)\b",
            r"\b(npm|pnpm|bun)\s+(install|i)\s+[^-\s]", r"\bpip3?\s+install\b",
            r"\buv\s+(add|remove|pip\s+install)\b", r"\bpoetry\s+(add|remove|update)\b",
            r"\bgo\s+get\b", r"\bcargo\s+(add|remove|update)\b", r"\bcomposer\s+(require|remove|update)\b"]
    if any(has(d) for d in deps):
        ask("adding or changing dependencies needs your approval (Hard Rules)")
    if has(r"\b(alembic\s+(upgrade|downgrade|revision)|prisma\s+migrate|knex\s+migrate|rails\s+db:(migrate|rollback)"
           r"|flyway\s+migrate|manage\.py\s+(migrate|makemigrations))\b"):
        ask("schema / migration commands need your approval (Hard Rules)")
    if has(r"\bgraphify\s+(install|uninstall|extract|add|clone|global|merge-graphs|hook)\b"
           r"|\bgraphify\s+\w+\s+(install|uninstall)\b"):
        ask("graphify install / hook / extract / add edit files or call an LLM and need your approval (3g)")
    if has(r"project_scaffolder\.py") or has(r"search\.py[^|;&]*--persist"):
        ask("scaffolding / --persist create files outside your scope and need your approval")


def rel_path(project, cwd, p):
    ap = p if os.path.isabs(p) else os.path.join(cwd or project, p)
    rel = os.path.relpath(os.path.realpath(ap), project)
    return None if rel == ".." or rel.startswith("../") else rel


REGISTRY = os.path.expanduser("~/.claude/team/projects.json")  # user install: {git common dir: team dir}
WORKERS = {"frontend-dev", "backend-dev", "reviewer", "tester"}
MCP_DENY = {  # tools that would get round a rule (3c, 3h, Hard Rules)
    "mcp__t3-code__pull_request_merge": "merging a PR is the human's",
    "mcp__t3-code__pull_request_review": "PR reviews are posted by the Reviewer with gh api as COMMENT only (3c)",
    "mcp__t3-code__delegate_task": "workers are dispatched one at a time with the Agent tool (3h), not as T3 delegates",
    "mcp__t3-code__t3_thread_launch": "no extra threads: one worker at a time through the Agent tool (3h)",
    "mcp__t3-code__create_threads": "no extra threads: one worker at a time through the Agent tool (3h)",
    "mcp__t3-code__t3_project_delete": "deleting a project needs the human",
    "mcp__claude-artifacts__delete_artifact": "deleting an artifact needs the human",
}
MCP_ASK = {"mcp__t3-code__pull_request_create": "opening a PR needs your approval (Hard Rules)",
           "mcp__t3-code__pull_request_update": "changing a PR needs your approval (Hard Rules)"}
_scope_cache = {}


shlex_quote = shlex.quote


def git(project, *args):
    try:
        r = subprocess.run(["git", "-C", project] + list(args), capture_output=True, text=True, timeout=5)
    except Exception:
        return ""
    return r.stdout.strip() if r.returncode == 0 else ""


def team_home(project):
    """(team dir, worktree root) when the repo is registered in ~/.claude/team/projects.json, else (None, None).
    Every worktree of a repo shares its git common dir, so all of them are found without files in the repo."""
    try:
        with open(REGISTRY) as f:
            reg = json.load(f)
    except Exception:
        return None, None
    if not reg:
        return None, None
    common = git(project, "rev-parse", "--path-format=absolute", "--git-common-dir")
    team = reg.get(os.path.realpath(common)) if common else None
    if not team:
        return None, None
    top = git(project, "rev-parse", "--show-toplevel") or project
    return os.path.realpath(os.path.expanduser(team)), os.path.realpath(top)


def load_boards(team):
    try:
        with open(os.path.join(team, "boards.json")) as f:
            return json.load(f)
    except Exception:
        return {}


def board_name(team, top):
    """A worktree's board: the name given with --name-board, else the worktree folder name."""
    return load_boards(team).get(top) or os.path.basename(top)


def load_scope(project):
    """.claude/scope.json in the repo (local install), else DIR/scope.json of the registered team dir."""
    if project in _scope_cache:
        return _scope_cache[project]
    scope = {}
    try:
        with open(os.path.join(project, ".claude", "scope.json")) as f:
            scope = json.load(f)
    except FileNotFoundError:
        team, top = team_home(project)
        if team:
            try:
                with open(os.path.join(team, "scope.json")) as f:
                    scope = json.load(f)
            except Exception:
                scope = {}
            scope["_team"], scope["_top"] = team, top
    except Exception:
        scope = {}
    _scope_cache[project] = scope
    return scope


def dirs(scope, key):
    return [d.strip().strip("/") for d in scope.get(key, []) if d and "[" not in d]


def under(rel, ds):
    return any(d in ("", ".") or rel == d or rel.startswith(d + "/") for d in ds)


def is_test(rel, scope):
    base = os.path.basename(rel)
    for g in scope.get("test_globs", DEFAULT_TEST_GLOBS):
        if fnmatch.fnmatch(rel if "/" in g else base, g):
            return True
    return False


def is_infra(rel):
    base = os.path.basename(rel)
    return any(fnmatch.fnmatch(rel, g) or fnmatch.fnmatch(base, g) for g in INFRA_GLOBS)


BRANCH_TOKEN = "{branch}"


def branch_slug(project):
    """Current git branch of the project as a folder name: feature/form-validation -> feature-form-validation."""
    try:
        r = subprocess.run(["git", "-C", project, "branch", "--show-current"], capture_output=True, text=True, timeout=5)
        name = r.stdout.strip()
    except Exception:
        name = ""
    return re.sub(r"[^A-Za-z0-9._-]+", "-", name).strip("-.") or "detached-head"


def board_setting(project, scope):
    d = scope.get("blackboard_dir") or ".blackboard"
    return os.path.join(project, os.path.expanduser(d))


def blackboard_dir(project, scope):
    """The board of this checkout. User install: DIR/blackboard/<board name of this worktree>.
    A {branch} token in blackboard_dir gives every branch its own board."""
    if scope.get("_team"):
        return os.path.realpath(os.path.join(scope["_team"], "blackboard", board_name(scope["_team"], scope["_top"])))
    d = board_setting(project, scope)
    if BRANCH_TOKEN in d:
        d = d.replace(BRANCH_TOKEN, branch_slug(project))
    return os.path.realpath(d)


def blackboard_root(project, scope):
    """Where the templates live: DIR/blackboard (user install), the part of blackboard_dir before {branch},
    or the board itself."""
    if scope.get("_team"):
        return os.path.realpath(os.path.join(scope["_team"], "blackboard"))
    d = board_setting(project, scope)
    if BRANCH_TOKEN in d:
        d = os.path.dirname(d.split(BRANCH_TOKEN, 1)[0] + "x")
    return os.path.realpath(d)


SPEC = os.path.expanduser("~/.claude/team/team.md")
ME = os.path.abspath(__file__)


def board_context(project, scope, role=None):
    bb, root = blackboard_dir(project, scope), blackboard_root(project, scope)
    if scope.get("_team"):
        name = os.path.basename(bb)
        where = ("Team board of this worktree: %s (board name `%s`; BOARD.md, tasks/, archive/). Templates "
                 "BOARD.template.md and TASK.template.md are in %s. Every worktree has its own board; boards of other "
                 "worktrees are read-only. Team spec: %s (read it first). `python3 %s --board` prints the board."
                 % (bb, name, root, SPEC, ME))
        if role and role != "orchestrator":
            return where
        if board_pending(project, scope):
            return where + " " + board_steps(project, scope)
        if os.path.exists(os.path.join(bb, "BOARD.md")):
            return (where + " This board has a BOARD.md, so this session is the team's Orchestrator: read the team spec "
                    "and the role brief %s, then continue from BOARD.md. The guard enforces the Orchestrator scope: "
                    "write only the board, dispatch only frontend-dev, backend-dev, reviewer and tester, one at a time."
                    % os.path.expanduser("~/.claude/agents/orchestrator.md"))
        return (where + " There is no BOARD.md yet, so this is a plain session. To start a team goal here: optionally name "
                "the board with `python3 %s --name-board <name>` (an existing name continues that board once its old "
                "worktree is gone), then copy the template to BOARD.md in the board folder. From then on sessions in "
                "this worktree run as the Orchestrator." % ME)
    if bb == root:
        return "Team blackboard: %s (BOARD.md, tasks/, archive/, templates)." % bb
    return ("Team blackboard for branch %s: %s (BOARD.md, tasks/, archive/). Templates BOARD.template.md and "
            "TASK.template.md are in %s. Each branch has its own board; boards of other branches are read-only. "
            "No BOARD.md there yet means this branch starts a new goal from the templates."
            % (branch_slug(project), bb, root))


REQUIRE_BOARD = re.compile(r"^Worktree baru \+ board untuk \S+ Kerjakan berurutan", re.M)
OPS = "();<>|&\n"
RUNNERS = r"(?:python[\d.]*|node|deno|bun|bunx|npx|tsx|ts-node|ruby|perl|php|osascript|bash|sh|zsh|eval|source|\.)$"
WRITERS = {"cp", "mv", "tee", "touch", "truncate", "patch", "install", "ln", "dd", "rsync", "mkdir", "ditto"}
GIT_WRITES = {"add", "commit", "apply", "am", "merge", "cherry-pick", "stash", "switch", "checkout", "reset", "restore",
              "mv", "rm", "pull", "rebase", "clean", "revert", "push"}


def required_mark(scope):
    return os.path.join(scope["_team"], "board-required", hashlib.sha1(scope["_top"].encode()).hexdigest()[:12])


def board_pending(project, scope):
    """True while a worktree that must use the board has no BOARD.md yet."""
    if not scope.get("_team") or not os.path.exists(required_mark(scope)):
        return False
    if not os.path.exists(os.path.join(blackboard_dir(project, scope), "BOARD.md")):
        return True
    try:
        os.remove(required_mark(scope))
    except OSError:
        pass
    return False


def board_steps(project, scope):
    return ("This worktree was started with /worktree-baru-with-board, so the team board is mandatory and does not exist yet. "
            "Next: (1) `python3 %s --name-board <name>`; (2) copy %s/BOARD.template.md to BOARD.md in the folder it "
            "prints and fill in the goal (no goal given: ask the user for it and stop); (3) read %s and "
            "~/.claude/agents/orchestrator.md and continue as the Orchestrator. Until then only reading, "
            "`pnpm install` and creating the board are allowed. Only the human can lift this."
            % (ME, blackboard_root(project, scope), SPEC))


def shell_segments(cmd):
    """The simple commands of a shell line as (words, redirect targets). Raises ValueError when it cannot be split."""
    cmd = re.sub(r"\\\n", " ", cmd)
    cmd = re.sub(r"<<-?[ \t]*(['\"]?)(\w+)\1([^\n]*)\n.*?(?:^[ \t]*\2[ \t]*$|\Z)", r"\3", cmd, flags=re.S | re.M)
    cmd = re.sub(r"^[ \t]*#.*$", "", cmd, flags=re.M)
    lex = shlex.shlex(cmd, posix=True, punctuation_chars=OPS)
    lex.whitespace, lex.whitespace_split, lex.commenters = " \t\r", True, ""
    out, words, targets, redirect = [], [], [], False
    for t in lex:
        if t and all(c in OPS for c in t):
            redirect = ">" in t and t[-1] in ">&|"
            if redirect:
                if words and words[-1].isdigit():
                    words.pop()
            elif "<" not in t or "(" in t:
                out.append((words, targets))
                words, targets = [], []
        elif redirect:
            redirect = False
            if not re.fullmatch(r"\d+|-", t):
                targets.append(t)
        else:
            words.append(t)
    return out + [(words, targets)]


def pending_check(project, data, scope):
    """Before BOARD.md exists: allow reading, installing dependencies and creating the board; deny the rest."""
    boards = [blackboard_dir(project, scope)]
    root, tool, ti = blackboard_root(project, scope), data.get("tool_name") or "", data.get("tool_input") or {}
    env = {"HOME": os.path.expanduser("~")}
    cwd = data.get("cwd") or project

    def stop(what):
        sys.stderr.write("BLOCKED (no board): %s. %s\n" % (what, board_steps(project, scope)))
        sys.exit(2)

    def expand(word):
        word = re.sub(r"\$(?:\{(\w+)\}|(\w+))", lambda m: env.get(m.group(1) or m.group(2), m.group(0)), word)
        return os.path.expanduser(word)

    def inside(path, folder):
        return path == folder or path.startswith(folder + os.sep)

    def check_target(word):
        path = expand(word)
        if path in ("/dev/null", "/dev/stderr", "/dev/stdout"):
            return
        if "$" in path or "`" in path:
            stop("cannot tell where %r points; write the absolute path" % word)
        path = os.path.realpath(os.path.join(cwd, path))
        if any(inside(path, b) for b in boards):
            return
        ok = [os.path.realpath(d) for d in (tempfile.gettempdir(), "/tmp", os.path.expanduser("~/.claude/projects"))]
        if inside(path, scope["_top"]) or inside(path, os.path.realpath(scope["_team"])) or not any(inside(path, d) for d in ok):
            stop("writing %s before the board exists" % path)

    if tool in ("Agent", "Task"):
        stop("dispatching an agent before the board exists")
    if tool in MCP_DENY:
        stop(MCP_DENY[tool])
    if tool in ("Edit", "Write", "MultiEdit", "NotebookEdit"):
        check_target(ti.get("file_path") or ti.get("notebook_path") or "")
    if tool != "Bash":
        return
    cmd = ti.get("command", "")
    if "board-required" in cmd:
        stop("the board requirement is lifted by the human only")
    try:
        segments = shell_segments(cmd)
    except ValueError:
        stop("this command cannot be parsed; split it into simple commands")
    for words, targets in segments:
        for t in targets:
            check_target(t)
        while words:  # leading assignments and wrappers
            m = re.fullmatch(r"(\w+)=(.*)", words[0], re.S)
            name = os.path.basename(words[0])
            if m:
                env[m.group(1)] = expand(m.group(2))
                words = words[1:]
            elif name in ("sudo", "command", "env", "time", "exec", "then", "do", "else", "if", "while", "!", "{"):
                words = words[1:]
            elif name == "mem-gate" and "--" in words:
                words = words[words.index("--") + 1:]
            elif name == "perl" and words[1:2] == ["-e"] and "exec @ARGV" in "".join(words[2:3]):
                words = words[4:]  # the deadline wrapper: perl -e 'alarm shift; exec @ARGV' <secs> <cmd>
            else:
                break
        if not words:
            continue
        name, args = os.path.basename(words[0]), words[1:]
        plain = [a for a in args if not a.startswith("-")]
        if name == "cd":
            cwd = os.path.join(cwd, expand(plain[0])) if plain else env["HOME"]
        elif re.match(RUNNERS, name):
            if args[:1] and os.path.realpath(os.path.join(cwd, expand(args[0]))) == os.path.realpath(ME):
                new = args[2] if args[1:2] == ["--name-board"] and len(args) > 2 else ""
                held = any(n == new and wt != scope["_top"] and os.path.isdir(wt) for wt, n in load_boards(scope["_team"]).items())
                if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", new) and not held:
                    boards.append(os.path.join(root, new))
            elif args not in (["--version"], ["-v"], ["-V"]):
                stop("running a script (%s) before the board exists" % name)
        elif name in ("tee", "touch", "mkdir", "truncate"):
            for a in plain:
                check_target(a)
        elif name == "dd":
            for a in args:
                if a.startswith("of="):
                    check_target(a[3:])
        elif name in WRITERS or name in ("sed", "gsed") and any(re.match(r"-[a-zA-Z]*i|--in-place", a) for a in args):
            check_target(plain[-1] if plain else ".")
        elif name in ("pnpm", "npm", "yarn"):
            if args and plain[:1] not in ([], ["install"], ["i"], ["ci"], ["list"], ["ls"], ["why"]):
                stop("%s %s before the board exists" % (name, plain[0]))
        elif name == "git":
            sub = next((a for i, a in enumerate(args) if not a.startswith("-") and args[i - 1:i] not in (["-C"], ["-c"])), "")
            if sub in GIT_WRITES:
                stop("git %s before the board exists" % sub)
        elif name == "find" and any(a in ("-delete", "-exec", "-execdir", "-ok", "-fprint") for a in args):
            stop("find with -exec / -delete before the board exists")
        elif name == "xargs" and any(a in WRITERS or a in ("rm", "sed") or re.match(RUNNERS, a) for a in args):
            stop("xargs with a writing command before the board exists")
    bash_check("orchestrator", cmd, None, cwd, scope)


def path_check(role, data):
    project = os.path.realpath(os.environ.get("CLAUDE_PROJECT_DIR") or data.get("cwd") or os.getcwd())
    ti = data.get("tool_input") or {}
    p = ti.get("file_path") or ti.get("notebook_path")
    if not p:
        return
    scope = load_scope(project)
    bb = blackboard_dir(project, scope)
    root = blackboard_root(project, scope)
    ap = os.path.realpath(p if os.path.isabs(p) else os.path.join(data.get("cwd") or project, p))
    if ap.startswith(root + os.sep):
        if ap.endswith(".template.md"):
            if role == "orchestrator":
                ask("editing a blackboard template changes every future goal")
            deny(role, "blackboard templates are edited by the Orchestrator with approval")
        if not ap.startswith(bb + os.sep):
            deny(role, "%s belongs to another branch's board; this branch's board is %s" % (ap, bb))
        brel = ap[len(bb) + 1:]
        if role == "orchestrator" or brel.startswith("tasks" + os.sep):
            return
        deny(role, "BOARD.md and archive/ are written by the Orchestrator only")
    rel = rel_path(project, data.get("cwd"), p)
    if rel is None and role == "orchestrator" and ap.startswith(os.path.realpath(os.path.expanduser("~/.claude/projects")) + os.sep):
        return  # the session's own memory
    if rel is None:
        deny(role, "%s is outside the project" % p)
    if rel.startswith(".claude/") or rel in PROTECTED:
        deny(role, "%s is spec/config; only the human edits it" % rel)
    if role == "orchestrator":
        deny(role, "the Orchestrator does not write application code; create a task for a worker")
    if role == "reviewer":
        deny(role, "the Reviewer is read-only; send findings to the Owner via the Fix Loop")

    test = is_test(rel, scope) or under(rel, dirs(scope, "test_dirs"))
    migr = under(rel, dirs(scope, "migration_dirs"))
    if role == "tester":
        if not test:
            deny(role, "the Tester edits only test files; application code goes back to the Owner")
    else:
        key = "frontend_dirs" if role == "frontend-dev" else "backend_dirs"
        ds = dirs(scope, key)
        if not ds:
            deny(role, "no %s configured in .claude/scope.json" % key)
        if test:
            deny(role, "test files belong to the Tester; ask via Open Questions")
        if role == "backend-dev" and migr:
            ask("writing into the migrations directory needs your approval")
        if not under(rel, ds):
            deny(role, "%s is outside your scope (%s)" % (rel, ", ".join(ds)))
    base = os.path.basename(rel)
    if migr:
        ask("writing into the migrations directory needs your approval")
    if base in MANIFESTS:
        ask("dependency manifests change dependencies and need your approval")
    if is_infra(rel):
        ask("CI / infra / env files need your approval")


def slot_dir(project):
    return os.path.join(tempfile.gettempdir(), "team-guard-" + hashlib.sha1(project.encode()).hexdigest()[:12])


def worker_start(role, data, project, scope):
    """Take a slot for one Agent dispatch, or deny when max_parallel_workers are already running."""
    if (data.get("tool_input") or {}).get("run_in_background"):
        deny(role, "workers run in the foreground, one at a time; background dispatch is not allowed (3h)")
    kind = str((data.get("tool_input") or {}).get("subagent_type") or "").lower()
    if role == "orchestrator" and kind.split(":")[-1].split("/")[-1] not in WORKERS:
        deny(role, "the Orchestrator dispatches only frontend-dev, backend-dev, reviewer and tester (got %r)" % kind)
    try:
        limit = max(1, int(scope.get("max_parallel_workers", 1)))
    except (TypeError, ValueError):
        limit = 1
    d = slot_dir(project)
    os.makedirs(d, exist_ok=True)
    me = str(data.get("tool_use_id") or "%s-%s" % (os.getpid(), time.time()))
    for i in range(limit):
        path = os.path.join(d, "slot-%d" % i)
        for _ in range(2):
            try:
                fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                try:
                    if time.time() - os.path.getmtime(path) > SLOT_TTL:
                        os.remove(path)
                        continue
                except OSError:
                    continue
                break
            with os.fdopen(fd, "w") as f:
                f.write(me)
            return
    sys.stderr.write("BLOCKED (%s): %d worker(s) already running; max_parallel_workers is %d (3h). "
                     "Dispatch one worker per turn and wait for its result before the next.\n" % (role, limit, limit))
    sys.exit(2)


def worker_done(project, data):
    d = slot_dir(project)
    me = str(data.get("tool_use_id") or "")
    try:
        names = sorted(os.listdir(d), key=lambda n: os.path.getmtime(os.path.join(d, n)))
    except OSError:
        return
    for n in names:
        path = os.path.join(d, n)
        try:
            if me and open(path).read() == me or not me:
                os.remove(path)
                return
        except OSError:
            pass


def name_board(project, name):
    """Give this worktree's board a name (DIR/boards.json). A name held by another live worktree is refused."""
    team, top = team_home(project)
    if not team:
        sys.exit("not a registered team repo (see ~/.claude/team/projects.json)")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", name) or name == "archive":
        sys.exit("board name: letters, digits, . _ - (not 'archive')")
    boards = load_boards(team)
    for wt, n in boards.items():
        if n == name and wt != top and os.path.isdir(wt):
            sys.exit("board %s is in use by the worktree %s; pick another name" % (name, wt))
    boards = {wt: n for wt, n in boards.items() if n != name}  # a dead worktree's claim moves here
    boards[top] = name
    tmp = os.path.join(team, ".boards.json.tmp")
    with open(tmp, "w") as f:
        json.dump(boards, f, indent=2, sort_keys=True)
        f.write("\n")
    os.replace(tmp, os.path.join(team, "boards.json"))


def main():
    if sys.argv[1:2] in (["--board"], ["--name-board"]):
        project = os.path.realpath(os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd())
        if sys.argv[1] == "--name-board":
            name_board(project, sys.argv[2] if len(sys.argv) > 2 else "")
        print(blackboard_dir(project, load_scope(project)))
        sys.exit(0)
    try:
        data = json.load(sys.stdin)
    except Exception:
        sys.exit(0)
    kind = (data.get("agent_type") or "").lower()
    role = next((r for r in ROLES if kind == r or kind.endswith(":" + r) or kind.endswith("/" + r)), None)
    project = os.path.realpath(os.environ.get("CLAUDE_PROJECT_DIR") or data.get("cwd") or os.getcwd())
    event = data.get("hook_event_name")
    if not kind and os.path.exists(REGISTRY):
        # main thread of a registered repo: the Orchestrator once this worktree's board has a BOARD.md
        scope = load_scope(project)
        if scope.get("_team") and os.path.exists(os.path.join(blackboard_dir(project, scope), "BOARD.md")):
            role = "orchestrator"
    if event in ("SessionStart", "SubagentStart"):
        # tell the agent which board belongs to this checkout
        scope = load_scope(project)
        envf = os.environ.get("CLAUDE_ENV_FILE")
        if event == "SessionStart" and scope.get("_team") and envf:
            graph = scope.get("graph_dir") or os.path.join(scope["_team"], "graphify-out")
            with open(envf, "a") as f:
                f.write("export GRAPHIFY_OUT=%s\n" % shlex_quote(graph))
        if role or scope.get("_team") or BRANCH_TOKEN in (scope.get("blackboard_dir") or ""):
            json.dump({"hookSpecificOutput": {"hookEventName": event,
                                              "additionalContext": board_context(project, scope, role)}}, sys.stdout)
        sys.exit(0)
    if event == "UserPromptSubmit":
        scope = load_scope(project)
        if scope.get("_team") and REQUIRE_BOARD.search(data.get("prompt") or ""):
            mark = required_mark(scope)
            os.makedirs(os.path.dirname(mark), exist_ok=True)
            with open(mark, "w") as f:
                f.write(scope["_top"] + "\n")
            if board_pending(project, scope):
                json.dump({"hookSpecificOutput": {"hookEventName": event,
                                                  "additionalContext": board_steps(project, scope)}}, sys.stdout)
        sys.exit(0)
    if event == "PreToolUse" and os.path.exists(REGISTRY) and board_pending(project, load_scope(project)):
        pending_check(project, data, load_scope(project))
        sys.exit(0)
    if role is None:
        sys.exit(0)
    tool = data.get("tool_name") or ""
    if tool in MCP_DENY:
        deny(role, MCP_DENY[tool])
    if tool in MCP_ASK:
        ask(MCP_ASK[tool])
    if tool in ("Agent", "Task"):
        if data.get("hook_event_name") == "PostToolUse":
            worker_done(project, data)
        else:
            worker_start(role, data, project, load_scope(project))
    elif tool == "Bash":
        scope = load_scope(project)
        ti = data.get("tool_input") or {}
        if ti.get("run_in_background"):
            deny(role, "background commands are not allowed; run one-shot commands in the foreground (3h)")
        tasks = os.path.join(blackboard_dir(project, scope), "tasks")
        bash_check(role, ti.get("command", ""), tasks, data.get("cwd"), scope)
    elif tool in ("Edit", "Write", "MultiEdit", "NotebookEdit"):
        path_check(role, data)
    sys.exit(0)


if __name__ == "__main__":
    main()
