#!/usr/bin/env python3
"""Optional agentic readiness (ARA) stage: plan the per-repository runs, check their output, corroborate from the account.

The analysis itself is the AWS Transform managed Agentic Readiness Analysis definition, vendored unmodified under
assets/upstream/ (sync_upstream.py). The agent runs it once per repository named with the start option `ara`, then the
managed portfolio definition when there are two or more. This helper does everything around it, with no AWS calls:

  ara.py plan        --run-dir RUN            # 04-agentic-readiness/plan.json: output folders and additionalPlanContext
  ara.py redact      --run-dir RUN            # mask secret-looking values in the cited snippets of every ARA artifact
  ara.py validate    --run-dir RUN            # four-artifact contract and JSON schema check (schema-check.json)
  ara.py corroborate --run-dir RUN            # account evidence next to each candidate question (corroboration.json)
  ara.py finish      --run-dir RUN            # redact, validate, corroborate, then write agentic-readiness.json
  ara.py check-report FILE.json [--sidecar F] # schema check of one ARA JSON, outside a run
  ara.py compare --reference A.json --candidate B.json [--markdown]   # tier, BLOCKERs and per-question differences

The ARA verdict is never changed. Account corroboration is a separate layer: per question, the repository verdict
(evidence level source_declared) sits next to the account result (evidence level configuration) from the checks the
review already judged, as `resolved by account`, `confirmed`, `conflicts` or `not checkable`. Python stdlib only.
"""
import argparse
from collections import Counter
import json
from pathlib import Path
import re
import sys

SKILL_DIR = Path(__file__).resolve().parents[1]
UPSTREAM = SKILL_DIR / "assets/upstream"
ARA_DEF = UPSTREAM / "agentic-readiness-analysis"
STAGE_DIR = "04-agentic-readiness"
SUMMARY = "agentic-readiness.json"
REPO_TYPES = ("application", "infrastructure-only", "deployment-config", "monorepo", "library")
AGENT_SCOPES = ("read-only", "write-enabled")
NATIVE = ("BLOCKER", "RISK-SAFETY", "RISK-QUALITY", "INFO")
UNIFIED = {"BLOCKER": "High", "RISK-SAFETY": "High", "RISK-QUALITY": "Medium", "INFO": "Low"}
EVAL_STATUS = ("pass", "na", "not_evaluated_extended", "not_evaluated_archetype")
CONDITIONAL = ("API-Q4", "STATE-Q1", "AUTH-Q6", "DATA-Q1", "DATA-Q2")
FINDING_FIELDS = ("question_id", "category", "category_display", "category_id", "title", "description", "gap",
                  "recommendation", "severity", "priority", "effort", "phase", "evidence")
TOP_LEVEL = ("repo_name", "metadata", "classification", "counts", "findings", "evaluations", "remediation_roadmap", "recommended_actions")
PORTFOLIO_TOP_LEVEL = ("analysis_type", "metadata", "summary", "filter_vocab", "executive_dashboard", "repositories", "findings",
                       "cross_cutting_findings", "remediation_roadmap", "recommended_actions", "portfolio_level_findings", "dependency_map")
TIERS = ("Agent-Ready", "Pilot-Ready", "Remediation Required", "Not Agent-Integrable")
RESULTS = ("resolved by account", "confirmed", "conflicts", "not checkable")
DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

# Secret-looking values in cited snippets. ARA quotes file and line evidence; a run keeps the location and masks the value.
REDACTIONS = (
    ("private_key", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|$)", re.S), "[REDACTED-PRIVATE-KEY]"),
    ("aws_access_key_id", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"), "[REDACTED-AKID]"),
    ("url_credentials", re.compile(r"\b([a-z][a-z0-9+.-]*://[^/\s:@\"'<>]+:)(?!\[REDACTED)[^@\s/\"'<>]+@", re.I), r"\1[REDACTED]@"),
    ("bearer_token", re.compile(r"(?i)\b(bearer\s+)(?!\[REDACTED)[A-Za-z0-9._~+/-]{20,}=*"), r"\1[REDACTED]"),
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"), "[REDACTED-JWT]"),
    ("vendor_token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|xox[abprs]-[A-Za-z0-9-]{10,}|sk-[A-Za-z0-9]{32,})"), "[REDACTED-TOKEN]"),
    ("assignment", re.compile(r"(?i)\b([\w.-]*(?:password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key)[\w.-]*)"
                              r"([ \t]*(?:=|:|=>)[ \t]*)(['\"]?)(?!\$\{|\{\{|<|\[REDACTED|\*{3}|%\(|null\b|none\b|true\b|false\b)([^\s'\"<>,;)\]}`]{4,})"),
     r"\1\2\3[REDACTED]"),
)


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def write_json(path, doc):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def slug(name):
    """The upstream slug rule: lowercase, any character outside [a-z0-9_-] becomes '-'."""
    return re.sub(r"[^a-z0-9_-]", "-", str(name).lower())


# --------------------------------------------------------------------------------------------------------------------
# The vendored contract, read from the upstream files so a moved pin brings its own question list and tables.
# --------------------------------------------------------------------------------------------------------------------
def question_bank():
    """question_id -> title, from references/02-question-bank.md."""
    text = (ARA_DEF / "references/02-question-bank.md").read_text(encoding="utf-8")
    return {m[0]: m[1].strip() for m in re.findall(r"^#### ([A-Z]+-Q\d+): (.+?) — ", text, re.M)}


def contract_tables():
    """(priority per question, category_display per category) from references/04-output-contract.md."""
    text = (ARA_DEF / "references/04-output-contract.md").read_text(encoding="utf-8")
    priority = {}
    for row in re.findall(r"^\|(.+)\|$", text, re.M):
        cells = [c.strip() for c in row.split("|")]
        for i in range(0, len(cells) - 1, 2):
            if re.match(r"^[A-Z]+-Q\d+$", cells[i]) and re.match(r"^P[0-3]$", cells[i + 1]):
                priority[cells[i]] = cells[i + 1]
    display = {m[0]: m[1] for m in re.findall(r'^\| `"([^"]+)"` \| `"([^"]+)"`', text, re.M)}
    return priority, display


# --------------------------------------------------------------------------------------------------------------------
# Plan
# --------------------------------------------------------------------------------------------------------------------
def scope_record(run):
    scope = read_json(run / "scope.json")
    record = scope.get("agentic_readiness")
    if not record or not record.get("enabled"):
        raise SystemExit("scope.json has no agentic_readiness record: the start option `ara <repository path>` was not given")
    if record.get("consented") is not True:
        raise SystemExit("agentic_readiness.consented is not true: the person did not agree to source reading in the scope interview")
    return scope, record


def yaml_block(fields):
    """A flat YAML mapping; JSON scalars are valid YAML, so values are emitted with json.dumps."""
    lines = []
    for key, value in fields.items():
        if value is None or value == [] or value == "":
            continue
        if isinstance(value, list) and value and isinstance(value[0], dict):
            lines.append(f"{key}:")
            for item in value:
                first = True
                for k, v in item.items():
                    if v is None:
                        continue
                    lines.append(f"  {'- ' if first else '  '}{k}: {json.dumps(v, ensure_ascii=False)}")
                    first = False
        else:
            lines.append(f"{key}: {json.dumps(value, ensure_ascii=False)}")
    return "\n".join(lines) + "\n"


def plan(run):
    scope, record = scope_record(run)
    stage = run / STAGE_DIR
    workload = scope.get("workload_name") or run.parent.name
    context = record.get("context") or f"Repository of the AWS workload {workload} ({', '.join(scope.get('regions') or [])})."
    repos = []
    for repo in record["repositories"]:
        path = Path(repo["path"])
        if not path.is_dir():
            raise SystemExit(f"repository path {path} is not a readable directory")
        out = stage / "services" / repo["name"] / "agentic-readiness-analysis"
        fields = {"repo_type": repo.get("repo_type"), "agent_scope": repo.get("agent_scope") or record.get("agent_scope"),
                  "context": repo.get("context") or context, "tags": ["moda-skill", workload]}
        repos.append({"name": repo["name"], "path": str(path), "output_dir": str(out),
                      "files": {k: f"{repo['name']}-ara-report.{k}" for k in ("md", "json", "html")} | {"metadata": f"{repo['name']}-ara-report.metadata.json"},
                      "additional_plan_context": yaml_block(fields)})
    portfolio = None
    if len(repos) >= 2:
        name = slug(workload)
        inventory = [{"name": r["name"], "path": f"services/{r['name']}", "repo_type": rec.get("repo_type"),
                      "agent_scope": rec.get("agent_scope") or record.get("agent_scope")} for r, rec in zip(repos, record["repositories"])]
        portfolio = {"portfolio_name": name, "portfolio_root": str(stage), "output_dir": str(stage / "agentic-readiness-analysis"),
                     "files": {k: f"{name}-portfolio-ara-report.{k}" for k in ("md", "json", "html")} | {"metadata": f"{name}-portfolio-ara-report.metadata.json"},
                     "additional_plan_context": yaml_block({"portfolio_name": name, "context": f"Repositories of the AWS workload {workload}.",
                                                            "service_inventory": inventory})}
    lock = read_json(UPSTREAM / "lock.json")
    doc = {"schema_version": "1.0", "workload": workload, "upstream": {"repository": lock["repository"], "commit": lock["commit"]},
           "definition": str(ARA_DEF / "SKILL.md"), "portfolio_definition": str(UPSTREAM / "portfolio-agentic-readiness-analysis/SKILL.md"),
           "repositories": repos, "portfolio": portfolio}
    write_json(stage / "plan.json", doc)
    return doc


# --------------------------------------------------------------------------------------------------------------------
# Redaction
# --------------------------------------------------------------------------------------------------------------------
def redact_text(text, counts):
    for name, pattern, replacement in REDACTIONS:
        text, n = pattern.subn(replacement, text)
        if n:
            counts[name] += n
    return text


def redact_value(value, counts):
    if isinstance(value, str):
        return redact_text(value, counts)
    if isinstance(value, list):
        return [redact_value(v, counts) for v in value]
    if isinstance(value, dict):
        return {k: redact_value(v, counts) for k, v in value.items()}
    return value


def artifact_files(stage):
    return sorted(p for p in stage.rglob("*-ara-report.*") if p.is_file() and p.suffix in {".md", ".json", ".html"})


def redact(run):
    """Mask in place; counts add up over passes (an artifact re-emitted after a failed check is masked again)."""
    stage = run / STAGE_DIR
    try:
        files = read_json(stage / "redactions.json").get("files") or {}
    except (OSError, ValueError):
        files = {}
    for path in artifact_files(stage):
        counts = Counter()
        text = path.read_text(encoding="utf-8")
        if path.suffix == ".json":
            try:
                new = json.dumps(redact_value(json.loads(text), counts), ensure_ascii=False, indent=2) + "\n"
            except ValueError:
                new = redact_text(text, counts)
        else:
            new = redact_text(text, counts)
        if counts:
            path.write_text(new, encoding="utf-8")
            key = str(path.relative_to(run))
            files[key] = dict(Counter(files.get(key) or {}) + counts)
    doc = {"schema_version": "1.0", "note": "counts of masked values per artifact; the values themselves are never stored",
           "files": files, "total": sum(sum(c.values()) for c in files.values())}
    write_json(stage / "redactions.json", doc)
    return doc


def leftover_secrets(text):
    """Kinds of secret-looking values a redaction pass would still mask (an already masked value never matches)."""
    counts = Counter()
    redact_text(text, counts)
    return sorted(counts)


# --------------------------------------------------------------------------------------------------------------------
# Schema check
# --------------------------------------------------------------------------------------------------------------------
def tier_for(blockers, safety):
    if blockers >= 3:
        return "Not Agent-Integrable", None
    if blockers >= 1:
        return "Remediation Required", None
    if safety >= 3:
        return "Pilot-Ready", "Pilot-Ready (Safety Concerns)"
    if safety >= 1:
        return "Pilot-Ready", None
    return "Agent-Ready", None


def check_report(doc, sidecar=None, expected_name=None):
    """(errors, warnings) of one per-repository ARA JSON against the vendored output contract."""
    errors, warnings = [], []
    bank = question_bank()
    priority, display = contract_tables()
    if not isinstance(doc, dict):
        return ["the report is not a JSON object"], []
    for key in TOP_LEVEL:
        if key not in doc:
            errors.append(f"top-level key '{key}' is missing")
    extra = [k for k in doc if k not in TOP_LEVEL]
    if extra:
        warnings.append("extra top-level keys (allowed, not part of the contract): " + ", ".join(extra))
    if expected_name and doc.get("repo_name") not in (expected_name, None) and slug(doc.get("repo_name")) != expected_name:
        warnings.append(f"repo_name '{doc.get('repo_name')}' does not match the planned slug '{expected_name}'")
    meta = doc.get("metadata") if isinstance(doc.get("metadata"), dict) else {}
    if meta.get("analysis_type") != "ara":
        errors.append("metadata.analysis_type must be 'ara'")
    if meta.get("td_version") != "agentic-readiness-analysis":
        errors.append("metadata.td_version must be 'agentic-readiness-analysis'")
    if not DATE.match(str(meta.get("analysis_date", ""))):
        errors.append("metadata.analysis_date must be YYYY-MM-DD")
    if sidecar is not None:
        for key in ("analysis_type", "analysis_date", "td_version"):
            if sidecar.get(key) != meta.get(key):
                errors.append(f"metadata sidecar {key} differs from the report's metadata.{key}")
    findings = doc.get("findings") if isinstance(doc.get("findings"), list) else []
    evaluations = doc.get("evaluations") if isinstance(doc.get("evaluations"), list) else []
    native = Counter()
    seen = Counter()
    for f in findings:
        qid = f.get("question_id") if isinstance(f, dict) else None
        if not qid:
            errors.append("a finding has no question_id")
            continue
        seen[qid] += 1
        missing = [k for k in FINDING_FIELDS if k not in f]
        if missing:
            errors.append(f"finding {qid} is missing required field(s) {', '.join(missing)}")
        meta_f = f.get("ara_metadata")
        if not isinstance(meta_f, dict):
            errors.append(f"finding {qid} has no ara_metadata object")
            continue
        sev = meta_f.get("native_severity")
        if sev not in NATIVE:
            errors.append(f"finding {qid} ara_metadata.native_severity must be one of {', '.join(NATIVE)}")
        else:
            native[sev] += 1
            if f.get("severity") != UNIFIED[sev]:
                errors.append(f"finding {qid} severity '{f.get('severity')}' does not map from {sev} (expected {UNIFIED[sev]})")
        if not isinstance(meta_f.get("safety_impact"), bool):
            errors.append(f"finding {qid} ara_metadata.safety_impact must be boolean")
        if qid in CONDITIONAL:
            for k in ("conditional_resolution", "agent_scope", "resolution_reasoning"):
                if not meta_f.get(k):
                    errors.append(f"conditional finding {qid} is missing ara_metadata.{k}")
            if meta_f.get("agent_scope") and meta_f["agent_scope"] not in AGENT_SCOPES:
                errors.append(f"finding {qid} ara_metadata.agent_scope must be read-only or write-enabled")
        if qid == "DATA-Q1":
            sub = meta_f.get("data_q1_subchecks")
            if not isinstance(sub, dict) or not all(isinstance(sub.get(b), dict) and {"fired", "severity", "reasoning"} <= set(sub[b]) for b in ("b1", "b2", "b3")):
                errors.append("finding DATA-Q1 needs ara_metadata.data_q1_subchecks with b1, b2 and b3 (fired, severity, reasoning)")
        if f.get("priority") not in ("P0", "P1", "P2", "P3"):
            errors.append(f"finding {qid} priority must be P0..P3")
        elif priority.get(qid) and f["priority"] != priority[qid]:
            warnings.append(f"finding {qid} priority {f['priority']} differs from the static table ({priority[qid]})")
        if f.get("effort") not in ("High", "Medium", "Low"):
            errors.append(f"finding {qid} effort must be High, Medium or Low")
        if not isinstance(f.get("phase"), int) or not 1 <= f["phase"] <= 4:
            errors.append(f"finding {qid} phase must be an integer 1..4")
        if display.get(f.get("category")) and f.get("category_display") != display[f["category"]]:
            errors.append(f"finding {qid} category_display '{f.get('category_display')}' does not map from category '{f.get('category')}'")
        ev = f.get("evidence")
        if ev is not None and not (isinstance(ev, dict) and isinstance(ev.get("file"), str) and ev.get("file") and "lines" in ev):
            errors.append(f"finding {qid} evidence must be null or {{file, lines}}")
        elif isinstance(ev, dict) and ev.get("file") in (".", "./"):
            errors.append(f"finding {qid} evidence.file must name a file or folder, not the repository root")
    for e in evaluations:
        qid = e.get("question_id") if isinstance(e, dict) else None
        if not qid:
            errors.append("an evaluation has no question_id")
            continue
        seen[qid] += 1
        if e.get("status") not in EVAL_STATUS:
            errors.append(f"evaluation {qid} status must be one of {', '.join(EVAL_STATUS)}")
        if not e.get("reason"):
            warnings.append(f"evaluation {qid} has no reason")
    for qid, n in seen.items():
        if n > 1:
            errors.append(f"{qid} appears {n} times across findings[] and evaluations[] (exactly once is required)")
    unknown = sorted(set(seen) - set(bank))
    missing = sorted(set(bank) - set(seen))
    if unknown:
        errors.append("question IDs not in the question bank: " + ", ".join(unknown))
    if missing:
        errors.append("questions in neither findings[] nor evaluations[]: " + ", ".join(missing))
    cls = doc.get("classification") if isinstance(doc.get("classification"), dict) else {}
    expected = {"blocker_count": native["BLOCKER"], "risk_safety_count": native["RISK-SAFETY"],
                "risk_quality_count": native["RISK-QUALITY"], "info_count": native["INFO"]}
    for key, value in expected.items():
        if cls.get(key) != value:
            errors.append(f"classification.{key} is {cls.get(key)} but the findings give {value}")
    tier, sub = tier_for(native["BLOCKER"], native["RISK-SAFETY"])
    if cls.get("tier") != tier:
        errors.append(f"classification.tier '{cls.get('tier')}' does not follow from the counts (expected '{tier}')")
    if (cls.get("sub_qualifier") or None) != sub:
        errors.append(f"classification.sub_qualifier must be {json.dumps(sub)} for these counts")
    if not cls.get("rule_matched"):
        warnings.append("classification.rule_matched is empty")
    counts = doc.get("counts") if isinstance(doc.get("counts"), dict) else {}
    unified = Counter(UNIFIED.get((f.get("ara_metadata") or {}).get("native_severity")) for f in findings if isinstance(f, dict))
    for key, value in (("total", len(findings)), ("high", unified["High"]), ("medium", unified["Medium"]), ("low", unified["Low"])):
        if counts.get(key) != value:
            errors.append(f"counts.{key} is {counts.get(key)} but the findings give {value}")
    roadmap = doc.get("remediation_roadmap")
    if not isinstance(roadmap, dict) or not isinstance(roadmap.get("items"), list):
        errors.append("remediation_roadmap must be an object with items[]")
    else:
        known = {f.get("question_id") for f in findings if isinstance(f, dict)}
        dangling = sorted({q for item in roadmap["items"] if isinstance(item, dict) for q in item.get("findings") or [] if q not in known})
        if dangling:
            warnings.append("remediation_roadmap names questions that are not findings: " + ", ".join(dangling))
    if not isinstance(doc.get("recommended_actions"), list):
        errors.append("recommended_actions must be a list")
    return errors, warnings


def check_html(text):
    problems = []
    if re.search(r"<script[^>]+\bsrc\s*=", text, re.I) or re.search(r"<link[^>]+href\s*=\s*['\"]?(?:https?:)?//", text, re.I) \
            or re.search(r"@import\s+(?:url\()?['\"]?(?:https?:)?//", text, re.I):
        problems.append("the HTML fetches external assets; the contract requires one self-contained file")
    return problems


def check_portfolio(doc, sidecar, repo_names):
    errors, warnings = [], []
    for key in PORTFOLIO_TOP_LEVEL:
        if key not in doc:
            errors.append(f"portfolio top-level key '{key}' is missing")
    if doc.get("analysis_type") != "portfolio-ara":
        errors.append("portfolio analysis_type must be 'portfolio-ara'")
    if sidecar.get("analysis_type") != "portfolio-ara" or sidecar.get("td_version") != "portfolio-agentic-readiness":
        errors.append("portfolio metadata sidecar must carry analysis_type portfolio-ara and td_version portfolio-agentic-readiness")
    if sidecar.get("portfolio_name_source") not in ("supplied", "derived_from_workdir", "default"):
        errors.append("portfolio metadata sidecar needs portfolio_name_source (supplied, derived_from_workdir or default)")
    names = {r.get("repo_name") for r in doc.get("repositories") or [] if isinstance(r, dict)}
    if names != set(repo_names):
        errors.append(f"portfolio repositories {sorted(n for n in names if n)} differ from the planned ones {sorted(repo_names)}")
    return errors, warnings


def validate(run):
    plan_doc = read_json(run / STAGE_DIR / "plan.json")
    repos, problems_total = [], 0
    for repo in plan_doc["repositories"]:
        out = Path(repo["output_dir"])
        entry = {"name": repo["name"], "errors": [], "warnings": []}
        files = {k: out / v for k, v in repo["files"].items()}
        for kind, path in files.items():
            if not path.is_file():
                entry["errors"].append(f"missing artifact {path.name}")
        if files["json"].is_file():
            try:
                doc = read_json(files["json"])
                sidecar = read_json(files["metadata"]) if files["metadata"].is_file() else None
                errors, warnings = check_report(doc, sidecar, repo["name"])
                entry["errors"] += errors
                entry["warnings"] += warnings
                entry["tier"] = (doc.get("classification") or {}).get("tier")
            except ValueError as exc:
                entry["errors"].append(f"{files['json'].name} is not valid JSON: {exc}")
        if files["html"].is_file():
            entry["errors"] += check_html(files["html"].read_text(encoding="utf-8"))
        for path in files.values():
            if path.is_file():
                left = leftover_secrets(path.read_text(encoding="utf-8"))
                if left:
                    entry["errors"].append(f"{path.name} still holds secret-looking values ({', '.join(left)}); run ara.py redact")
        problems_total += len(entry["errors"])
        repos.append(entry)
    portfolio = None
    if plan_doc.get("portfolio"):
        p = plan_doc["portfolio"]
        out = Path(p["output_dir"])
        files = {k: out / v for k, v in p["files"].items()}
        portfolio = {"name": p["portfolio_name"], "errors": [f"missing artifact {f.name}" for f in files.values() if not f.is_file()], "warnings": []}
        if files["json"].is_file() and files["metadata"].is_file():
            try:
                errors, warnings = check_portfolio(read_json(files["json"]), read_json(files["metadata"]), [r["name"] for r in plan_doc["repositories"]])
                portfolio["errors"] += errors
                portfolio["warnings"] += warnings
            except ValueError as exc:
                portfolio["errors"].append(f"portfolio JSON is not valid: {exc}")
        if files["html"].is_file():
            portfolio["errors"] += check_html(files["html"].read_text(encoding="utf-8"))
        problems_total += len(portfolio["errors"])
    doc = {"schema_version": "1.0", "status": "fail" if problems_total else "pass", "errors": problems_total,
           "repositories": repos, "portfolio": portfolio}
    write_json(run / STAGE_DIR / "schema-check.json", doc)
    return doc


# --------------------------------------------------------------------------------------------------------------------
# Account corroboration
# --------------------------------------------------------------------------------------------------------------------
def as_is_dir(run):
    return run / "03-as-is-enriched" if (run / "03-as-is-enriched/inventory.json").is_file() else run / "03-as-is"


def raw_evidence(root, calls, evidence_id):
    call = calls.get(evidence_id) or {}
    if call.get("status") != "ok" or not call.get("raw_path"):
        return None
    path = (root / call["raw_path"]).resolve()
    if not path.is_relative_to(root.resolve()) or not path.is_file():
        return None
    try:
        return read_json(path)
    except ValueError:
        return None


def has_key(value, key):
    if isinstance(value, dict):
        return key in value or any(has_key(v, key) for v in value.values())
    if isinstance(value, list):
        return any(has_key(v, key) for v in value)
    return False


def extra_checks(kind, run, checks):
    """Account signals the review rules do not judge on their own, read from evidence the run already holds."""
    root = as_is_dir(run)
    try:
        manifest = read_json(root / "collection-manifest.json")
        inventory = read_json(root / "inventory.json")
    except (OSError, ValueError):
        return []
    calls = {c["id"]: c for c in manifest.get("calls", [])}
    out = []
    if kind == "waf_rate_rules":
        for c in checks:
            if c["rule_id"] != "SEC_WAF" or c["status"] != "PASS":
                continue
            for eid in c.get("evidence_ids") or []:
                if (calls.get(eid) or {}).get("operation") != "get-web-acl-for-resource":
                    continue
                data = raw_evidence(root, calls, eid) or {}
                acl = data.get("WebACL") or {}
                rated = has_key(acl.get("Rules") or [], "RateBasedStatement")
                out.append({"source": "waf_rate_rules", "resource_id": c.get("resource_id"), "status": "PASS" if rated else "WARN",
                            "evidence_ids": [eid], "observation": f"Web ACL {acl.get('Name') or '?'} on this load balancer "
                            + ("has a rate-based rule." if rated else "has no rate-based rule, so it does not limit request rates.")})
    elif kind == "lambda_tracing":
        scope_ids = None
        if (root / "scope-resources.json").is_file():
            try:
                scope_ids = {r["id"] for r in read_json(root / "scope-resources.json").get("resources", [])}
            except (ValueError, KeyError):
                scope_ids = None
        for r in inventory.get("resources", []):
            if r.get("type") != "lambda.function" or (scope_ids is not None and r["id"] not in scope_ids):
                continue
            mode = ((r.get("attributes") or {}).get("TracingConfig") or {}).get("Mode")
            out.append({"source": "lambda_tracing", "resource_id": r["id"], "status": "PASS" if mode == "Active" else "WARN",
                        "evidence_ids": list(r.get("evidence_ids") or []),
                        "observation": f"Lambda function {r.get('name')}: X-Ray tracing {mode or 'not set'}."})
    return out


def repo_verdict(doc, qid):
    for f in doc.get("findings") or []:
        if f.get("question_id") == qid:
            sev = (f.get("ara_metadata") or {}).get("native_severity")
            return {"verdict": "gap", "native_severity": sev, "title": f.get("title"), "evidence": f.get("evidence")}
    for e in doc.get("evaluations") or []:
        if e.get("question_id") == qid:
            status = e.get("status")
            return {"verdict": "pass" if status == "pass" else ("na" if status == "na" else "not_evaluated"), "native_severity": None,
                    "title": e.get("title"), "evidence": None, "reason": e.get("reason")}
    return {"verdict": "missing", "native_severity": None, "title": None, "evidence": None}


def combine(repo, account):
    if account == "unknown":
        return "not checkable"
    if repo["verdict"] not in ("gap", "pass"):
        return "not checkable"
    if repo["verdict"] == "gap":
        return "resolved by account" if account == "pass" else "confirmed"
    return "confirmed" if account == "pass" else "conflicts"


def corroborate(run):
    plan_doc = read_json(run / STAGE_DIR / "plan.json")
    mapping = read_json(SKILL_DIR / "assets/corroboration.json")["questions"]
    findings = read_json(run / "04-review/findings.json")
    checks = findings.get("checks") or []
    bank = question_bank()
    account = {}
    for qid, spec in mapping.items():
        related = [c for c in checks if c["rule_id"] in spec.get("rules", [])]
        extras = extra_checks(spec["extra"], run, checks) if spec.get("extra") else []
        judged = [c for c in related if c["status"] in ("PASS", "FAIL", "WARN")] + extras
        if not judged:
            status = "unknown"
        elif any(c["status"] in ("FAIL", "WARN") for c in judged):
            status = "gap"
        else:
            status = "pass"
        evidence = list(dict.fromkeys(e for c in judged for e in c.get("evidence_ids") or []))
        account[qid] = {"status": status, "finding_ids": [c["id"] for c in related if c["status"] in ("PASS", "FAIL", "WARN")],
                        "open_finding_ids": [c["id"] for c in related if c["status"] == "UNKNOWN"],
                        "signals": [{k: x.get(k) for k in ("source", "resource_id", "status", "observation", "evidence_ids")} for x in extras],
                        "gaps": [c.get("observation") for c in judged if c["status"] in ("FAIL", "WARN")][:6],
                        "evidence_ids": evidence}
    rows = []
    for repo in plan_doc["repositories"]:
        path = Path(repo["output_dir"]) / repo["files"]["json"]
        doc = read_json(path) if path.is_file() else {}
        for qid, spec in mapping.items():
            verdict = repo_verdict(doc, qid)
            acc = account[qid]
            rows.append({"repository": repo["name"], "question_id": qid, "question": bank.get(qid) or verdict.get("title"),
                         "topic": spec["topic"], "repository_verdict": verdict, "repository_evidence_level": "source_declared",
                         "account": dict(acc, evidence=spec["account_evidence"]), "account_evidence_level": "configuration",
                         "result": combine(verdict, acc["status"]), "limits": spec.get("limits")})
    doc = {"schema_version": "1.0", "run_id": findings.get("run_id"), "account_id": findings.get("account_id"),
           "results": dict(Counter(r["result"] for r in rows)), "rows": rows,
           "note": "The ARA verdict is unchanged; this layer adds what the live account shows for the same question."}
    write_json(run / STAGE_DIR / "corroboration.json", doc)
    return doc


# --------------------------------------------------------------------------------------------------------------------
# Summary for the report
# --------------------------------------------------------------------------------------------------------------------
def summarize(run, schema, corroboration, redactions):
    plan_doc = read_json(run / STAGE_DIR / "plan.json")
    repos = []
    for repo in plan_doc["repositories"]:
        out = Path(repo["output_dir"])
        doc = read_json(out / repo["files"]["json"])
        meta, cls = doc.get("metadata") or {}, doc.get("classification") or {}
        blockers = [{"question_id": f["question_id"], "title": f.get("title"), "category_display": f.get("category_display"),
                     "evidence": f.get("evidence")} for f in doc.get("findings") or [] if (f.get("ara_metadata") or {}).get("native_severity") == "BLOCKER"]
        repos.append({"name": repo["name"], "repo_type": meta.get("repo_type"), "agent_scope": meta.get("agent_scope"),
                      "service_archetype": meta.get("service_archetype"), "analysis_date": meta.get("analysis_date"),
                      "tier": cls.get("tier"), "sub_qualifier": cls.get("sub_qualifier"), "rule_matched": cls.get("rule_matched"),
                      "counts": {k: cls.get(k) for k in ("blocker_count", "risk_safety_count", "risk_quality_count", "info_count")} | {"findings": len(doc.get("findings") or [])},
                      "blockers": sorted(blockers, key=lambda b: b["question_id"]),
                      "reports": {k: str((out / v).relative_to(run)) for k, v in repo["files"].items()}})
    portfolio = None
    if plan_doc.get("portfolio"):
        p = plan_doc["portfolio"]
        out = Path(p["output_dir"])
        pdoc = read_json(out / p["files"]["json"])
        cross = [c.get("question_id") for c in pdoc.get("cross_cutting_findings") or [] if isinstance(c, dict)]
        portfolio = {"name": p["portfolio_name"], "summary": pdoc.get("summary"), "cross_cutting_question_ids": [c for c in cross if c],
                     "reports": {k: str((out / v).relative_to(run)) for k, v in p["files"].items()}}
    findings = read_json(run / "04-review/findings.json")
    doc = {"schema_version": "1.0", "run_id": findings.get("run_id"), "account_id": findings.get("account_id"),
           "upstream": plan_doc["upstream"], "repositories": repos, "portfolio": portfolio,
           "schema_check": schema["status"], "redactions": redactions["total"],
           "corroboration": corroboration["rows"], "corroboration_results": corroboration["results"]}
    write_json(run / STAGE_DIR / SUMMARY, doc)
    return doc


def finish(run):
    if (run / STAGE_DIR / SUMMARY).exists():
        (run / STAGE_DIR / SUMMARY).unlink()
    redactions = redact(run)
    schema = validate(run)
    if schema["status"] != "pass":
        return {"status": "schema_check_failed", "schema_check": str(run / STAGE_DIR / "schema-check.json"),
                "errors": [f"{r['name']}: {e}" for r in schema["repositories"] for e in r["errors"]]
                + [f"portfolio: {e}" for e in (schema.get("portfolio") or {}).get("errors", [])]}
    corroboration = corroborate(run)
    summary = summarize(run, schema, corroboration, redactions)
    return {"status": "complete", "summary": str(run / STAGE_DIR / SUMMARY), "redactions": redactions["total"],
            "tiers": {r["name"]: r["tier"] for r in summary["repositories"]}, "corroboration": corroboration["results"]}


# --------------------------------------------------------------------------------------------------------------------
# Compare two runs of the same repository (for example AWS Transform against this toolkit)
# --------------------------------------------------------------------------------------------------------------------
def outcomes(doc):
    out = {}
    for f in doc.get("findings") or []:
        out[f["question_id"]] = (f.get("ara_metadata") or {}).get("native_severity") or "finding"
    for e in doc.get("evaluations") or []:
        out.setdefault(e["question_id"], e.get("status"))
    return out


def compare(reference, candidate):
    a, b = outcomes(reference), outcomes(candidate)
    blockers = lambda o: sorted(q for q, v in o.items() if v == "BLOCKER")  # noqa: E731
    diffs = [{"question_id": q, "reference": a.get(q), "candidate": b.get(q)} for q in sorted(set(a) | set(b)) if a.get(q) != b.get(q)]
    ta, tb = (reference.get("classification") or {}).get("tier"), (candidate.get("classification") or {}).get("tier")
    return {"tier": {"reference": ta, "candidate": tb, "match": ta == tb},
            "blockers": {"reference": blockers(a), "candidate": blockers(b), "match": blockers(a) == blockers(b),
                         "only_reference": sorted(set(blockers(a)) - set(blockers(b))), "only_candidate": sorted(set(blockers(b)) - set(blockers(a)))},
            "questions_compared": len(set(a) | set(b)), "differences": diffs}


def compare_markdown(result):
    lines = [f"- Tier: {result['tier']['reference']} / {result['tier']['candidate']} ({'match' if result['tier']['match'] else 'differs'})",
             f"- BLOCKERs: {', '.join(result['blockers']['reference']) or 'none'} / {', '.join(result['blockers']['candidate']) or 'none'}"
             f" ({'match' if result['blockers']['match'] else 'differs'})",
             f"- Questions with a different outcome: {len(result['differences'])} of {result['questions_compared']}", "",
             "| Question | Reference | Candidate |", "|---|---|---|"]
    lines += [f"| {d['question_id']} | {d['reference']} | {d['candidate']} |" for d in result["differences"]]
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("plan", "redact", "validate", "corroborate", "finish"):
        p = sub.add_parser(name)
        p.add_argument("--run-dir", type=Path, required=True)
    cr = sub.add_parser("check-report", help="schema check of one ARA JSON")
    cr.add_argument("report", type=Path)
    cr.add_argument("--sidecar", type=Path)
    cp = sub.add_parser("compare")
    cp.add_argument("--reference", type=Path, required=True)
    cp.add_argument("--candidate", type=Path, required=True)
    cp.add_argument("--markdown", action="store_true")
    args = parser.parse_args()
    if args.command == "check-report":
        sidecar = args.sidecar or args.report.with_name(args.report.name.replace(".json", ".metadata.json"))
        errors, warnings = check_report(read_json(args.report), read_json(sidecar) if sidecar.is_file() else None)
        print(json.dumps({"status": "fail" if errors else "pass", "errors": errors, "warnings": warnings}, ensure_ascii=False, indent=2))
        return 1 if errors else 0
    if args.command == "compare":
        result = compare(read_json(args.reference), read_json(args.candidate))
        print(compare_markdown(result) if args.markdown else json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    run = args.run_dir.resolve()
    if args.command == "plan":
        doc = plan(run)
        print(json.dumps({"status": "planned", "plan": str(run / STAGE_DIR / "plan.json"), "repositories": [r["name"] for r in doc["repositories"]],
                          "portfolio": bool(doc["portfolio"]), "upstream_commit": doc["upstream"]["commit"]}))
        return 0
    if args.command == "redact":
        doc = redact(run)
        print(json.dumps({"status": "redacted", "masked_values": doc["total"], "files": len(doc["files"])}))
        return 0
    if args.command == "validate":
        doc = validate(run)
        print(json.dumps({"status": doc["status"], "errors": doc["errors"], "schema_check": str(run / STAGE_DIR / "schema-check.json")}))
        return 0 if doc["status"] == "pass" else 1
    if args.command == "corroborate":
        doc = corroborate(run)
        print(json.dumps({"status": "written", "results": doc["results"]}))
        return 0
    result = finish(run)
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result["status"] == "complete" else 1


if __name__ == "__main__":
    sys.exit(main())
