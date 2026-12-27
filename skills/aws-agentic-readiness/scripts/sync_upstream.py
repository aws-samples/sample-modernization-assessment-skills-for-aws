#!/usr/bin/env python3
"""Vendor the AWS Transform managed Agentic Readiness Analysis definitions, unmodified, at a pinned commit.

The definitions come from aws-samples/sample-agentic-readiness-analysis-orchestrator (MIT-0), whose README says the
`main` version is what AWS Transform runs. They are copied byte for byte into assets/upstream/ so that a run scores the
same 43 questions the same way AWS Transform does; nothing in this toolkit edits them.

  python3 sync_upstream.py --check                         # vendored files match assets/upstream/lock.json (no network)
  python3 sync_upstream.py --from-clone ~/src/orchestrator # copy the pinned commit from a local clone (git show)
  python3 sync_upstream.py                                 # copy the pinned commit from GitHub over HTTPS
  python3 sync_upstream.py --commit <sha> [--from-clone D] # move the pin, then copy

The sync refuses to write when the upstream layout differs from the expected one (a file added, removed or renamed in
a definition folder, or a SKILL.md whose name or type changed): a changed layout needs a reviewed change here, not a
silent copy. Python stdlib only.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess  # nosec B404 - list-form `git show` / `git ls-tree` on a clone the person named
import sys
import urllib.request

SKILL_DIR = Path(__file__).resolve().parents[1]
UPSTREAM = SKILL_DIR / "assets/upstream"
LOCK = UPSTREAM / "lock.json"
REPOSITORY = "aws-samples/sample-agentic-readiness-analysis-orchestrator"
# The expected layout. A change upstream (a new reference file, a rename) stops the sync until this table is updated.
DEFINITIONS = {
    "agentic-readiness-analysis": ("SKILL.md", "references/01-scoring-model.md", "references/02-question-bank.md",
                                   "references/03-report-template.md", "references/04-output-contract.md"),
    "portfolio-agentic-readiness-analysis": ("SKILL.md", "references/01-report-template.md", "references/02-output-contract.md",
                                             "references/program-library.md"),
}
ROOT_FILES = ("LICENSE",)
SHA = re.compile(r"^[0-9a-f]{40}$")


def expected_paths():
    """Upstream path -> vendored path (relative to assets/upstream)."""
    paths = {f"definitions/managed/{name}/{rel}": f"{name}/{rel}" for name, files in DEFINITIONS.items() for rel in files}
    paths.update({name: name for name in ROOT_FILES})
    return paths


def read_lock():
    return json.loads(LOCK.read_text(encoding="utf-8"))


def git(clone, *argv):
    result = subprocess.run(["git", "-C", str(clone), *argv], capture_output=True)  # nosec B603 B607
    if result.returncode:
        raise SystemExit(f"git {' '.join(argv[:2])} failed in {clone}: {result.stderr.decode(errors='replace').strip()}")
    return result.stdout


def upstream_tree(commit, clone=None):
    """Files under each definition folder at the commit."""
    if clone:
        names = git(clone, "ls-tree", "-r", "--name-only", commit, *(f"definitions/managed/{n}" for n in DEFINITIONS)).decode().split()
        return set(names)
    url = f"https://api.github.com/repos/{REPOSITORY}/git/trees/{commit}?recursive=1"
    with urllib.request.urlopen(url, timeout=30) as response:  # nosec B310 - fixed https URL
        tree = json.loads(response.read())
    if tree.get("truncated"):
        raise SystemExit("GitHub returned a truncated tree; use --from-clone")
    return {e["path"] for e in tree.get("tree", []) if e.get("type") == "blob"
            and any(e["path"].startswith(f"definitions/managed/{n}/") for n in DEFINITIONS)}


def upstream_file(commit, path, clone=None):
    if clone:
        return git(clone, "show", f"{commit}:{path}")
    url = f"https://raw.githubusercontent.com/{REPOSITORY}/{commit}/{path}"
    with urllib.request.urlopen(url, timeout=30) as response:  # nosec B310 - fixed https URL
        return response.read()


def layout_problems(tree, contents):
    problems = []
    wanted = {p for p in expected_paths() if p.startswith("definitions/")}
    for path in sorted(tree - wanted):
        problems.append(f"unexpected upstream file {path}")
    for path in sorted(wanted - tree):
        problems.append(f"missing upstream file {path}")
    for name in DEFINITIONS:
        text = contents.get(f"definitions/managed/{name}/SKILL.md", b"").decode("utf-8", errors="replace")
        head = re.match(r"^---\n(.*?)\n---\n", text, re.S)
        if not head or not re.search(rf"^name: {re.escape(name)}$", head.group(1), re.M) or not re.search(r"^type: managed$", head.group(1), re.M):
            problems.append(f"{name}/SKILL.md frontmatter no longer names `{name}` with `type: managed`")
    for path, data in contents.items():
        if b"\r\n" in data:
            problems.append(f"{path} has CRLF line endings; this bundle keeps files byte-identical and LF-only")
    bank = contents.get("definitions/managed/agentic-readiness-analysis/references/02-question-bank.md", b"").decode("utf-8", errors="replace")
    ids = re.findall(r"^#### ([A-Z]+-Q\d+): ", bank, re.M)
    if len(ids) != 43 or len(set(ids)) != 43:
        problems.append(f"the question bank lists {len(set(ids))} distinct questions, not 43")
    return problems


def sync(commit, clone=None):
    paths = expected_paths()
    tree = upstream_tree(commit, clone)
    contents = {p: upstream_file(commit, p, clone) for p in paths if p in tree or p in ROOT_FILES}
    problems = layout_problems(tree, contents)
    if problems:
        for p in problems:
            print(p, file=sys.stderr)
        raise SystemExit("upstream layout changed; nothing was written. Review the change and update DEFINITIONS in sync_upstream.py.")
    files = []
    for source, target in sorted(paths.items(), key=lambda kv: kv[1]):
        data = contents[source]
        out = UPSTREAM / target
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(data)
        files.append({"path": target, "upstream_path": source, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()})
    lock = {"schema_version": "1.0", "repository": f"https://github.com/{REPOSITORY}", "commit": commit, "license": "MIT-0",
            "note": "Vendored unmodified by scripts/sync_upstream.py. Do not edit these files; move the pin instead.",
            "files": files}
    LOCK.write_text(json.dumps(lock, indent=2) + "\n", encoding="utf-8")
    return lock


def check():
    """Problems with the vendored copy: a file missing, extra or changed against lock.json, or a pin that is not a sha."""
    problems = []
    try:
        lock = read_lock()
    except (OSError, ValueError) as exc:
        return [f"lock.json unreadable: {exc}"]
    if not SHA.match(str(lock.get("commit", ""))):
        problems.append("lock.json commit must be a full 40-character sha")
    listed = {f["path"]: f for f in lock.get("files", [])}
    if set(listed) != set(expected_paths().values()):
        problems.append("lock.json does not list exactly the expected upstream files")
    for path, entry in listed.items():
        file = UPSTREAM / path
        if not file.is_file():
            problems.append(f"missing vendored file {path}")
        elif hashlib.sha256(file.read_bytes()).hexdigest() != entry.get("sha256"):
            problems.append(f"vendored file {path} differs from the pinned upstream copy")
    for file in UPSTREAM.rglob("*"):
        rel = file.relative_to(UPSTREAM).as_posix()
        if file.is_file() and rel != "lock.json" and rel not in listed and "__pycache__" not in file.parts and file.name != ".DS_Store":
            problems.append(f"unexpected vendored file {rel}")
    return problems


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--check", action="store_true", help="verify the vendored copy against lock.json; no network")
    parser.add_argument("--from-clone", type=Path, help="local clone of the orchestrator repository (reads the commit with git show)")
    parser.add_argument("--commit", help="move the pin to this full sha before copying")
    args = parser.parse_args()
    if args.check:
        problems = check()
        for p in problems:
            print(p, file=sys.stderr)
        print(json.dumps({"status": "fail" if problems else "pass", "commit": (read_lock() if LOCK.is_file() else {}).get("commit"),
                          "problems": len(problems)}))
        return 1 if problems else 0
    commit = args.commit or read_lock()["commit"]
    if not SHA.match(commit):
        raise SystemExit("--commit must be a full 40-character sha (a branch name would not pin anything)")
    lock = sync(commit, args.from_clone.expanduser() if args.from_clone else None)
    print(json.dumps({"status": "synced", "commit": lock["commit"], "files": len(lock["files"])}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
