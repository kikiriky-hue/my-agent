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
--uninstall removes a --local install (files you edited, scope.json and the board are kept).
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
MATCHER = "Edit|Write|MultiEdit|NotebookEdit|Bash"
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


def desired(local, team=None):
    """{path in the project: file text}. --local keeps the spec out of AGENTS.md and CLAUDE.md.
    With a team dir the blackboard templates go there (absolute keys) and paths in the text follow."""
    bb = os.path.join(team, "blackboard") if team else None
    gr = os.path.join(team, "graphify-out") if team else None

    def paths(text):
        if team:
            text = text.replace(".blackboard/", bb + "/").replace("graphify-out/", gr + "/")
        return text

    out = {}
    for rel in SHARED:
        text = read(rel)
        key = rel
        if rel.startswith(".blackboard/"):
            key = os.path.join(bb, rel[len(".blackboard/"):]) if team else rel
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
    ap.add_argument("project")
    ap.add_argument("--update", action="store_true", help="overwrite managed files you have not changed")
    ap.add_argument("--dry-run", action="store_true", help="show what would happen, write nothing")
    ap.add_argument("--base", help="base branch (default: detected from origin, else main)")
    ap.add_argument("--local", action="store_true", help="install without touching tracked files (for repos with their own AGENTS.md)")
    ap.add_argument("--team-dir", help="with --local: keep blackboard + graphify-out in this directory, outside the repo")
    ap.add_argument("--uninstall", action="store_true", help="remove a --local install")
    a = ap.parse_args()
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
        if not os.path.isdir(os.path.join(proj, ".git")):
            sys.exit("--local needs a git repository (it hides the files in .git/info/exclude)")
    conflicts = 0

    want_files = desired(local, team)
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
        if any(h.get("command") == HOOK_CMD for e in pre for h in e.get("hooks", [])):
            say("ok", srel)
        else:
            pre.append({"matcher": MATCHER, "hooks": [{"type": "command", "command": HOOK_CMD}]})
            say("merged", srel + " (+guard hook)")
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
            if scope.get("blackboard_dir") != os.path.join(team, "blackboard"):
                scope["blackboard_dir"] = os.path.join(team, "blackboard")
                scope["graph_dir"] = os.path.join(team, "graphify-out")
                write(".claude/scope.json", json.dumps(scope, indent=2) + "\n")
                say("merged", ".claude/scope.json (+blackboard_dir, graph_dir)")
            else:
                say("kept", ".claude/scope.json")
        else:
            say("kept", ".claude/scope.json")
    else:
        scope = json.loads(read(".claude/scope.json"))
        if team:
            scope["blackboard_dir"] = os.path.join(team, "blackboard")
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
    if os.path.isdir(os.path.join(proj, ".git")):
        r = None if local else run("git", "-C", proj, "check-ignore", "-v", "CLAUDE.md")
        if local:
            line(True, "local install: no CLAUDE.md, nothing to commit")
        elif r and r.returncode == 0:
            line(False, "CLAUDE.md is git-ignored (%s). Commit it with git add -f CLAUDE.md" % r.stdout.split("\t")[0].strip())
        else:
            line(True, "CLAUDE.md is not git-ignored")
    else:
        line(False, "target is not a git repository")


if __name__ == "__main__":
    main()
