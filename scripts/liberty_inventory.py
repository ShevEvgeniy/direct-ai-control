"""Local Git inventory. No fetch, checkout, secret reads or untracked file contents."""
import argparse
import json
import os
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]
REFS = ROOT / "docs" / "handoff" / "refs.json"


def git(root, *args):
    env = dict(os.environ, GIT_OPTIONAL_LOCKS="0", GIT_NO_LAZY_FETCH="1",
               GIT_TERMINAL_PROMPT="0")
    for k in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR"):
        env.pop(k, None)
    res = subprocess.run(["git", "--no-optional-locks", "-C", str(root),
                          "-c", "core.fsmonitor=false", *args],
                         env=env, capture_output=True)
    if res.returncode:
        raise RuntimeError("git command failed")
    return res.stdout


def inspect(root):
    root = root.resolve(strict=True)
    if Path(os.fsdecode(git(root, "rev-parse", "--show-toplevel").rstrip())).resolve() != root:
        raise RuntimeError("expected a repository root")
    states = []
    for block in git(root, "worktree", "list", "--porcelain", "-z").split(b"\0\0"):
        if not block:
            continue
        fields = dict(item.partition(b" ")[::2] for item in block.split(b"\0"))
        state = {"head": fields.get(b"HEAD", b"-").decode("ascii")}
        try:
            folder = Path(os.fsdecode(fields[b"worktree"]))
            records = git(folder, "status", "--porcelain=v1", "-z", "--no-renames",
                          "--untracked-files=all").split(b"\0")
            state["tracked_changes"] = sum(bool(x) and not x.startswith(b"??") for x in records)
            state["untracked"] = sum(x.startswith(b"??") for x in records)
        except (OSError, RuntimeError):
            state["status"] = "unavailable"
        states.append(state)
    return {
        "local_branches": len(git(root, "for-each-ref", "--format=%(objectname)",
                                  "refs/heads").splitlines()),
        "stash_entries": len(git(root, "stash", "list", "--format=%H").splitlines()),
        "worktrees": states,
    }


def inventory(root, refs):
    result = inspect(root)
    result["pins"] = {}
    for name, details in refs.items():
        sha = details["sha"]
        try:
            records = git(root, "ls-tree", "-r", "-z", sha).split(b"\0")
            files = [r for r in records if r]
            status = "tree_present" if len(files) == details["files"] else "count_changed"
        except RuntimeError:
            status = "tree_unavailable"
        result["pins"][name] = status
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=ROOT)
    parser.add_argument("--cjm", type=Path)
    parser.add_argument("--require-all", action="store_true", help="Fail if a pinned tree is absent")
    args = parser.parse_args()
    try:
        result = inventory(args.repo, json.loads(REFS.read_text(encoding="utf-8")))
        if args.cjm:
            result["cjm"] = inspect(args.cjm)
    except (OSError, KeyError, RuntimeError, ValueError):
        parser.exit(2, "Cannot inspect repository. Check paths, Git and permissions.\n")
    print(json.dumps(result, indent=2))
    if args.require_all and any(v != "tree_present" for v in result["pins"].values()):
        parser.exit(1)


if __name__ == "__main__":
    main()
