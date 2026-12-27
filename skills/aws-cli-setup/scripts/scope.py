#!/usr/bin/env python3
"""Write and validate scope.json, the one file every later stage reads to know what to assess.

The agent fills the values from the interview (or from the user's prompt when it already named
them) and calls `write`; `validate` is what collect.py, review.py and assessment_report.py call
before trusting the scope. No AWS calls.
"""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sys

SCHEMA = "1.0"
SCOPE_TYPES = ("account", "stack", "tag")
ENVIRONMENTS = ("production", "non-production", "unknown")
OPERATORS = ("internal", "provider", "mixed", "unknown")
SUPPORT_PLANS = ("basic", "developer", "business", "enterprise-on-ramp", "enterprise", "unknown")
SOURCES = ("interview", "prompt", "defaults")
DEFAULT_SERVICES = ("ec2,elb,elbv2,autoscaling,rds,ecs,eks,lambda,s3,dynamodb,cloudwatch,cloudtrail,iam,ssm,acm,apigateway,apigatewayv2,wafv2,"
                    "directconnect,route53,cloudfront,securityhub,guardduty,config,inspector2,accessanalyzer,computeoptimizer,support,health,organizations")
# Mirrors collect.py DEFAULT_SERVICES; discovery adds optional listings (ElastiCache, SQS, Glue, Bedrock, ...) when it finds them.
REGION = re.compile(r"^[a-z]{2}(-gov)?-[a-z]+-\d$")
ACCOUNT = re.compile(r"^\d{12}$")
INSTANCE = re.compile(r"^i-[0-9a-f]{8,17}$")
KUBERNETES_MODES = ("import", "host")
ARA_REPO_TYPES = ("application", "infrastructure-only", "deployment-config", "monorepo", "library")
ARA_AGENT_SCOPES = ("read-only", "write-enabled")
ARA_NAME = re.compile(r"^[a-z0-9_-]{1,64}$")
NAMESPACE = re.compile(r"^[a-z0-9]([-a-z0-9]{0,61}[a-z0-9])?$")


def kubernetes_problems(ki, hi):
    """The optional Kubernetes inspection record: `import` names the export file the person made with k8s_export.sh;
    `host` names one instance that host inspection also covers, whose kubectl access runs the fixed export."""
    if not isinstance(ki, dict):
        return ["kubernetes_inspection must be an object"]
    problems = []
    if ki.get("mode") not in KUBERNETES_MODES:
        problems.append("kubernetes_inspection.mode must be import or host")
    elif ki["mode"] == "import":
        path = ki.get("path")
        if not isinstance(path, str) or not path.strip() or len(path) > 1000 or any(ord(c) < 32 for c in path):
            problems.append("kubernetes_inspection.path must name the export file (start option k8s <path>)")
        if "instance_id" in ki:
            problems.append("kubernetes_inspection.instance_id is only for mode host")
    else:
        if not INSTANCE.match(str(ki.get("instance_id", ""))):
            problems.append("kubernetes_inspection.instance_id must be an i-... id for mode host")
        elif not (isinstance(hi, dict) and hi.get("enabled") is True and ki["instance_id"] in (hi.get("instance_ids") or [])):
            problems.append("kubernetes_inspection mode host needs host inspection on the same instance (start options k8s and ssm <instance-id>)")
        if "path" in ki:
            problems.append("kubernetes_inspection.path is only for mode import")
    if not isinstance(ki.get("confirmed"), bool):
        problems.append("kubernetes_inspection.confirmed must be boolean (the person's answer in the scope interview)")
    namespaces = ki.get("include_namespaces", [])
    if not isinstance(namespaces, list) or not all(isinstance(n, str) and NAMESPACE.match(n) for n in namespaces):
        problems.append("kubernetes_inspection.include_namespaces must list Kubernetes namespace names")
    return problems


def agentic_readiness_problems(ar):
    """The optional agentic readiness (ARA) record, start option `ara [<path>,...]`: the 43 ARA questions are answered from
    the account; `consented` is the person's agreement to source reading (local checkouts in `repositories` and the
    workload's CodeCommit repositories), which ARA cites by file and line. Without consent only the account is used."""
    if not isinstance(ar, dict):
        return ["agentic_readiness must be an object"]
    problems = []
    if ar.get("enabled") is not True:
        problems.append("agentic_readiness.enabled must be true when the record is present")
    if not isinstance(ar.get("consented"), bool):
        problems.append("agentic_readiness.consented must be boolean (the answer to the source-reading question)")
    repos = ar.get("repositories", [])
    if not isinstance(repos, list):
        problems.append("agentic_readiness.repositories must be a list")
        repos = []
    if repos and ar.get("consented") is not True:
        problems.append("agentic_readiness.consented must be true to read the named checkouts: ask the source-reading question of the scope interview first")
    names = [r.get("name") for r in repos if isinstance(r, dict)]
    for repo in repos:
        if not isinstance(repo, dict) or not ARA_NAME.match(str(repo.get("name", ""))):
            problems.append("agentic_readiness.repositories[].name must be a slug of a-z, 0-9, _ and -")
            continue
        if not isinstance(repo.get("path"), str) or not Path(repo["path"]).is_absolute():
            problems.append(f"agentic_readiness repository {repo['name']}: path must be absolute")
        if repo.get("repo_type") is not None and repo["repo_type"] not in ARA_REPO_TYPES:
            problems.append(f"agentic_readiness repository {repo['name']}: repo_type must be one of {', '.join(ARA_REPO_TYPES)}")
        if repo.get("agent_scope") is not None and repo["agent_scope"] not in ARA_AGENT_SCOPES:
            problems.append(f"agentic_readiness repository {repo['name']}: agent_scope must be read-only or write-enabled")
    if len(set(names)) != len(names):
        problems.append("agentic_readiness repository names must be unique (two folders with the same name need different names)")
    if ar.get("agent_scope") is not None and ar["agent_scope"] not in ARA_AGENT_SCOPES:
        problems.append("agentic_readiness.agent_scope must be read-only or write-enabled")
    return problems


def ara_repositories(values):
    """`--ara-repo PATH[=REPO_TYPE]` values -> repository records; the name is the upstream slug of the folder name."""
    repos = []
    for value in values or []:
        path, _, repo_type = value.rpartition("=") if value.rsplit("=", 1)[-1] in ARA_REPO_TYPES else (value, "", "")
        resolved = Path(path).expanduser().resolve()
        record = {"name": re.sub(r"[^a-z0-9_-]", "-", resolved.name.lower()), "path": str(resolved)}
        if repo_type:
            record["repo_type"] = repo_type
        repos.append(record)
    return repos


def validate(doc):
    """Return a list of problems; empty means valid."""
    problems = []
    if doc.get("schema_version") != SCHEMA:
        problems.append("schema_version must be '1.0'")
    if not ACCOUNT.match(str(doc.get("account_id", ""))):
        problems.append("account_id must be 12 digits")
    regions = doc.get("regions")
    if not isinstance(regions, list) or not regions or not all(REGION.match(str(r)) for r in regions):
        problems.append("regions must be a non-empty list of region codes")
    if not isinstance(doc.get("workload_name"), str) or not re.match(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$", doc.get("workload_name", "")):
        problems.append("workload_name must be 1-64 chars of letters, digits, . _ -")
    wl = doc.get("workload") or {}
    kind = wl.get("type")
    if kind not in SCOPE_TYPES:
        problems.append(f"workload.type must be one of {SCOPE_TYPES}")
    elif kind == "stack" and not (isinstance(wl.get("stack_names"), list) and wl["stack_names"]):
        problems.append("workload.stack_names required for type=stack")
    elif kind == "tag":
        tags = wl.get("tags")
        if not isinstance(tags, dict) or not tags or not all(isinstance(k, str) and isinstance(v, str) for k, v in tags.items()):
            problems.append("workload.tags must be a non-empty {key: value} map for type=tag")
    if not isinstance(wl.get("exclude_stacks", []), list):
        problems.append("workload.exclude_stacks must be a list")
    ctx = doc.get("context")
    if ctx is not None:
        if not isinstance(ctx, dict):
            problems.append("context must be an object")
        else:
            for key, allowed in (("environment", ENVIRONMENTS), ("operator", OPERATORS), ("support_plan", SUPPORT_PLANS)):
                if ctx.get(key, "unknown") not in allowed:
                    problems.append(f"context.{key} must be one of {', '.join(allowed)}")
            comp = ctx.get("compliance", ["unknown"])
            if not isinstance(comp, list) or not all(isinstance(c, str) and re.match(r"^[A-Za-z0-9][\w .:/()-]{0,40}$", c) for c in comp):
                problems.append("context.compliance must be a list of short names (ISMS-P, PCI DSS ...), ['none'] or ['unknown']")
    hi = doc.get("host_inspection") or {}
    if not isinstance(hi.get("enabled"), bool):
        problems.append("host_inspection.enabled must be boolean")
    elif hi["enabled"]:
        ids = hi.get("instance_ids")
        if not isinstance(ids, list) or not ids or not all(INSTANCE.match(str(i)) for i in ids):
            problems.append("host_inspection.instance_ids must list i-... ids when enabled")
    ki = doc.get("kubernetes_inspection")
    if ki is not None:
        problems += kubernetes_problems(ki, hi)
    if doc.get("agentic_readiness") is not None:
        problems += agentic_readiness_problems(doc["agentic_readiness"])
    if not isinstance(doc.get("services"), list) or not doc.get("services"):
        problems.append("services must be a non-empty list")
    if not isinstance(doc.get("output_language"), str) or not doc.get("output_language"):
        problems.append("output_language required (e.g. 'ko', 'en')")
    auth = doc.get("auth") or {}
    if auth.get("mode") not in ("profile", "environment"):
        problems.append("auth.mode must be profile or environment")
    if auth.get("mode") == "profile" and not auth.get("profile"):
        problems.append("auth.profile required when auth.mode=profile")
    for key in ("access_key", "secret", "token", "password"):
        if any(key in k.lower() for k in auth):
            problems.append("auth must not contain credential values")
    if doc.get("confirmed_by") not in SOURCES:
        problems.append(f"confirmed_by must be one of {SOURCES}")
    ack = doc.get("write_capable_acknowledged")
    if ack is not None and not (isinstance(ack, dict) and isinstance(ack.get("reason"), str) and ack["reason"].strip()
                                and isinstance(ack.get("at"), str)):
        problems.append("write_capable_acknowledged must record the person's reason and time")
    if not isinstance(doc.get("confirmed_at"), str):
        problems.append("confirmed_at (ISO-8601) required")
    return problems


def build(args):
    workload = {"type": args.type, "exclude_stacks": args.exclude_stack or []}
    if args.type == "stack":
        workload["stack_names"] = args.stack or []
    if args.type == "tag":
        workload["tags"] = dict(kv.split("=", 1) for kv in (args.tag or []))
    doc = {
        "schema_version": SCHEMA,
        "account_id": args.account,
        "regions": [r.strip() for r in args.regions.split(",") if r.strip()],
        "workload_name": args.workload_name,
        "workload": workload,
        "services": [s.strip() for s in (args.services or DEFAULT_SERVICES).split(",") if s.strip()],
        "host_inspection": {"enabled": bool(args.inspect_instance), "instance_ids": args.inspect_instance or []},
        "output_language": args.language,
        "auth": {"mode": "profile", "profile": args.profile} if args.profile else {"mode": "environment"},
        "confirmed_by": args.confirmed_by,
        "confirmed_at": datetime.now(timezone.utc).isoformat(),
        "notes": args.note or [],
        "context": {"environment": args.environment_type or "unknown", "operator": args.operator or "unknown", "support_plan": args.support_plan or "unknown",
                    "compliance": [c.strip() for c in (args.compliance or "").split(",") if c.strip()] or ["unknown"]},
    }
    if getattr(args, "kubernetes_import", None) or getattr(args, "kubernetes_host", None):
        # Start option `k8s <path>` (import) or `k8s` with `ssm <instance-id>` (through host inspection); nothing otherwise.
        if args.kubernetes_import:
            record = {"mode": "import", "path": str(Path(args.kubernetes_import).expanduser().resolve())}
        else:
            record = {"mode": "host", "instance_id": args.kubernetes_host}
        record["confirmed"] = bool(args.kubernetes_confirmed)
        if args.kubernetes_include_namespace:
            record["include_namespaces"] = list(dict.fromkeys(args.kubernetes_include_namespace))
        doc["kubernetes_inspection"] = record
    if getattr(args, "ara", False) or getattr(args, "ara_repo", None):
        # Start option `ara [<path>,...]`: ARA from the account, plus the source of these checkouts and of the workload's
        # CodeCommit repositories when the person agreed to source reading.
        record = {"enabled": True, "consented": bool(args.ara_consented), "repositories": ara_repositories(args.ara_repo)}
        if args.ara_consented:
            record["consented_at"] = datetime.now(timezone.utc).isoformat()
        if args.ara_agent_scope:
            record["agent_scope"] = args.ara_agent_scope
        doc["agentic_readiness"] = record
    reason = getattr(args, "acknowledge_write_capable", None)
    if reason and reason.strip():
        # The person chose to go on with a profile that can change the account (01-setup/access-check.json says so).
        doc["write_capable_acknowledged"] = {"reason": reason.strip(), "at": datetime.now(timezone.utc).isoformat()}
    return doc


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    w = sub.add_parser("write", help="write scope.json from confirmed answers")
    w.add_argument("--account", required=True)
    w.add_argument("--regions", required=True, help="comma-separated")
    w.add_argument("--workload-name", required=True)
    w.add_argument("--type", choices=SCOPE_TYPES, required=True)
    w.add_argument("--stack", action="append", help="repeatable; required for --type stack")
    w.add_argument("--tag", action="append", help="Key=Value, repeatable; required for --type tag")
    w.add_argument("--exclude-stack", action="append")
    w.add_argument("--services", help=f"comma-separated (default: {DEFAULT_SERVICES})")
    w.add_argument("--inspect-instance", action="append", help="i-... repeatable; enables host inspection")
    k8s = w.add_mutually_exclusive_group()
    k8s.add_argument("--kubernetes-import", metavar="PATH", help="start option `k8s <path>`: the export file the person made with k8s_export.sh")
    k8s.add_argument("--kubernetes-host", metavar="INSTANCE_ID",
                     help="start option `k8s` with `ssm <instance-id>`: run the fixed read-only export through host inspection on that instance")
    w.add_argument("--kubernetes-confirmed", action="store_true",
                   help="the person confirmed the Kubernetes inspection (for host mode: that the host's kubectl access is used read-only)")
    w.add_argument("--kubernetes-include-namespace", action="append", metavar="NAMESPACE",
                   help="also judge an add-on namespace that is skipped by default (repeatable)")
    w.add_argument("--ara", action="store_true", help="start option `ara`: agentic readiness of the workload from the account (and repositories)")
    w.add_argument("--ara-repo", action="append", metavar="PATH[=REPO_TYPE]",
                   help="start option `ara <path>`: a local repository checkout for the agentic readiness analysis (repeatable); "
                        "optional =application|infrastructure-only|deployment-config|monorepo|library")
    w.add_argument("--ara-agent-scope", choices=ARA_AGENT_SCOPES, help="start option `ara-scope`: the agent access level ARA assumes; inferred when absent")
    w.add_argument("--ara-consented", action="store_true",
                   help="the person agreed in the scope interview that ARA reads source: the named checkouts and the workload's CodeCommit repositories")
    w.add_argument("--language", default="en", help="report language; English unless the person gave lang <tag> (for example lang ko)")
    auth = w.add_mutually_exclusive_group(required=True)
    auth.add_argument("--profile")
    auth.add_argument("--environment", action="store_true")
    w.add_argument("--environment-type", choices=ENVIRONMENTS, help="what the workload is for; the report stops asking when this is known")
    w.add_argument("--operator", choices=OPERATORS, help="who runs the workload day to day")
    w.add_argument("--support-plan", choices=SUPPORT_PLANS, help="the account's AWS Support plan as the owner states it")
    w.add_argument("--compliance", help="comma-separated obligations the workload must show (ISMS-P, PCI DSS, SOC 2 ...), or 'none'")
    w.add_argument("--confirmed-by", choices=SOURCES, required=True)
    w.add_argument("--acknowledge-write-capable", metavar="REASON",
                   help="only when the person chose to continue with a profile that can change the account; their reason")
    w.add_argument("--note", action="append")
    w.add_argument("--output", type=Path, required=True)
    v = sub.add_parser("validate", help="validate an existing scope.json")
    v.add_argument("path", type=Path)
    args = parser.parse_args()
    if args.command == "validate":
        doc = json.loads(args.path.read_text(encoding="utf-8"))
        problems = validate(doc)
        print(json.dumps({"status": "valid" if not problems else "invalid", "problems": problems}, ensure_ascii=False))
        return 0 if not problems else 1
    if args.output.exists():
        parser.error("output exists; use a new path")
    if args.kubernetes_import and not Path(args.kubernetes_import).expanduser().is_file():
        parser.error("--kubernetes-import names no file; run k8s_export.sh first or give the path of its output")
    for value in args.ara_repo or []:
        path = value.rpartition("=")[0] if value.rsplit("=", 1)[-1] in ARA_REPO_TYPES else value
        if not Path(path).expanduser().is_dir():
            parser.error(f"--ara-repo {path} is not a directory; give the path of a local checkout of the repository")
    if (args.ara_agent_scope or args.ara_consented) and not (args.ara or args.ara_repo):
        parser.error("--ara-agent-scope and --ara-consented need --ara or --ara-repo")
    if args.kubernetes_include_namespace and not (args.kubernetes_import or args.kubernetes_host):
        parser.error("--kubernetes-include-namespace needs --kubernetes-import or --kubernetes-host")
    doc = build(args)
    problems = validate(doc)
    if problems:
        print(json.dumps({"status": "invalid", "problems": problems}, ensure_ascii=False), file=sys.stderr)
        return 1
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    summary = {"status": "written", "output": str(args.output), "workload": doc["workload"],
               "regions": doc["regions"], "host_inspection": doc["host_inspection"]["enabled"]}
    if doc.get("kubernetes_inspection"):
        summary["kubernetes_inspection"] = doc["kubernetes_inspection"]["mode"]
    if doc.get("agentic_readiness"):
        summary["agentic_readiness"] = {"repositories": [r["name"] for r in doc["agentic_readiness"]["repositories"]],
                                        "source_reading": doc["agentic_readiness"]["consented"]}
    print(json.dumps(summary, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
