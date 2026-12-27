#!/usr/bin/env python3
"""Read the source of the workload's CodeCommit repositories into the run folder, read-only, for the ARA stage.

  fetch_sources.py --run-dir RUN --profile PROFILE    # or --environment

Which repositories: the in-scope `codecommit.repository` resources and the CodeCommit source actions of in-scope
pipelines (03-as-is-enriched). Other Git hosts named by a pipeline (CodeStar connections to GitHub, Bitbucket, GitLab)
are listed in the output as needing a local checkout (start option `ara <path>`); nothing is fetched from them.

Calls: codecommit get-repository, get-branch, get-folder and get-file only, with the run's profile, at the commit the
default branch points to. Binary files, files over --max-file-bytes and vendored folders are skipped; --max-files and
--max-bytes cap each repository. Files land in 04-agentic-readiness/sources/<name>/ with sources.json (commit, counts,
what was skipped). The helper refuses to start without scope.json `agentic_readiness.consented` (the person agreed to
source reading), and with the same identity gates as the collectors. Python stdlib and the AWS CLI only.
"""
import argparse
import base64
import hashlib
import importlib.util
import json
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess  # nosec B404 - list-form `aws codecommit get-*` with arguments from our own plan
import sys

HERE = Path(__file__).resolve().parent
SKILL_DIR = HERE.parent
OPERATIONS = {"get-repository", "get-branch", "get-folder", "get-file"}
SKIP_DIRS = re.compile(r"(^|/)(\.git|node_modules|vendor|dist|build|target|\.venv|venv|__pycache__|\.next|\.terraform|bin|obj)(/|$)")
BINARY = re.compile(r"(?i)\.(png|jpe?g|gif|ico|webp|bmp|pdf|zip|gz|tgz|jar|war|ear|class|so|dll|exe|bin|woff2?|ttf|otf|mp[34]|mov|avi|"
                    r"parquet|avro|pkl|h5|onnx|pt|db|sqlite|lock)$")
SLUG = re.compile(r"[^a-z0-9_-]")


def load_collect():
    path = SKILL_DIR.parent / "aws-as-is-analysis/scripts/collect.py"
    spec = importlib.util.spec_from_file_location("ara_fetch_collect", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def checked(arguments):
    if not arguments or any(not isinstance(a, str) or "\x00" in a or "\n" in a or "\r" in a for a in arguments):
        raise ValueError("command arguments must be strings without control characters")
    return list(arguments)


def repositories(run):
    """(CodeCommit repository names, other sources) of the workload, from the enriched snapshot."""
    root = run / "03-as-is-enriched"
    inventory = json.loads((root / "inventory.json").read_text(encoding="utf-8"))
    manifest = json.loads((root / "collection-manifest.json").read_text(encoding="utf-8"))
    scope_path = root / "scope-resources.json"
    scope = {r["id"] for r in json.loads(scope_path.read_text(encoding="utf-8")).get("resources", [])} if scope_path.is_file() else None
    names, others = [], []
    for r in inventory.get("resources", []):
        if r.get("type") == "codecommit.repository" and (scope is None or r["id"] in scope):
            names.append((r.get("attributes") or {}).get("repositoryName") or r.get("name"))
    pipelines = {(r.get("attributes") or {}).get("name") or r.get("name") for r in inventory.get("resources", [])
                 if r.get("type") == "codepipeline.pipeline" and (scope is None or r["id"] in scope)}
    for call in manifest.get("calls", []):
        if call.get("operation") != "get-pipeline" or call.get("status") != "ok" or not call.get("raw_path"):
            continue
        try:
            data = json.loads((root / call["raw_path"]).read_text(encoding="utf-8")).get("pipeline") or {}
        except (OSError, ValueError):
            continue
        if pipelines and data.get("name") not in pipelines:
            continue
        for stage in data.get("stages") or []:
            for action in stage.get("actions") or []:
                kind = action.get("actionTypeId") or {}
                conf = action.get("configuration") or {}
                if kind.get("category") != "Source":
                    continue
                if kind.get("provider") == "CodeCommit" and conf.get("RepositoryName"):
                    names.append(conf["RepositoryName"])
                elif conf.get("FullRepositoryId") or kind.get("provider") in ("CodeStarSourceConnection", "GitHub", "Bitbucket", "GitLab"):
                    others.append({"pipeline": data.get("name"), "provider": kind.get("provider"),
                                   "repository": conf.get("FullRepositoryId") or conf.get("Repo"), "branch": conf.get("BranchName")})
    return sorted({n for n in names if n}), others


class Fetcher:
    def __init__(self, args, env):
        self.args, self.env, self.calls = args, env, 0

    def call(self, operation, *arguments):
        if operation not in OPERATIONS:
            raise ValueError(f"operation not allowed: codecommit {operation}")
        if self.calls >= self.args.max_calls:
            raise RuntimeError("call budget exhausted")
        self.calls += 1
        argv = ["codecommit", operation, *arguments, "--region", self.args.region, "--output", "json", "--no-cli-pager"]
        if self.args.profile:
            argv += ["--profile", self.args.profile]
        result = subprocess.run(["aws", *checked(argv)], capture_output=True, text=True, env=self.env, timeout=self.args.timeout)  # nosec B603 B607
        if result.returncode:
            code = re.search(r"\(([A-Za-z0-9_.-]+)\)", result.stderr)
            raise RuntimeError(code.group(1) if code else "cli_or_network_error")
        return json.loads(result.stdout or "{}")

    def fetch(self, name, out):
        meta = self.call("get-repository", "--repository-name", name).get("repositoryMetadata") or {}
        branch = meta.get("defaultBranch") or "main"
        commit = (self.call("get-branch", "--repository-name", name, "--branch-name", branch).get("branch") or {}).get("commitId")
        if not commit:
            raise RuntimeError("no commit on the default branch")
        record = {"repository": name, "branch": branch, "commit": commit, "files": 0, "bytes": 0, "skipped": {}}
        folders = [""]
        while folders:
            folder = folders.pop(0)
            data = self.call("get-folder", "--repository-name", name, "--commit-specifier", commit, "--folder-path", folder or "/")
            for sub in data.get("subFolders") or []:
                path = sub.get("absolutePath") or ""
                if SKIP_DIRS.search(path):
                    record["skipped"]["vendored_folder"] = record["skipped"].get("vendored_folder", 0) + 1
                else:
                    folders.append(path)
            for f in sorted(data.get("files") or [], key=lambda x: x.get("absolutePath") or ""):
                path = f.get("absolutePath") or ""
                rel = PurePosixPath(path)
                if not path or rel.is_absolute() or ".." in rel.parts:
                    record["skipped"]["unsafe_path"] = record["skipped"].get("unsafe_path", 0) + 1
                    continue
                if BINARY.search(path):
                    record["skipped"]["binary"] = record["skipped"].get("binary", 0) + 1
                    continue
                if record["files"] >= self.args.max_files or record["bytes"] >= self.args.max_bytes:
                    record["skipped"]["over_limit"] = record["skipped"].get("over_limit", 0) + 1
                    continue
                body = base64.b64decode(self.call("get-file", "--repository-name", name, "--commit-specifier", commit,
                                                  "--file-path", path).get("fileContent") or "")
                if len(body) > self.args.max_file_bytes or b"\x00" in body[:4096]:
                    record["skipped"]["binary_or_large"] = record["skipped"].get("binary_or_large", 0) + 1
                    continue
                target = out.joinpath(*rel.parts)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(body)
                record["files"] += 1
                record["bytes"] += len(body)
        record["sha256"] = hashlib.sha256("".join(sorted(str(p.relative_to(out)) for p in out.rglob("*") if p.is_file())).encode()).hexdigest()
        return record


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--run-dir", type=Path, required=True)
    auth = parser.add_mutually_exclusive_group(required=True)
    auth.add_argument("--profile")
    auth.add_argument("--environment", action="store_true")
    parser.add_argument("--max-files", type=int, default=2000)
    parser.add_argument("--max-bytes", type=int, default=20_000_000)
    parser.add_argument("--max-file-bytes", type=int, default=500_000)
    parser.add_argument("--max-calls", type=int, default=3000)
    parser.add_argument("--timeout", type=int, default=60)
    args = parser.parse_args()
    run = args.run_dir.resolve()
    args.profile = (args.profile or "").strip() or None
    try:
        scope = json.loads((run / "scope.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"Fetch stopped: scope.json unreadable ({exc})", file=sys.stderr)
        return 1
    record = scope.get("agentic_readiness") or {}
    if not record.get("enabled"):
        print("Fetch stopped: scope.json has no agentic_readiness record (start option `ara`)", file=sys.stderr)
        return 1
    if record.get("consented") is not True:
        print("Fetch stopped: the person did not agree to source reading (agentic_readiness.consented)", file=sys.stderr)
        return 1
    shared = load_collect()
    out_root = run / "04-agentic-readiness/sources"
    problem = shared.assessment_gate(out_root) or shared.identity_problem(out_root, args.profile)
    if problem:
        print(f"Fetch stopped: {problem}", file=sys.stderr)
        return 1
    if not shutil.which("aws"):
        print("Fetch stopped: AWS CLI v2 missing", file=sys.stderr)
        return 1
    args.region = (scope.get("regions") or ["us-east-1"])[0]
    names, others = repositories(run)
    fetcher = Fetcher(args, shared.environment(args.profile))
    results = []
    for name in names:
        slug = SLUG.sub("-", name.lower())
        out = out_root / slug
        if out.exists():
            shutil.rmtree(out)
        out.mkdir(parents=True)
        try:
            entry = fetcher.fetch(name, out)
            entry.update(name=slug, path=str(out), status="fetched")
        except (RuntimeError, ValueError, subprocess.SubprocessError) as exc:
            entry = {"repository": name, "name": slug, "status": "failed", "error": str(exc)}
            shutil.rmtree(out, ignore_errors=True)
        results.append(entry)
    doc = {"schema_version": "1.0", "account_id": scope.get("account_id"), "region": args.region, "calls": fetcher.calls,
           "operations": sorted(OPERATIONS), "repositories": results, "needs_local_checkout": others}
    out_root.mkdir(parents=True, exist_ok=True)
    (out_root / "sources.json").write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"status": "fetched", "repositories": [(r["name"], r["status"], r.get("files")) for r in results],
                      "needs_local_checkout": len(others), "calls": fetcher.calls}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
