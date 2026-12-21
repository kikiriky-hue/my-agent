#!/usr/bin/env python3
"""Install or update the orchestrator-worker team in another project.

    python3 install.py /path/to/project [--update] [--dry-run] [--base BRANCH] [--local [--team-dir DIR] | --uninstall]

Copies the team files that sit next to this script into the project. It never overwrites a
file you changed and never touches .claude/scope.json once that exists. A hash of every file
it installed is kept in .claude/team-install.json, so --update can tell your edits apart.
Exit code 1 means at least one CONFLICT needs a manual merge.

--local is for a project that already has its own AGENTS.md (a team repo). Nothing in git changes:
the spec goes to .claude/rules/team.md behind the project's own rules, the hook goes to
.claude/settings.local.json, no CLAUDE.md is made, and every file is hidden in .git/info/exclude.
--team-dir DIR (with --local) keeps the blackboard and the graphify output in DIR instead of the
repo: DIR/blackboard and DIR/graphify-out. The guard hook allows that blackboard, GRAPHIFY_OUT points
graphify there, and DIR is added to the permitted directories in .claude/settings.local.json.
Every branch (so every worktree) gets its own board, DIR/blackboard/<branch>, with the templates in
DIR/blackboard. --shared-board keeps the old single board DIR/blackboard for all branches.
--uninstall removes a --local install (files you edited, scope.json and the board are kept).

--user puts the team outside every repo: agents in ~/.claude/agents, guard + spec in ~/.claude/team,
hooks in ~/.claude/settings.json. Nothing is written into a repo or its worktrees.
    python3 install.py --user [--update]                          install or update the team for your user
    python3 install.py --user --register REPO --team-dir DIR      use the team in REPO (all its worktrees)
    python3 install.py --user --uninstall                         remove it (registry, scope and boards are kept)
REPO's scope is DIR/scope.json; every worktree gets its own board DIR/blackboard/<worktree folder>, which
`guard.py --name-board <name>` renames. A session whose board has a BOARD.md runs as the Orchestrator.
A worktree opened by /worktree-baru-with-board must have a BOARD.md before any code is written (the guard enforces it).
"""
import argparse
import hashlib
import json
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SHARED = [
    ".claude/agents/orchestrator.md", ".claude/agents/frontend-dev.md", ".claude/agents/backend-dev.md",
    ".claude/agents/reviewer.md", ".claude/agents/tester.md",
    ".claude/hooks/guard.py", ".claude/hooks/test_guard.py",
    ".blackboard/BOARD.template.md", ".blackboard/TASK.template.md",
]
RULES = ".claude/rules/team.md"
LOCAL_SETTINGS = ".claude/settings.local.json"
EXCLUDE = SHARED + [RULES, LOCAL_SETTINGS, ".claude/scope.json", ".claude/team-install.json", ".blackboard/", "graphify-out/"]
EXCLUDE_HEAD = "# orchestrator-worker team (local install)"
STATE = ".claude/team-install.json"
GITIGNORE = [".blackboard/BOARD.md", ".blackboard/tasks/", ".blackboard/archive/", "graphify-out/"]
MATCHER = "Edit|Write|MultiEdit|NotebookEdit|Bash|Agent|Task"
POST_MATCHER = "Agent|Task"
CONTEXT_EVENTS = ["SessionStart", "SubagentStart"]  # tell each agent which board is this branch's
HOOK_CMD = 'python3 "$CLAUDE_PROJECT_DIR/.claude/hooks/guard.py"'
SKILLS = ["senior-fullstack", "ui-ux-pro-max", "sql-optimizer", "refactor"]
CANDIDATES = {
    "frontend_dirs": ["web", "frontend", "client", "apps/web", "src/web"],
    "backend_dirs": ["api", "backend", "server", "apps/api", "src/api"],
    "test_dirs": ["tests", "test", "__tests__", "spec"],
    "migration_dirs": ["migrations", "db/migrations", "prisma/migrations", "alembic/versions", "database/migrations"],
}


def sha(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def read(rel):
    with open(os.path.join(HERE, rel)) as f:
        return f.read()


def board_dirs(team, shared=False):
    """(template folder, board folder as written in scope.json) for a team dir."""
    root = os.path.join(team, "blackboard")
    return root, root if shared else os.path.join(root, "{branch}")


def desired(local, team=None, shared=False):
    """{path in the project: file text}. --local keeps the spec out of AGENTS.md and CLAUDE.md.
    With a team dir the blackboard templates go there (absolute keys) and paths in the text follow."""
    root, bb = board_dirs(team, shared) if team else (None, None)
    gr = os.path.join(team, "graphify-out") if team else None

    def paths(text):
        if team:
            text = re.sub(r"\.blackboard/(\*|BOARD|TASK)\.template\.md", lambda m: "%s/%s.template.md" % (root, m.group(1)), text)
            text = text.replace(".blackboard/", bb + "/").replace("graphify-out/", gr + "/")
        return text

    out = {}
    for rel in SHARED:
        text = read(rel)
        key = rel
        if rel.startswith(".blackboard/"):
            key = os.path.join(root, rel[len(".blackboard/"):]) if team else rel
        elif local and rel.startswith(".claude/agents/"):
            text = text.replace("AGENTS.md (loaded through CLAUDE.md)", "`.claude/rules/team.md` (read it first, then the project's AGENTS.md files)")
            text = text.replace("(AGENTS.md 2b)", "(team.md 2b)").replace("from AGENTS.md 2b", "from team.md 2b")
            text = paths(text)
        out[key] = text
    if local:
        note = ""
        if team:
            note = ("6. **Blackboard and code graph live outside the repo** (`%s`). Every path in this file is absolute. "
                    "`GRAPHIFY_OUT` is set, so graphify commands need no `--graph` flag.\n" % team)
            if not shared:
                note += ("7. **One board per branch.** `{branch}` in a path below is the current git branch with every `/` "
                         "turned into `-` (`feature/form-validation` → `feature-form-validation`). Each worktree works only on "
                         "its own branch's board; the guard denies writes to another branch's board. The exact folder is given "
                         "at session start and printed by `python3 \"$CLAUDE_PROJECT_DIR/.claude/hooks/guard.py\" --board`. "
                         "No `BOARD.md` there yet → start a new goal from the templates in `%s`.\n" % root)
        pre = read("overlay/precedence.md")
        pre = pre.replace("\n---\n", note + "\n---\n", 1) if note else pre
        out[RULES] = paths(pre + read("AGENTS.md"))
    else:
        out["AGENTS.md"] = read("AGENTS.md")
    return out


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def run(*cmd):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True)
    except FileNotFoundError:
        return None
    return r


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("project", nargs="?")
    ap.add_argument("--update", action="store_true", help="overwrite managed files you have not changed")
    ap.add_argument("--dry-run", action="store_true", help="show what would happen, write nothing")
    ap.add_argument("--base", help="base branch (default: detected from origin, else main)")
    ap.add_argument("--local", action="store_true", help="install without touching tracked files (for repos with their own AGENTS.md)")
    ap.add_argument("--team-dir", help="with --local: keep blackboard + graphify-out in this directory, outside the repo")
    ap.add_argument("--shared-board", action="store_true", help="with --team-dir: one board for all branches instead of one per branch")
    ap.add_argument("--uninstall", action="store_true", help="remove a --local install")
    ap.add_argument("--user", action="store_true", help="install the team for your user, outside every repo")
    ap.add_argument("--register", help="with --user: a repo that uses the team (with --team-dir)")
    a = ap.parse_args()
    if a.user:
        return user_main(a)
    if not a.project:
        ap.error("the project path is required (or use --user)")
    proj = os.path.abspath(os.path.expanduser(a.project))
    if not os.path.isdir(proj):
        sys.exit("not a directory: " + proj)
    if os.path.realpath(proj) == os.path.realpath(HERE):
        sys.exit("the target is the team repo itself")
    if a.local and a.uninstall:
        sys.exit("use --uninstall alone")
    dry = a.dry_run

    def say(tag, text):
        print("%-9s %s" % (tag, text))

    def write(rel, data):
        if dry:
            return
        dst = os.path.join(proj, rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        with open(dst, "w") as f:
            f.write(data)
        if rel.endswith(".py"):
            os.chmod(dst, 0o755)

    state_path = os.path.join(proj, STATE)
    try:
        with open(state_path) as f:
            state = json.load(f)
    except Exception:
        state = {"files": {}}
    if a.uninstall:
        uninstall(proj, state, dry, say)
        return
    local = a.local or a.team_dir is not None or state.get("mode") == "local"
    team = os.path.abspath(os.path.expanduser(a.team_dir)) if a.team_dir else state.get("team_dir")
    if team and os.path.realpath(team).startswith(os.path.realpath(proj) + os.sep):
        sys.exit("--team-dir must be outside the project")
    if local:
        state["mode"] = "local"
        if team:
            state["team_dir"] = team
            if a.shared_board:
                state["shared_board"] = True
            elif a.team_dir:
                state.pop("shared_board", None)
        if not os.path.exists(os.path.join(proj, ".git")):
            sys.exit("--local needs a git repository (it hides the files in .git/info/exclude)")
    conflicts = 0

    shared = bool(state.get("shared_board"))
    want_files = desired(local, team, shared)
    for rel, text in want_files.items():
        dst = os.path.join(proj, rel)
        want = digest(text)
        if not os.path.exists(dst):
            write(rel, text)
            state["files"][rel] = want
            say("added", rel)
            continue
        cur = sha(dst)
        if cur == want:
            state["files"][rel] = want
            say("ok", rel)
        elif state["files"].get(rel) == cur:  # unchanged since we installed it
            if a.update:
                write(rel, text)
                state["files"][rel] = want
                say("updated", rel)
            else:
                say("outdated", rel + "  (run with --update)")
        else:
            conflicts += 1
            extra = "  The team files refer to AGENTS.md sections: append ours to yours." if rel == "AGENTS.md" else ""
            say("CONFLICT", "%s  exists and differs. Merge by hand.%s" % (rel, extra))

    for rel in sorted(set(state["files"]) - set(want_files)):
        dst = os.path.join(proj, rel)
        if os.path.exists(dst) and sha(dst) == state["files"][rel]:
            if not dry:
                os.remove(dst)
                try:
                    os.rmdir(os.path.dirname(dst))
                except OSError:
                    pass
            say("removed", "%s  (no longer managed)" % rel)
        elif os.path.exists(dst):
            say("kept", "%s  (no longer managed, you edited it)" % rel)
        if not dry:
            del state["files"][rel]

    if local:
        exclude_lines(proj, dry, say, team)
    else:
        # .gitignore: add the three blackboard lines
        gi = os.path.join(proj, ".gitignore")
        old = open(gi).read() if os.path.exists(gi) else ""
        missing = [l for l in GITIGNORE if l not in old.splitlines()]
        if missing:
            write(".gitignore", old + ("" if old.endswith("\n") or not old else "\n") + "\n".join(missing) + "\n")
            say("merged", ".gitignore (+%d lines)" % len(missing))
        else:
            say("ok", ".gitignore")

        # CLAUDE.md: import AGENTS.md
        cm = os.path.join(proj, "CLAUDE.md")
        old = open(cm).read() if os.path.exists(cm) else ""
        if "@AGENTS.md" not in [l.strip() for l in old.splitlines()]:
            write("CLAUDE.md", old + ("" if old.endswith("\n") or not old else "\n") + "@AGENTS.md\n")
            say("merged", "CLAUDE.md (+@AGENTS.md)")
        else:
            say("ok", "CLAUDE.md")

    # register the guard hook next to whatever hooks exist (settings.local.json when --local)
    srel = LOCAL_SETTINGS if local else ".claude/settings.json"
    sp = os.path.join(proj, srel)
    try:
        settings = json.load(open(sp)) if os.path.exists(sp) else {}
    except ValueError:
        settings = None
    if settings is None:
        conflicts += 1
        say("CONFLICT", srel + " is not valid JSON; add the guard hook by hand (see this repo's .claude/settings.json)")
    else:
        changed = False
        pre = settings.setdefault("hooks", {}).setdefault("PreToolUse", [])
        ours = [e for e in pre if any(h.get("command") == HOOK_CMD for h in e.get("hooks", []))]
        if ours and all(e.get("matcher") == MATCHER for e in ours):
            say("ok", srel)
        elif ours:
            for e in ours:
                e["matcher"] = MATCHER
            say("merged", srel + " (guard hook now also covers Agent dispatch)")
            changed = True
        else:
            pre.append({"matcher": MATCHER, "hooks": [{"type": "command", "command": HOOK_CMD}]})
            say("merged", srel + " (+guard hook)")
            changed = True
        post = settings["hooks"].setdefault("PostToolUse", [])
        if not any(h.get("command") == HOOK_CMD for e in post for h in e.get("hooks", [])):
            post.append({"matcher": POST_MATCHER, "hooks": [{"type": "command", "command": HOOK_CMD}]})
            say("merged", srel + " (+worker slot release hook)")
            changed = True
        for ev in CONTEXT_EVENTS:
            lst = settings["hooks"].setdefault(ev, [])
            if not any(h.get("command") == HOOK_CMD for e in lst for h in e.get("hooks", [])):
                lst.append({"hooks": [{"type": "command", "command": HOOK_CMD}]})
                say("merged", srel + " (+%s board hook)" % ev)
                changed = True
        if local and team:
            env = settings.setdefault("env", {})
            dirs_ = settings.setdefault("permissions", {}).setdefault("additionalDirectories", [])
            if env.get("GRAPHIFY_OUT") != os.path.join(team, "graphify-out") or team not in dirs_:
                env["GRAPHIFY_OUT"] = os.path.join(team, "graphify-out")
                if team not in dirs_:
                    dirs_.append(team)
                say("merged", srel + " (+GRAPHIFY_OUT, +additionalDirectories)")
                changed = True
        if changed:
            write(srel, json.dumps(settings, indent=2) + "\n")

    # .claude/scope.json: create once, never overwrite
    scp = os.path.join(proj, ".claude", "scope.json")
    if os.path.exists(scp):
        if team:
            scope = json.load(open(scp))
            root, bb = board_dirs(team, shared)
            if scope.get("blackboard_dir") != bb:
                was = scope.get("blackboard_dir")
                scope["blackboard_dir"] = bb
                scope["graph_dir"] = os.path.join(team, "graphify-out")
                write(".claude/scope.json", json.dumps(scope, indent=2) + "\n")
                say("merged", ".claude/scope.json (blackboard_dir=%s, graph_dir)" % bb)
                if was == root and bb != root and os.path.exists(os.path.join(root, "BOARD.md")):
                    say("NOTE", "%s/BOARD.md is the old shared board. Move it (and its tasks/) into "
                                "%s/<branch>/ for the branch it belongs to; the guard no longer lets agents write it." % (root, root))
            else:
                say("kept", ".claude/scope.json")
        else:
            say("kept", ".claude/scope.json")
    else:
        scope = json.loads(read(".claude/scope.json"))
        if team:
            scope["blackboard_dir"] = board_dirs(team, shared)[1]
            scope["graph_dir"] = os.path.join(team, "graphify-out")
        scope["base_branch"] = a.base or detect_base(proj)
        write(".claude/scope.json", json.dumps(scope, indent=2) + "\n")
        say("created", ".claude/scope.json (base_branch=%s)" % scope["base_branch"])

    if not dry:
        write(STATE, json.dumps(state, indent=2, sort_keys=True) + "\n")

    print("\nNext: fill .claude/scope.json (dirs + commands).")
    for key, names in CANDIDATES.items():
        found = [n for n in names if os.path.isdir(os.path.join(proj, n))]
        if found:
            print("  %-15s found: %s" % (key, ", ".join(found)))
    print("\nChecks:")
    preflight(proj, local)
    if dry:
        print("\n(dry run: nothing was written)")
    sys.exit(1 if conflicts else 0)


def exclude_path(proj):
    r = run("git", "-C", proj, "rev-parse", "--git-path", "info/exclude")
    p = r.stdout.strip()
    return p if os.path.isabs(p) else os.path.join(proj, p)


def exclude_lines(proj, dry, say, team=None):
    path = exclude_path(proj)
    old = open(path).read() if os.path.exists(path) else ""
    inside = {".blackboard/", "graphify-out/"}
    want = [l for l in EXCLUDE if not (team and l in inside)]
    have = old.splitlines()
    missing = [l for l in want if l not in have]
    stale = [l for l in have if team and l in inside]
    if not missing and not stale:
        say("ok", ".git/info/exclude")
        return
    if not dry:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        keep = [l for l in have if l not in stale]
        head = [] if EXCLUDE_HEAD in keep else [EXCLUDE_HEAD]
        with open(path, "w") as f:
            f.write("\n".join(keep + head + missing) + "\n")
    say("merged", ".git/info/exclude (+%d, -%d lines)" % (len(missing), len(stale)))


def uninstall(proj, state, dry, say):
    if state.get("mode") != "local":
        sys.exit("no --local install recorded in " + STATE)
    for rel, want in sorted(state["files"].items()):
        dst = os.path.join(proj, rel)
        if not os.path.exists(dst):
            continue
        if sha(dst) == want:
            if not dry:
                os.remove(dst)
            say("removed", rel)
        else:
            say("kept", rel + "  (you edited it)")
    sp = os.path.join(proj, LOCAL_SETTINGS)
    if os.path.exists(sp):
        settings = json.load(open(sp))
        before = json.dumps(settings, sort_keys=True)
        hooks = settings.get("hooks", {})
        pre = [e for e in hooks.get("PreToolUse", []) if not any(h.get("command") == HOOK_CMD for h in e.get("hooks", []))]
        if pre:
            hooks["PreToolUse"] = pre
        else:
            hooks.pop("PreToolUse", None)
        for ev in ["PostToolUse"] + CONTEXT_EVENTS:
            keep = [e for e in hooks.get(ev, []) if not any(h.get("command") == HOOK_CMD for h in e.get("hooks", []))]
            if keep:
                hooks[ev] = keep
            else:
                hooks.pop(ev, None)
        if not hooks:
            settings.pop("hooks", None)
        env = settings.get("env", {})
        env.pop("GRAPHIFY_OUT", None)
        if not env:
            settings.pop("env", None)
        perm = settings.get("permissions", {})
        ad = perm.get("additionalDirectories", [])
        if state.get("team_dir") in ad:
            ad.remove(state["team_dir"])
        if not ad:
            perm.pop("additionalDirectories", None)
        if not perm:
            settings.pop("permissions", None)
        if json.dumps(settings, sort_keys=True) != before:
            if not dry:
                if settings:
                    open(sp, "w").write(json.dumps(settings, indent=2) + "\n")
                else:
                    os.remove(sp)
            say("removed", "team settings from " + LOCAL_SETTINGS)
    path = exclude_path(proj)
    if os.path.exists(path):
        lines = open(path).read().splitlines()
        keep = [l for l in lines if l not in EXCLUDE and l != EXCLUDE_HEAD]
        if len(keep) != len(lines) and not dry:
            open(path, "w").write("\n".join(keep) + ("\n" if keep else ""))
        say("removed", ".git/info/exclude lines")
    if not dry:
        for rel in (STATE,):
            if os.path.exists(os.path.join(proj, rel)):
                os.remove(os.path.join(proj, rel))
    say("kept", ".claude/scope.json and the blackboard%s (yours; delete by hand if unwanted)" % (" in " + state["team_dir"] if state.get("team_dir") else ""))
    if dry:
        print("\n(dry run: nothing was removed)")


def detect_base(proj):
    r = run("git", "-C", proj, "symbolic-ref", "--short", "refs/remotes/origin/HEAD")
    if r and r.returncode == 0 and r.stdout.strip():
        return r.stdout.strip().split("/", 1)[-1]
    return "main"


def preflight(proj, local=False):
    def line(ok, text):
        print("  %s %s" % ("ok  " if ok else "WARN", text))

    line(True, "python3 %d.%d" % sys.version_info[:2])
    r = run("gh", "auth", "status")
    if r is None:
        line(False, "gh (GitHub CLI) not installed; the Reviewer cannot read or comment on PRs")
    else:
        accts = re.findall(r"account (\S+) \([^)]*\)\s*\n\s*- Active account: (true|false)", r.stdout + r.stderr)
        active = [n for n, on in accts if on == "true"]
        if active:
            others = [n for n, on in accts if on == "false"]
            line(True, "gh active account: %s%s. PR comments post as this account%s" % (
                active[0], "" if not others else " (also logged in: %s)" % ", ".join(others),
                "" if not others else "; switch with gh auth switch -u <account>"))
        else:
            line(False, "gh is not logged in (gh auth login)")
    for s in SKILLS:
        have = os.path.isdir(os.path.expanduser("~/.claude/skills/" + s))
        line(have, "skill %s %s" % (s, "installed" if have else "missing in ~/.claude/skills (will be skipped, noted in Open Questions)"))
    if os.path.exists(os.path.join(proj, ".git")):
        r = None if local else run("git", "-C", proj, "check-ignore", "-v", "CLAUDE.md")
        if local:
            line(True, "local install: no CLAUDE.md, nothing to commit")
        elif r and r.returncode == 0:
            line(False, "CLAUDE.md is git-ignored (%s). Commit it with git add -f CLAUDE.md" % r.stdout.split("\t")[0].strip())
        else:
            line(True, "CLAUDE.md is not git-ignored")
    else:
        line(False, "target is not a git repository")



# ---------------------------------------------------------------- --user: the team outside every repo
UHOME = os.path.expanduser("~/.claude")
UTEAM = os.path.join(UHOME, "team")
USTATE = os.path.join(UTEAM, "install.json")
UHOOK = 'python3 "$HOME/.claude/team/guard.py"'
UMATCHER = MATCHER + "|mcp__t3-code__.*|mcp__claude-artifacts__delete_artifact"
UNOTE = ("6. **Nothing of the team is in the repo.** The board, the templates and the code graph live in the team dir "
         "registered for this repo in `~/.claude/team/projects.json`. In this file `<board>` is this worktree's board "
         "folder (given at session start; `python3 ~/.claude/team/guard.py --board` prints it), `<templates>` the folder "
         "with BOARD.template.md and TASK.template.md, `<graph>` the code-graph folder (`GRAPHIFY_OUT` is set, so graphify "
         "needs no flag), and `<team dir>/scope.json` the scope. Every worktree has its own board; "
         "`python3 ~/.claude/team/guard.py --name-board <name>` names it, and a name held by a removed worktree continues "
         "that board. The main thread is the Orchestrator once `<board>/BOARD.md` exists; without it the session is a "
         "plain one.\n")


def user_text(text):
    """Team text with the paths of a user install."""
    text = text.replace("AGENTS.md (loaded through CLAUDE.md)",
                        "`~/.claude/team/team.md` (read it first, then the project's AGENTS.md files)")
    text = re.sub(r"\bAGENTS\.md (\d)", r"team.md \1", text)
    text = re.sub(r"\.blackboard/(\*|BOARD|TASK)\.template\.md", r"<templates>/\1.template.md", text)
    text = text.replace(".blackboard/", "<board>/").replace("graphify-out/", "<graph>/")
    text = text.replace(".claude/hooks/", "~/.claude/team/").replace("`.claude/settings.json`", "`~/.claude/settings.json`")
    text = text.replace("`.claude/scope.json`", "`<team dir>/scope.json`").replace("`.claude/agents/{", "`~/.claude/agents/{")
    return text


def user_files():
    """{absolute path: text} of a user install."""
    out = {}
    for rel in SHARED:
        if rel.startswith(".claude/agents/"):
            out[os.path.join(UHOME, "agents", os.path.basename(rel))] = user_text(read(rel))
        elif rel.startswith(".claude/hooks/"):
            out[os.path.join(UTEAM, os.path.basename(rel))] = read(rel)
    pre = read("overlay/precedence.md")
    pre = pre.replace("It lives in `.claude/rules/team.md` and is not committed.",
                      "It lives in `~/.claude/team/team.md`, outside the repo.")
    pre = pre.replace("4. **No `CLAUDE.md`.** Never create `CLAUDE.md` or `CLAUDE.local.md`. This file loads through `.claude/rules/`.",
                      "4. **Nothing in the repo.** Never create `CLAUDE.md`, `CLAUDE.local.md` or team files in the repo. "
                      "The guard points every session to this file at start.")
    pre = pre.replace("\n---\n", UNOTE + "\n---\n", 1)
    out[os.path.join(UTEAM, "team.md")] = user_text(pre + read("AGENTS.md"))
    return out


def user_main(a):
    dry = a.dry_run

    def say(tag, text):
        print("%-9s %s" % (tag, text))

    def put(path, data):
        if not dry:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w") as f:
                f.write(data)
            if path.endswith(".py"):
                os.chmod(path, 0o755)

    try:
        state = json.load(open(USTATE))
    except Exception:
        state = {"files": {}}
    sp = os.path.join(UHOME, "settings.json")
    settings = json.load(open(sp)) if os.path.exists(sp) else {}
    before = json.dumps(settings, sort_keys=True)

    if a.uninstall:
        for path, h in sorted(state["files"].items()):
            if os.path.exists(path) and sha(path) == h:
                if not dry:
                    os.remove(path)
                say("removed", path)
            elif os.path.exists(path):
                say("kept", path + "  (you edited it)")
        hooks = settings.get("hooks", {})
        for ev in list(hooks):
            hooks[ev] = [e for e in hooks[ev] if not any(x.get("command") == UHOOK for x in e.get("hooks", []))]
            if not hooks[ev]:
                hooks.pop(ev)
        if not hooks:
            settings.pop("hooks", None)
        if json.dumps(settings, sort_keys=True) != before:
            put(sp, json.dumps(settings, indent=2) + "\n")
            say("removed", "team hooks from ~/.claude/settings.json")
        if not dry and os.path.exists(USTATE):
            os.remove(USTATE)
        say("kept", "~/.claude/team/projects.json, every DIR/scope.json and the boards")
        return

    conflicts = 0
    want = user_files()
    if a.register:
        if not a.team_dir:
            sys.exit("--register needs --team-dir")
        team = os.path.abspath(os.path.expanduser(a.team_dir))
        root = os.path.join(team, "blackboard")
        for rel in (".blackboard/BOARD.template.md", ".blackboard/TASK.template.md"):
            want[os.path.join(root, os.path.basename(rel))] = read(rel)
    for path, text in want.items():
        h = digest(text)
        if not os.path.exists(path):
            put(path, text)
            say("added", path)
        elif sha(path) == h:
            say("ok", path)
        elif state["files"].get(path) == sha(path):
            if a.update:
                put(path, text)
                say("updated", path)
            else:
                say("outdated", path + "  (run with --update)")
                continue
        else:
            conflicts += 1
            say("CONFLICT", path + "  exists and differs. Merge by hand.")
            continue
        state["files"][path] = h

    if not os.path.exists(sp) or not dry:
        bk = os.path.join(UTEAM, "settings.backup.json")
        if os.path.exists(sp) and not os.path.exists(bk) and not dry:
            os.makedirs(UTEAM, exist_ok=True)
            open(bk, "w").write(open(sp).read())
            say("saved", bk + "  (your settings.json before the first install)")
    hooks = settings.setdefault("hooks", {})
    for ev, matcher in (("PreToolUse", UMATCHER), ("PostToolUse", POST_MATCHER), ("SessionStart", None), ("SubagentStart", None),
                        ("UserPromptSubmit", None)):
        lst = hooks.setdefault(ev, [])
        ours = [e for e in lst if any(x.get("command") == UHOOK for x in e.get("hooks", []))]
        entry = {"hooks": [{"type": "command", "command": UHOOK}]}
        if matcher:
            entry = dict(matcher=matcher, **entry)
        if not ours:
            lst.append(entry)
        else:
            for e in ours:
                if matcher and e.get("matcher") != matcher:
                    e["matcher"] = matcher

    if a.register:
        repo = os.path.abspath(os.path.expanduser(a.register))
        r = run("git", "-C", repo, "rev-parse", "--path-format=absolute", "--git-common-dir")
        if not r or r.returncode != 0:
            sys.exit("not a git repository: " + repo)
        common = os.path.realpath(r.stdout.strip())
        if os.path.realpath(team).startswith(os.path.realpath(os.path.dirname(common)) + os.sep):
            sys.exit("--team-dir must be outside the repo")
        regp = os.path.join(UTEAM, "projects.json")
        reg = json.load(open(regp)) if os.path.exists(regp) else {}
        if reg.get(common) != team:
            reg[common] = team
            put(regp, json.dumps(reg, indent=2, sort_keys=True) + "\n")
            say("merged", "%s (%s -> %s)" % (regp, common, team))
        else:
            say("ok", regp)
        scp = os.path.join(team, "scope.json")
        if os.path.exists(scp):
            say("kept", scp)
        else:
            scope = json.loads(read(".claude/scope.json"))
            scope["base_branch"] = a.base or detect_base(repo)
            put(scp, json.dumps(scope, indent=2) + "\n")
            say("created", scp + " (fill in dirs + commands)")
        dirs_ = settings.setdefault("permissions", {}).setdefault("additionalDirectories", [])
        if team not in dirs_:
            dirs_.append(team)

    if json.dumps(settings, sort_keys=True) != before:
        put(sp, json.dumps(settings, indent=2) + "\n")
        say("merged", sp + " (team hooks%s)" % (", +" + team + " in additionalDirectories" if a.register else ""))
    else:
        say("ok", sp)
    if not dry:
        put(USTATE, json.dumps(state, indent=2, sort_keys=True) + "\n")
    else:
        print("\n(dry run: nothing was written)")
    sys.exit(1 if conflicts else 0)


if __name__ == "__main__":
    main()
