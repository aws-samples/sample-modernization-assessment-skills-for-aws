#!/usr/bin/env python3
"""Optional agentic readiness (ARA) stage: the 43 ARA questions answered from the live account and the workload's
repositories, with the ARA tier rules, in the ARA output contract.

The question set, severities, priorities and tier rules are the AWS Transform managed Agentic Readiness Analysis
definition, vendored unmodified under assets/upstream/ (sync_upstream.py). Unlike a repository-only ARA run, the
account is a primary input: what stage 3 collected and stage 4 judged answers the questions the account can answer
(identity at the edge, IAM scoping, secrets, audit logs, rate limits, tracing, alarms, IaC, rollback, encryption).
Repositories (local checkouts named with `ara <path>`, and the workload's CodeCommit repositories read by
fetch_sources.py) are analysed with the vendored definition itself and answer the questions only source can answer.

  ara.py plan     --run-dir RUN    # 04-agentic-readiness/plan.json: repository runs (local and fetched), workload report
  ara.py finish   --run-dir RUN    # redact, check the repository bundles, write the workload ARA report and the summary
  ara.py redact | validate --run-dir RUN
  ara.py check-report FILE.json [--sidecar F]
  ara.py compare --reference A.json --candidate B.json [--markdown]

The workload report is services/<workload>/agentic-readiness-analysis/<workload>-ara-report.{md,json,html} with its
metadata sidecar. Each finding's `evidence` names the resource (ARN or inventory ID) with the evidence IDs behind it,
or the repository file and lines. Questions that only source can answer and no repository answered are recorded as
`not_evaluated_source` (an extension of the evaluation statuses), counted in `metadata.coverage`, and make the tier a
lower bound: the report says that a repository is needed for them. No AWS calls. Python stdlib only.
"""
import argparse
from collections import Counter
from datetime import datetime, timezone
import html as htmllib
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
RANK = {"INFO": 0, "RISK-QUALITY": 1, "RISK-SAFETY": 2, "BLOCKER": 3}
UNIFIED = {"BLOCKER": "High", "RISK-SAFETY": "High", "RISK-QUALITY": "Medium", "INFO": "Low"}
EVAL_STATUS = ("pass", "na", "not_evaluated_extended", "not_evaluated_archetype")
ACCOUNT_EVAL_STATUS = EVAL_STATUS + ("not_evaluated_source",)
CONDITIONAL = ("API-Q4", "STATE-Q1", "AUTH-Q6", "DATA-Q1", "DATA-Q2")
# Read-only resolution of the conditional and scope-calibrated questions (02-question-bank.md, each question's ⚡ block).
READ_ONLY = {"API-Q4": "INFO", "STATE-Q1": "RISK-SAFETY", "AUTH-Q6": "RISK-SAFETY", "DATA-Q1": "RISK-SAFETY", "DATA-Q2": "RISK-SAFETY",
             "STATE-Q3": "INFO", "STATE-Q6": "INFO", "HITL-Q1": "INFO", "HITL-Q2": "INFO"}
FINDING_FIELDS = ("question_id", "category", "category_display", "category_id", "title", "description", "gap",
                  "recommendation", "severity", "priority", "effort", "phase", "evidence")
TOP_LEVEL = ("repo_name", "metadata", "classification", "counts", "findings", "evaluations", "remediation_roadmap", "recommended_actions")
PORTFOLIO_TOP_LEVEL = ("analysis_type", "metadata", "summary", "filter_vocab", "executive_dashboard", "repositories", "findings",
                       "cross_cutting_findings", "remediation_roadmap", "recommended_actions", "portfolio_level_findings", "dependency_map")
TIERS = ("Agent-Ready", "Pilot-Ready", "Remediation Required", "Not Agent-Integrable")
SECTIONS = {"API": "API Surface", "AUTH": "Authentication & Authorization", "STATE": "State Management", "HITL": "Human-in-the-Loop",
            "DATA": "Data Accessibility", "DISC": "Discovery & Documentation", "OBS": "Observability", "ENG": "Engineering Maturity"}
SECTION_ORDER = list(SECTIONS)
RULES_MATCHED = {("Agent-Ready", None): "0 BLOCKER, 0 RISK-SAFETY → Agent-Ready",
                 ("Pilot-Ready", None): "0 BLOCKER, 1-2 RISK-SAFETY → Pilot-Ready",
                 ("Pilot-Ready", "Pilot-Ready (Safety Concerns)"): "0 BLOCKER, ≥3 RISK-SAFETY → Pilot-Ready (Safety Concerns)",
                 ("Remediation Required", None): "1-2 BLOCKER → Remediation Required",
                 ("Not Agent-Integrable", None): "≥3 BLOCKER → Not Agent-Integrable"}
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
    return {q: v["title"] for q, v in question_details().items()}


def question_details():
    """question_id -> {title, native (base severity), kind (fixed, conditional, scope)} from the question bank headers."""
    text = (ARA_DEF / "references/02-question-bank.md").read_text(encoding="utf-8")
    out = {}
    for qid, title, rest in re.findall(r"^#### ([A-Z]+-Q\d+): (.+?) — (.+)$", text, re.M):
        native = rest.split()[0]
        kind = "conditional" if "Conditional" in rest else ("scope" if "Scope-Calibrated" in rest else "fixed")
        out[qid] = {"title": title.strip(), "native": native, "kind": kind}
    return out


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


def resolved_severity(qid, details, scope):
    """The native severity of a finding on qid for this agent scope, by the question bank's conditional rules."""
    d = details[qid]
    if d["kind"] in ("conditional", "scope") and scope != "write-enabled":
        return READ_ONLY[qid]
    return d["native"]


# --------------------------------------------------------------------------------------------------------------------
# Plan
# --------------------------------------------------------------------------------------------------------------------
def scope_record(run):
    scope = read_json(run / "scope.json")
    record = scope.get("agentic_readiness")
    if not record or not record.get("enabled"):
        raise SystemExit("scope.json has no agentic_readiness record: the start option `ara` was not given")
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


def planned_repositories(run, record):
    """Local checkouts from scope.json and CodeCommit repositories fetch_sources.py read into the run, by name."""
    repos = [dict(r, origin="local") for r in record.get("repositories") or []]
    sources = run / STAGE_DIR / "sources/sources.json"
    others = []
    if sources.is_file():
        doc = read_json(sources)
        names = {r["name"] for r in repos}
        for r in doc.get("repositories") or []:
            if r.get("status") == "fetched" and r["name"] not in names:
                repos.append({"name": r["name"], "path": r["path"], "origin": "codecommit", "repository": r["repository"], "commit": r.get("commit")})
        others = doc.get("needs_local_checkout") or []
    return repos, others


def plan(run):
    scope, record = scope_record(run)
    stage = run / STAGE_DIR
    workload = slug(scope.get("workload_name") or run.parent.name)
    context = record.get("context") or f"Repository of the AWS workload {workload} ({', '.join(scope.get('regions') or [])})."
    found, others = planned_repositories(run, record)
    if found and record.get("consented") is not True:
        raise SystemExit("agentic_readiness.consented is not true: the person did not agree to source reading in the scope interview")
    repos = []
    for repo in found:
        path = Path(repo["path"])
        if not path.is_dir():
            raise SystemExit(f"repository path {path} is not a readable directory")
        out = stage / "services" / repo["name"] / "agentic-readiness-analysis"
        fields = {"repo_type": repo.get("repo_type"), "agent_scope": repo.get("agent_scope") or record.get("agent_scope"),
                  "context": repo.get("context") or context, "tags": ["moda-skill", workload]}
        repos.append({"name": repo["name"], "path": str(path), "origin": repo["origin"], "repository": repo.get("repository"),
                      "commit": repo.get("commit"), "output_dir": str(out), "work_dir": str(run / ".work/ara" / repo["name"]),
                      "files": {k: f"{repo['name']}-ara-report.{k}" for k in ("md", "json", "html")} | {"metadata": f"{repo['name']}-ara-report.metadata.json"},
                      "additional_plan_context": yaml_block(fields)})
    if workload in {r["name"] for r in repos}:
        raise SystemExit(f"a repository is named like the workload ({workload}); give the checkout another folder name")
    portfolio = None
    if len(repos) >= 2:
        name = workload + "-repositories"
        inventory = [{"name": r["name"], "path": f"services/{r['name']}", "repo_type": rec.get("repo_type"),
                      "agent_scope": rec.get("agent_scope") or record.get("agent_scope")} for r, rec in zip(repos, found)]
        portfolio = {"portfolio_name": name, "portfolio_root": str(stage), "output_dir": str(stage / "agentic-readiness-analysis"),
                     "work_dir": str(run / ".work/ara" / name),
                     "files": {k: f"{name}-portfolio-ara-report.{k}" for k in ("md", "json", "html")} | {"metadata": f"{name}-portfolio-ara-report.metadata.json"},
                     "additional_plan_context": yaml_block({"portfolio_name": name, "context": f"Repositories of the AWS workload {workload}.",
                                                            "service_inventory": inventory})}
    lock = read_json(UPSTREAM / "lock.json")
    out = stage / "services" / workload / "agentic-readiness-analysis"
    doc = {"schema_version": "2.0", "workload": workload, "upstream": {"repository": lock["repository"], "commit": lock["commit"]},
           "definition": str(ARA_DEF / "SKILL.md"), "portfolio_definition": str(UPSTREAM / "portfolio-agentic-readiness-analysis/SKILL.md"),
           "repositories": repos, "portfolio": portfolio, "needs_local_checkout": others,
           "workload_report": {"name": workload, "output_dir": str(out),
                               "files": {k: f"{workload}-ara-report.{k}" for k in ("md", "json", "html")} | {"metadata": f"{workload}-ara-report.metadata.json"}}}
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
        allowed = ACCOUNT_EVAL_STATUS if meta.get("evidence_mode") == "account" else EVAL_STATUS
        if e.get("status") not in allowed:
            errors.append(f"evaluation {qid} status must be one of {', '.join(allowed)}")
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
# Account evidence
# --------------------------------------------------------------------------------------------------------------------
def as_is_dir(run):
    return run / "03-as-is-enriched" if (run / "03-as-is-enriched/inventory.json").is_file() else run / "03-as-is"


class Account:
    """The run's enriched snapshot and review findings, restricted to the workload scope."""

    def __init__(self, run):
        self.root = as_is_dir(run)
        self.inventory = read_json(self.root / "inventory.json")
        self.manifest = read_json(self.root / "collection-manifest.json")
        self.calls = {c["id"]: c for c in self.manifest.get("calls", [])}
        path = self.root / "scope-resources.json"
        self.scope = {r["id"] for r in read_json(path).get("resources", [])} if path.is_file() else None
        self.resources = [r for r in self.inventory.get("resources", []) if self.scope is None or r["id"] in self.scope]
        self.by_id = {r["id"]: r for r in self.inventory.get("resources", [])}
        self.findings = read_json(run / "04-review/findings.json")
        self.checks = self.findings.get("checks") or []

    def typed(self, *types):
        return [r for r in self.resources if r.get("type") in types]

    def raw(self, call_id):
        call = self.calls.get(call_id) or {}
        if call.get("status") != "ok" or not call.get("raw_path"):
            return None
        path = (self.root / call["raw_path"]).resolve()
        if not path.is_relative_to(self.root.resolve()) or not path.is_file():
            return None
        try:
            return read_json(path)
        except ValueError:
            return None

    def ok_calls(self, service, operation):
        return [c for c in self.calls.values() if c.get("service") == service and c.get("operation") == operation and c.get("status") == "ok"]

    def arn(self, resource_id):
        r = self.by_id.get(resource_id) or {}
        a = r.get("attributes") or {}
        for key in ("Arn", "ARN", "arn", "LoadBalancerArn", "DBClusterArn", "DBInstanceArn", "TrailARN", "AlarmArn", "TopicArn",
                    "serviceArn", "clusterArn", "FunctionArn", "repositoryArn", "Arn"):
            if isinstance(a.get(key), str) and a[key].startswith("arn:"):
                return a[key]
        native = r.get("native_id")
        return native if isinstance(native, str) and native.startswith("arn:") else resource_id


def has_key(value, key):
    if isinstance(value, dict):
        return key in value or any(has_key(v, key) for v in value.values())
    if isinstance(value, list):
        return any(has_key(v, key) for v in value)
    return False


def in_scope(acc, call):
    """The in-scope resource a supplementary call was made for, or None."""
    for rid in call.get("resource_ids") or []:
        if acc.scope is None or rid in acc.scope:
            return acc.by_id.get(rid) or {"id": rid, "name": rid}
    return None


def api_stages(acc):
    """(call, API resource, stage) for every collected API Gateway stage of an in-scope API."""
    out = []
    for call in acc.ok_calls("apigateway", "get-stages") + acc.ok_calls("apigatewayv2", "get-stages"):
        api = in_scope(acc, call)
        if api is None:
            continue
        data = acc.raw(call["id"]) or {}
        out += [(call, api, st) for st in data.get("item") or data.get("Items") or []]
    return out


def stage_throttle(stage):
    """'rate R/s, burst B' when the stage sets throttling (REST method settings or HTTP API default route), else None."""
    settings = list((stage.get("methodSettings") or {}).values()) + [stage.get("DefaultRouteSettings") or {}] + list((stage.get("RouteSettings") or {}).values())
    for m in settings:
        rate = m.get("throttlingRateLimit", m.get("ThrottlingRateLimit"))
        burst = m.get("throttlingBurstLimit", m.get("ThrottlingBurstLimit"))
        if rate not in (None, -1, -1.0) and rate is not False:
            return f"rate {rate}/s, burst {burst}"
    return None


def signal(kind, acc):
    """A list of {status PASS|WARN, resource_id, evidence_ids, observation} for one account fact."""
    out = []

    def add(status, r, observation, evidence=None):
        out.append({"status": status, "resource_id": r["id"] if r else None, "evidence_ids": list(evidence if evidence is not None else (r or {}).get("evidence_ids") or []),
                    "observation": observation})
    if kind == "apigateway_api":
        for r in acc.typed("apigateway.rest-api", "apigatewayv2.api"):
            add("PASS", r, f"API Gateway API {r.get('name')} is in scope; its definition can be exported (apigateway get-export).")
    elif kind == "async_services":
        for r in acc.typed("sqs.queue", "stepfunctions.state-machine"):
            add("PASS", r, f"{r['type'].split('.')[0].upper() if r['type'].startswith('sqs') else 'Step Functions'} {r.get('name')} gives an asynchronous path.")
    elif kind == "event_services":
        for r in acc.typed("sns.topic", "events.rule", "sqs.queue", "kinesis.stream"):
            add("PASS", r, f"{r['type']} {r.get('name')} can carry state-change events.")
    elif kind == "rate_limit_edge":
        for c in acc.checks:
            if c["rule_id"] in ("SEC_WAF", "CLOUDFRONT_WAF") and c["status"] == "PASS":
                for eid in c.get("evidence_ids") or []:
                    if (acc.calls.get(eid) or {}).get("operation") != "get-web-acl-for-resource":
                        continue
                    acl = (acc.raw(eid) or {}).get("WebACL") or {}
                    rated = has_key(acl.get("Rules") or [], "RateBasedStatement")
                    add("PASS" if rated else "WARN", acc.by_id.get(c.get("resource_id")),
                        f"Web ACL {acl.get('Name') or '?'} " + ("has a rate-based rule." if rated else "has no rate-based rule, so it does not limit request rates."), [eid])
        for call in acc.ok_calls("apigateway", "get-usage-plans"):
            plans = (acc.raw(call["id"]) or {}).get("items") or []
            if any(p.get("throttle") for p in plans):
                add("PASS", None, "API Gateway usage plans set throttling limits.", [call["id"]])
        for call, api, stage in api_stages(acc):
            limit = stage_throttle(stage)
            add("PASS" if limit else "WARN", api, f"API Gateway {api.get('name')} stage {stage.get('stageName') or stage.get('StageName')}: "
                + (f"throttling {limit}." if limit else "no stage throttling set; only the account-level default applies."), [call["id"]])
    elif kind == "edge_authentication":
        for call in acc.ok_calls("elbv2", "describe-rules") + acc.ok_calls("elbv2", "describe-listeners"):
            data = acc.raw(call["id"]) or {}
            items = data.get("Rules") or data.get("Listeners") or []
            actions = [a for item in items for a in (item.get("Actions") or item.get("DefaultActions") or [])]
            ids = [i for i in call.get("resource_ids") or [] if acc.scope is None or i in acc.scope]
            if not ids and call.get("resource_ids") is not None:
                continue
            lb = acc.by_id.get(ids[0]) if ids else None
            if any(a.get("Type") in ("authenticate-cognito", "authenticate-oidc") for a in actions):
                add("PASS", lb, f"Load balancer {lb.get('name') if lb else '?'} authenticates callers (authenticate-cognito / authenticate-oidc).", [call["id"]])
            elif lb and actions:
                add("WARN", lb, f"Load balancer {lb.get('name')} forwards requests without an authenticate action; any identity check is left to the application.", [call["id"]])
        for r in acc.typed("cognito.user-pool"):
            add("PASS", r, f"Cognito user pool {r.get('name')} can issue machine identities (app clients).")
        for call in acc.ok_calls("apigateway", "get-authorizers") + acc.ok_calls("apigatewayv2", "get-authorizers"):
            api = in_scope(acc, call)
            if api is None:
                continue
            data = acc.raw(call["id"]) or {}
            kinds = sorted({a.get("type") or a.get("AuthorizerType") for a in (data.get("items") or data.get("Items") or []) if a.get("type") or a.get("AuthorizerType")})
            add("PASS" if kinds else "WARN", api, f"API Gateway {api.get('name')}: " + (f"authorizers {', '.join(kinds)}." if kinds else
                "no authorizer; methods may still use IAM authorization, which is not collected."), [call["id"]])
    elif kind == "revocable_identities":
        for r in acc.typed("cognito.user-pool"):
            add("PASS", r, f"Cognito user pool {r.get('name')}: individual users and app clients can be disabled.")
        for call in acc.ok_calls("apigateway", "get-usage-plans"):
            plans = [p for p in (acc.raw(call["id"]) or {}).get("items") or [] if p.get("apiStages")]
            if plans:
                add("PASS", None, f"API Gateway usage plans ({len(plans)}) bind API keys to stages; a key can be disabled on its own.", [call["id"]])
    elif kind == "data_catalog":
        for r in acc.typed("glue.database"):
            add("PASS", r, f"Glue Data Catalog database {r.get('name')} describes data in the account.")
    elif kind == "tracing":
        for call, api, stage in api_stages(acc):
            if "tracingEnabled" in stage:
                add("PASS" if stage.get("tracingEnabled") else "WARN", api, f"API Gateway {api.get('name')} stage {stage.get('stageName')}: X-Ray tracing "
                    + ("on." if stage.get("tracingEnabled") else "off."), [call["id"]])
        for call in acc.ok_calls("eks", "describe-addon"):
            cluster = in_scope(acc, call)
            name = ((acc.raw(call["id"]) or {}).get("addon") or {}).get("addonName") or ""
            if cluster is not None and re.search(r"(?i)adot|amazon-cloudwatch-observability|opentelemetry", name):
                add("PASS", cluster, f"EKS cluster {cluster.get('name')}: add-on {name} collects traces.", [call["id"]])
        for r in acc.typed("lambda.function"):
            mode = ((r.get("attributes") or {}).get("TracingConfig") or {}).get("Mode")
            add("PASS" if mode == "Active" else "WARN", r, f"Lambda function {r.get('name')}: X-Ray tracing {mode or 'not set'}.")
        for call in acc.ok_calls("ecs", "describe-task-definition"):
            td = (acc.raw(call["id"]) or {}).get("taskDefinition") or {}
            names = " ".join(str(c.get("image", "")) + " " + str(c.get("name", "")) for c in td.get("containerDefinitions") or [])
            ids = [i for i in call.get("resource_ids") or [] if acc.scope is None or i in acc.scope]
            if not ids:
                continue
            sidecar = re.search(r"(?i)xray|aws-otel|opentelemetry|adot|cloudwatch-agent", names)
            svc = acc.by_id.get(ids[0])
            add("PASS" if sidecar else "WARN", svc, f"ECS task definition {td.get('family') or '?'}: " +
                ("runs a tracing sidecar (X-Ray / OpenTelemetry)." if sidecar else "has no X-Ray or OpenTelemetry sidecar."), [call["id"]])
    elif kind == "custom_metrics":
        for call in acc.ok_calls("cloudwatch", "list-metrics"):
            spaces = {m.get("Namespace") for m in (acc.raw(call["id"]) or {}).get("Metrics") or []}
            custom = sorted(s for s in spaces if s and not s.startswith("AWS/"))
            if custom:
                add("PASS", None, "Custom metric namespaces: " + ", ".join(custom[:5]) + ".", [call["id"]])
    elif kind == "encryption_at_rest":
        for r in acc.typed("elasticache.replication-group"):
            on = (r.get("attributes") or {}).get("AtRestEncryptionEnabled")
            add("PASS" if on else "WARN", r, f"ElastiCache {r.get('name')}: encryption at rest {'on' if on else 'off'}.")
        for r in acc.typed("s3.bucket"):
            for eid in r.get("evidence_ids") or []:
                if (acc.calls.get(eid) or {}).get("operation") == "get-bucket-encryption":
                    rules = ((acc.raw(eid) or {}).get("ServerSideEncryptionConfiguration") or {}).get("Rules") or []
                    algo = ((rules[0] if rules else {}).get("ApplyServerSideEncryptionByDefault") or {}).get("SSEAlgorithm")
                    add("PASS" if algo else "WARN", r, f"S3 bucket {r.get('name')}: default encryption {algo or 'not set'}.", [eid])
    return out


def account_verdict(qid, spec, acc):
    """{status: pass|gap|unknown, checks, signals, evidence_ids, resources, observations} for one question."""
    rules = set(spec.get("rules") or [])
    judged = [c for c in acc.checks if c["rule_id"] in rules and c["status"] in ("PASS", "FAIL", "WARN")]
    open_ = [c for c in acc.checks if c["rule_id"] in rules and c["status"] == "UNKNOWN"]
    signals = [s for kind in spec.get("signals") or [] for s in signal(kind, acc)]
    items = judged + signals
    gaps = [c for c in items if c["status"] in ("FAIL", "WARN")]
    passes = [c for c in items if c["status"] == "PASS"]
    if spec.get("pass_only"):
        gaps = [c for c in gaps if c in judged]
    if spec.get("edge"):
        status = "pass" if passes else ("gap" if gaps else "unknown")
    else:
        status = "gap" if gaps else ("pass" if passes else "unknown")
    chosen = gaps if status == "gap" else (passes if status == "pass" else [])
    evidence = list(dict.fromkeys(e for c in chosen for e in c.get("evidence_ids") or []))
    resources = list(dict.fromkeys(c["resource_id"] for c in chosen if c.get("resource_id")))
    return {"status": status, "finding_ids": [c["id"] for c in judged if c in chosen and c.get("id")],
            "open_finding_ids": [c["id"] for c in open_], "evidence_ids": evidence, "resources": resources,
            "arns": [acc.arn(r) for r in resources], "observations": list(dict.fromkeys(c.get("observation") for c in chosen if c.get("observation")))[:8],
            "recommendations": list(dict.fromkeys(c.get("recommendation") for c in chosen if c.get("recommendation") and c in judged))[:3]}


# --------------------------------------------------------------------------------------------------------------------
# Workload report: account and repositories in one ARA document
# --------------------------------------------------------------------------------------------------------------------
def repo_outcome(doc, qid):
    for f in doc.get("findings") or []:
        if f.get("question_id") == qid:
            return {"verdict": "gap", "native_severity": (f.get("ara_metadata") or {}).get("native_severity"), "finding": f}
    for e in doc.get("evaluations") or []:
        if e.get("question_id") == qid:
            s = e.get("status")
            return {"verdict": "pass" if s == "pass" else ("na" if s == "na" else "not_evaluated"), "reason": e.get("reason")}
    return {"verdict": "missing"}


def resolve_scope(record, repo_docs):
    """The agent scope for the workload: given in the scope, else write-enabled when any repository resolved it so, else
    read-only (the definition's default when the write surface is unknown)."""
    if record.get("agent_scope") in AGENT_SCOPES:
        return record["agent_scope"], "user-provided"
    scopes = {(d.get("metadata") or {}).get("agent_scope") for d in repo_docs.values()}
    if "write-enabled" in scopes:
        return "write-enabled", "inferred from the repositories"
    if scopes & {"read-only"}:
        return "read-only", "inferred from the repositories"
    return "read-only", "default: no repository, so the write surface is unknown"


def workload_document(run, plan_doc, record):
    details = question_details()
    priority, display = contract_tables()
    spec_all = read_json(SKILL_DIR / "assets/account-questions.json")["questions"]
    if set(spec_all) != set(details):
        raise SystemExit("assets/account-questions.json does not cover exactly the vendored question bank")
    acc = Account(run)
    repo_docs = {}
    for repo in plan_doc["repositories"]:
        path = Path(repo["output_dir"]) / repo["files"]["json"]
        repo_docs[repo["name"]] = read_json(path)
    scope, scope_source = resolve_scope(record, repo_docs)
    findings, evaluations, rows, needs_repo = [], [], [], []
    for qid, d in details.items():
        spec = spec_all[qid]
        section = qid.split("-")[0]
        account = account_verdict(qid, spec, acc) if spec["basis"] != "source" else {"status": "not_applicable"}
        repos = {name: repo_outcome(doc, qid) for name, doc in repo_docs.items()}
        repo_gaps = {n: o for n, o in repos.items() if o["verdict"] == "gap"}
        repo_pass = [n for n, o in repos.items() if o["verdict"] == "pass"]
        repo_na = [n for n, o in repos.items() if o["verdict"] == "na"]
        sources = []
        if spec["basis"] != "source":
            sources.append({"source": "account", "evidence_level": "configuration", "verdict": account["status"],
                            "finding_ids": account["finding_ids"], "evidence_ids": account["evidence_ids"], "resources": account["arns"]})
        for n, o in repos.items():
            ev = (o.get("finding") or {}).get("evidence")
            sources.append({"source": f"repository:{n}", "evidence_level": "source_declared", "verdict": o["verdict"],
                            "native_severity": o.get("native_severity"), "evidence": ev})
        # Combine: a gap on either side is a finding, except where a control at the edge or in the application is
        # enough (edge questions: a pass on either side passes).
        edge_only = spec.get("edge") and not repo_gaps  # no control at the edge proves nothing while the code is unread
        account_decides = spec["basis"] == "account" and account["status"] in ("pass", "gap")
        if account_decides:
            # The control lives in the account (IAM, alarms, IaC coverage, rollback, encryption): what the account shows
            # decides; a repository without that IaC cannot see it.
            outcome = "finding" if account["status"] == "gap" else "pass"
            repo_gaps = {} if outcome == "pass" else repo_gaps
            resolved_gaps = {n: o for n, o in repos.items() if o["verdict"] == "gap"} if outcome == "pass" else {}
        elif spec.get("edge") and (account["status"] == "pass" or repo_pass):
            outcome = "pass"
        elif repo_gaps or (account["status"] == "gap" and not edge_only):
            outcome = "finding"
        elif account["status"] == "pass" or repo_pass:
            outcome = "pass"
        elif repo_na and len(repo_na) == len(repos) and spec["basis"] == "source":
            outcome = "na"
        else:
            outcome = "needs_repository" if spec["basis"] != "account" else "unknown"
        resolved_by_account = (bool(resolved_gaps) if account_decides else bool(repo_gaps)) and outcome == "pass"
        if account_decides and outcome == "pass":
            repo_gaps = resolved_gaps
        row = {"question_id": qid, "title": d["title"], "basis": spec["basis"], "outcome": outcome, "account": account,
               "repositories": {n: {k: v for k, v in o.items() if k != "finding"} for n, o in repos.items()},
               "resolved_by_account": resolved_by_account, "why": spec.get("why")}
        if outcome == "finding":
            sev_list = [] if account_decides else [o["native_severity"] for o in repo_gaps.values() if o.get("native_severity") in RANK]
            if account["status"] == "gap" and not spec.get("edge"):
                sev_list.append(resolved_severity(qid, details, scope))
            native = max(sev_list, key=RANK.get)
            base = max(repo_gaps.values(), key=lambda o: RANK.get(o.get("native_severity"), -1))["finding"] if repo_gaps else None
            if base:
                evidence = dict(base.get("evidence") or {}, file=f"{min(repo_gaps)}/{(base.get('evidence') or {}).get('file') or ''}".rstrip("/"))
            else:
                evidence = {"file": account["arns"][0] if account["arns"] else "account", "lines": None}
            evidence["evidence_ids"] = account.get("evidence_ids") or []
            evidence["resources"] = account.get("arns") or []
            account_text = " ".join(account.get("observations") or [])
            description = " ".join(x for x in [(base or {}).get("description"), ("Account: " + account_text) if account["status"] == "gap" and account_text else None] if x)
            gap = (base or {}).get("gap") or ("The account shows: " + account_text if account_text else d["title"] + " is not in place.")
            recommendation = (base or {}).get("recommendation") or " ".join(account.get("recommendations") or []) or f"Put {d['title'].lower()} in place for the agent-facing surface."
            meta = dict((base or {}).get("ara_metadata") or {})
            meta.update(native_severity=native, safety_impact=native in ("BLOCKER", "RISK-SAFETY"), evidence_sources=sources)
            if qid in CONDITIONAL:
                meta.setdefault("agent_scope", scope)
                meta.setdefault("conditional_resolution", f"Resolved to {native}: agent_scope={scope}")
                meta.setdefault("resolution_reasoning", f"agent_scope {scope} ({scope_source}); " + ("account configuration" if account["status"] == "gap" else "repository analysis") + " shows the gap.")
            if base is None:
                meta["effort_basis"] = "not estimated: the contract requires a value; Medium is a placeholder"
            prio = priority.get(qid, "P2")
            findings.append({"question_id": qid, "category": SECTIONS[section], "category_display": display.get(SECTIONS[section], SECTIONS[section]),
                             "category_id": section, "title": (base or {}).get("title") or d["title"], "description": description or d["title"],
                             "gap": gap, "recommendation": recommendation, "severity": UNIFIED[native], "priority": prio,
                             "effort": (base or {}).get("effort") or "Medium", "phase": (base or {}).get("phase") or {"P0": 1, "P1": 1, "P2": 2, "P3": 3}[prio],
                             "evidence": evidence, "ara_metadata": meta})
            row["native_severity"] = native
        else:
            status = {"pass": "pass", "na": "na", "needs_repository": "not_evaluated_source", "unknown": "not_evaluated_source"}[outcome]
            if outcome == "needs_repository":
                needs_repo.append(qid)
                reason = "Only source code answers this question and no repository was analysed: " + (spec.get("why") or "")
            elif outcome == "unknown":
                needs_repo.append(qid)
                reason = "No judged account evidence (" + (", ".join(account.get("open_finding_ids") or []) or "nothing collected") + ") and no repository answered it."
            elif outcome == "pass":
                reason = ("Account: " + " ".join(account.get("observations") or [])) if account["status"] == "pass" else f"Repository pass: {', '.join(repo_pass)}"
                if resolved_by_account:
                    reason += f" The repository analysis reported a gap ({', '.join(repo_gaps)}); the control is in the account."
            else:
                reason = "Not applicable in every analysed repository."
            evaluations.append({"question_id": qid, "category_id": section, "title": d["title"], "status": status, "reason": reason.strip(),
                                "evidence_sources": sources})
        rows.append(row)
    natives = Counter(f["ara_metadata"]["native_severity"] for f in findings)
    tier, sub = tier_for(natives["BLOCKER"], natives["RISK-SAFETY"])
    unified = Counter(f["severity"] for f in findings)
    judged = len(details) - len(needs_repo)
    lock = read_json(UPSTREAM / "lock.json")
    today = datetime.now(timezone.utc).date().isoformat()
    name = plan_doc["workload_report"]["name"]
    meta = {"analysis_type": "ara", "analysis_date": today, "td_version": "agentic-readiness-analysis",
            "td_version_note": f"vendored at {lock['commit']}; evaluated by moda-skill aws-agentic-readiness from account and repository evidence",
            "evidence_mode": "account", "repo_type": "application", "repo_type_source": "workload (account and repositories)",
            "agent_scope": scope, "agent_scope_source": scope_source, "portfolio_name": plan_doc["workload"],
            "context": f"AWS workload {plan_doc['workload']}: account {acc.inventory.get('account_id')}, {', '.join(acc.inventory.get('regions') or [])}",
            "language": "multiple", "loc": None,
            "tech_stack": {"language": None, "loc": None, "framework": None, "architecture": f"{len(acc.resources)} AWS resources in scope"},
            "coverage": {"questions": len(details), "judged": judged, "needs_repository": needs_repo,
                         "repositories": [{"name": r["name"], "origin": r["origin"], "repository": r.get("repository"), "commit": r.get("commit")} for r in plan_doc["repositories"]],
                         "needs_local_checkout": plan_doc.get("needs_local_checkout") or [],
                         "lower_bound": bool(needs_repo),
                         "note": (f"{len(needs_repo)} of {len(details)} questions need repository source; the tier is a lower bound until a repository is analysed."
                                  if needs_repo else "Every question was judged.")}}
    phases = sorted({f["phase"] for f in findings})
    names = {1: "Blockers", 2: "Safety", 3: "Quality", 4: "Quality"}
    roadmap = {"phases": phases, "items": [{"phase": p, "phase_name": names[p], "findings": [f["question_id"] for f in findings if f["phase"] == p],
                                            "summary": f"{sum(f['phase'] == p for f in findings)} findings in phase {p}."} for p in phases]}
    actions = [{"action": f["title"], "question_ids": [f["question_id"]], "priority": f["priority"], "effort": f["effort"],
                "rationale": f["recommendation"]} for f in findings if f["ara_metadata"]["native_severity"] == "BLOCKER"]
    doc = {"repo_name": name, "metadata": meta,
           "classification": {"tier": tier, "sub_qualifier": sub, "blocker_count": natives["BLOCKER"], "risk_safety_count": natives["RISK-SAFETY"],
                              "risk_quality_count": natives["RISK-QUALITY"], "info_count": natives["INFO"], "high_count": unified["High"],
                              "medium_count": unified["Medium"], "low_count": unified["Low"], "rule_matched": RULES_MATCHED[(tier, sub)],
                              "lower_bound": bool(needs_repo)},
           "counts": {"total": len(findings), "high": unified["High"], "medium": unified["Medium"], "low": unified["Low"]},
           "findings": sorted(findings, key=lambda f: (-RANK[f["ara_metadata"]["native_severity"]], SECTION_ORDER.index(f["category_id"]), f["question_id"])),
           "evaluations": evaluations, "remediation_roadmap": roadmap, "recommended_actions": actions}
    return doc, rows


def esc(value):
    return htmllib.escape("" if value is None else str(value))


def evidence_text(ev):
    if not isinstance(ev, dict) or not ev.get("file"):
        return ""
    text = str(ev["file"]) + (f":{ev['lines']}" if ev.get("lines") else "")
    if ev.get("evidence_ids"):
        text += " (evidence " + ", ".join(ev["evidence_ids"][:6]) + ")"
    return text


def workload_markdown(doc):
    m, c = doc["metadata"], doc["classification"]
    cov = m["coverage"]
    tier = c.get("sub_qualifier") or c["tier"]
    lines = [f"# {doc['repo_name']} - Agentic Readiness Analysis (account and repositories)", "",
             f"- Date {m['analysis_date']} · {m['context']} · agent scope {m['agent_scope']} ({m['agent_scope_source']})",
             f"- Definition: AWS Transform managed Agentic Readiness Analysis ({m['td_version_note']})", "",
             f"## Classification: {tier}" + (" (lower bound)" if c.get("lower_bound") else ""), "",
             f"This workload has {c['blocker_count']} BLOCKER findings and {c['risk_safety_count']} RISK-SAFETY findings: {c['rule_matched']}. "
             f"The readiness profile is {tier}.", "", f"**Coverage.** {cov['judged']} of {cov['questions']} questions judged. {cov['note']}"]
    if cov["needs_repository"]:
        lines += ["", "Questions that need repository source: " + ", ".join(cov["needs_repository"]) + ". "
                  "Name a local checkout with the start option `ara <path>`, or keep the workload's code in CodeCommit, which the stage reads."]
    if cov.get("needs_local_checkout"):
        lines += ["", "Repositories the pipelines name outside CodeCommit (need a local checkout): " +
                  ", ".join(f"{x.get('repository')} ({x.get('provider')})" for x in cov["needs_local_checkout"])]
    lines += ["", "## Findings", "", "| Question | Severity | Title | Evidence |", "|---|---|---|---|"]
    for f in doc["findings"]:
        lines.append(f"| {f['question_id']} | {f['ara_metadata']['native_severity']} | {f['title']} | {evidence_text(f['evidence'])} |".replace("\n", " "))
    lines += ["", "## Detailed findings", ""]
    for f in doc["findings"]:
        lines += [f"### {f['question_id']}: {f['title']} ({f['ara_metadata']['native_severity']})", "", f["description"], "",
                  f"**Gap** {f['gap']}", "", f"**Recommendation** {f['recommendation']}", "", f"Evidence: {evidence_text(f['evidence'])}", "",
                  "Sources: " + "; ".join(f"{s['source']} {s['verdict']}" for s in f["ara_metadata"]["evidence_sources"]), ""]
    lines += ["## Questions without a finding", "", "| Question | Status | Reason |", "|---|---|---|"]
    for e in doc["evaluations"]:
        lines.append(f"| {e['question_id']} | {e['status']} | {e['reason'].replace('|', '/')} |".replace("\n", " "))
    return "\n".join(lines) + "\n"


def workload_html(doc):
    m, c = doc["metadata"], doc["classification"]
    cov = m["coverage"]
    tier = c.get("sub_qualifier") or c["tier"]
    emoji = {"Agent-Ready": "🟢", "Pilot-Ready": "🟡", "Remediation Required": "🟠", "Not Agent-Integrable": "🚫"}.get(c["tier"], "")
    cards = "".join(f'<div class="card"><b>{esc(doc["counts"][k])}</b><span>{esc(label)}</span></div>'
                    for k, label in (("total", "Total findings"), ("high", "High"), ("medium", "Medium"), ("low", "Low")))
    by_dim = Counter(f["category_display"] for f in doc["findings"])
    dims = "".join(f"<tr><td>{esc(name)}</td><td>{by_dim.get(name, 0)}</td></tr>" for name in dict.fromkeys(
        contract_tables()[1].get(SECTIONS[s], SECTIONS[s]) for s in SECTION_ORDER))
    cards_f = "".join(
        f'<article><h3>{esc(f["question_id"])}: {esc(f["title"])} <span class="sev">{esc(f["ara_metadata"]["native_severity"])}</span></h3>'
        f'<p>{esc(f["description"])}</p><p><b>Gap</b> {esc(f["gap"])}</p><p><b>Recommendation</b> {esc(f["recommendation"])}</p>'
        f'<p class="small">Effort {esc(f["effort"])} · Evidence <code>{esc(evidence_text(f["evidence"]))}</code> · Sources '
        + esc("; ".join(f"{s['source']} {s['verdict']}" for s in f["ara_metadata"]["evidence_sources"])) + "</p></article>" for f in doc["findings"])
    evals = "".join(f"<tr><td>{esc(e['question_id'])}</td><td>{esc(e['status'])}</td><td>{esc(e['reason'])}</td></tr>" for e in doc["evaluations"])
    need = (f'<p class="callout"><b>A repository is needed for {len(cov["needs_repository"])} questions</b> ({esc(", ".join(cov["needs_repository"]))}). '
            'The tier is a lower bound until they are analysed: name a local checkout with the start option <code>ara &lt;path&gt;</code>, '
            'or keep the code in CodeCommit, which the stage reads.</p>') if cov["needs_repository"] else ""
    css = ("body{font-family:system-ui,sans-serif;margin:2rem;color:#232F3E}table{border-collapse:collapse;width:100%}td,th{border:1px solid #ddd;padding:4px 8px;"
           "text-align:left;vertical-align:top}.cards{display:flex;gap:1rem}.card{border:1px solid #ddd;padding:.8rem 1.2rem}.card b{display:block;font-size:1.6rem}"
           ".small{font-size:.85rem;color:#545B64}.sev{font-size:.8rem;background:#F2F3F3;padding:2px 6px}.callout{background:#FFF7E6;padding:.6rem 1rem}"
           "article{border-top:1px solid #ddd;padding:.4rem 0}")
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><title>{esc(doc["repo_name"])} - Agentic Readiness Analysis Report</title>'
            f"<style>{css}</style></head><body><h1>{esc(doc['repo_name'])} - Agentic Readiness Analysis Report</h1>"
            f'<p class="small">{esc(m["analysis_date"])} · {esc(m["context"])} · agent scope {esc(m["agent_scope"])} ({esc(m["agent_scope_source"])})</p>'
            f"<h2>Overall analysis: {emoji} {esc(tier)}{' (lower bound)' if c.get('lower_bound') else ''}</h2>"
            f"<p>{esc(c['rule_matched'])}. {cov['judged']} of {cov['questions']} questions judged from the account and the repositories.</p>{need}"
            f'<div class="cards">{cards}</div><h2>Findings by dimension</h2><table><tr><th>Dimension</th><th>Findings</th></tr>{dims}</table>'
            f"<h2>Detailed findings</h2>{cards_f}<h2>Questions without a finding</h2><table><tr><th>Question</th><th>Status</th><th>Reason</th></tr>{evals}</table>"
            f'<footer class="small"><p>Questions, severities and tier rules: AWS Transform managed Agentic Readiness Analysis, vendored unmodified ({esc(m["td_version_note"])}). '
            "Evaluated by moda-skill from read-only account evidence and repository analysis; not an AWS Transform service run.</p></footer></body></html>")


def write_workload(plan_doc, doc):
    spec = plan_doc["workload_report"]
    out = Path(spec["output_dir"])
    out.mkdir(parents=True, exist_ok=True)
    write_json(out / spec["files"]["json"], doc)
    (out / spec["files"]["md"]).write_text(workload_markdown(doc), encoding="utf-8")
    (out / spec["files"]["html"]).write_text(workload_html(doc), encoding="utf-8")
    write_json(out / spec["files"]["metadata"], {k: doc["metadata"][k] for k in ("analysis_type", "analysis_date", "td_version")})
    return out


# --------------------------------------------------------------------------------------------------------------------
# Summary for the report
# --------------------------------------------------------------------------------------------------------------------
def repo_summary(run, repo):
    out = Path(repo["output_dir"])
    doc = read_json(out / repo["files"]["json"])
    meta, cls = doc.get("metadata") or {}, doc.get("classification") or {}
    blockers = [{"question_id": f["question_id"], "title": f.get("title"), "category_display": f.get("category_display"), "evidence": f.get("evidence")}
                for f in doc.get("findings") or [] if (f.get("ara_metadata") or {}).get("native_severity") == "BLOCKER"]
    return {"name": repo["name"], "origin": repo.get("origin"), "repo_type": meta.get("repo_type"), "agent_scope": meta.get("agent_scope"),
            "tier": cls.get("tier"), "sub_qualifier": cls.get("sub_qualifier"), "rule_matched": cls.get("rule_matched"),
            "counts": {k: cls.get(k) for k in ("blocker_count", "risk_safety_count", "risk_quality_count", "info_count")} | {"findings": len(doc.get("findings") or [])},
            "blockers": sorted(blockers, key=lambda b: b["question_id"]),
            "reports": {k: str((out / v).relative_to(run)) for k, v in repo["files"].items()}}


def finish(run):
    _, record = scope_record(run)
    stage = run / STAGE_DIR
    if (stage / SUMMARY).exists():
        (stage / SUMMARY).unlink()
    plan_doc = read_json(stage / "plan.json")
    redactions = redact(run)
    schema = validate(run)
    if schema["status"] != "pass":
        return {"status": "schema_check_failed", "schema_check": str(stage / "schema-check.json"),
                "errors": [f"{r['name']}: {e}" for r in schema["repositories"] for e in r["errors"]]
                + [f"portfolio: {e}" for e in (schema.get("portfolio") or {}).get("errors", [])]}
    doc, rows = workload_document(run, plan_doc, record)
    doc = redact_value(doc, Counter())
    errors, warnings = check_report(doc, {k: doc["metadata"][k] for k in ("analysis_type", "analysis_date", "td_version")}, plan_doc["workload_report"]["name"])
    if errors:
        return {"status": "workload_report_invalid", "errors": errors}
    out = write_workload(plan_doc, doc)
    spec = plan_doc["workload_report"]
    schema["workload"] = {"name": spec["name"], "errors": [], "warnings": warnings}
    write_json(stage / "schema-check.json", schema)
    findings = read_json(run / "04-review/findings.json")
    c = doc["classification"]
    portfolio = None
    if plan_doc.get("portfolio"):
        p = plan_doc["portfolio"]
        pdoc = read_json(Path(p["output_dir"]) / p["files"]["json"])
        cross = [x.get("question_id") for x in pdoc.get("cross_cutting_findings") or [] if isinstance(x, dict)]
        portfolio = {"name": p["portfolio_name"], "cross_cutting_question_ids": [q for q in cross if q],
                     "reports": {k: str((Path(p["output_dir"]) / v).relative_to(run)) for k, v in p["files"].items()}}
    summary = {"schema_version": "2.0", "run_id": findings.get("run_id"), "account_id": findings.get("account_id"),
               "upstream": plan_doc["upstream"], "evidence_mode": "account",
               "workload": {"name": spec["name"], "tier": c["tier"], "sub_qualifier": c.get("sub_qualifier"), "rule_matched": c["rule_matched"],
                            "lower_bound": c.get("lower_bound"), "agent_scope": doc["metadata"]["agent_scope"],
                            "agent_scope_source": doc["metadata"]["agent_scope_source"],
                            "counts": {k: c[k] for k in ("blocker_count", "risk_safety_count", "risk_quality_count", "info_count")} | {"findings": len(doc["findings"])},
                            "coverage": doc["metadata"]["coverage"],
                            "blockers": [{"question_id": f["question_id"], "title": f["title"], "category_display": f["category_display"], "evidence": f["evidence"]}
                                         for f in doc["findings"] if f["ara_metadata"]["native_severity"] == "BLOCKER"],
                            "reports": {k: str((out / v).relative_to(run)) for k, v in spec["files"].items()}},
               "questions": rows, "repositories": [repo_summary(run, r) for r in plan_doc["repositories"]], "portfolio": portfolio,
               "schema_check": "pass", "redactions": redactions["total"],
               "results": dict(Counter(r["outcome"] for r in rows)), "resolved_by_account": [r["question_id"] for r in rows if r["resolved_by_account"]]}
    write_json(stage / SUMMARY, summary)
    return {"status": "complete", "summary": str(stage / SUMMARY), "tier": c["tier"] + (" (lower bound)" if c.get("lower_bound") else ""),
            "blockers": [b["question_id"] for b in summary["workload"]["blockers"]], "judged": doc["metadata"]["coverage"]["judged"],
            "needs_repository": len(doc["metadata"]["coverage"]["needs_repository"]), "results": summary["results"], "redactions": redactions["total"]}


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
    for name in ("plan", "redact", "validate", "finish"):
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
        print(json.dumps({"status": "planned", "plan": str(run / STAGE_DIR / "plan.json"),
                          "repositories": [(r["name"], r["origin"]) for r in doc["repositories"]], "portfolio": bool(doc["portfolio"]),
                          "workload_report": doc["workload_report"]["name"], "needs_local_checkout": len(doc["needs_local_checkout"]),
                          "upstream_commit": doc["upstream"]["commit"]}))
        return 0
    if args.command == "redact":
        doc = redact(run)
        print(json.dumps({"status": "redacted", "masked_values": doc["total"], "files": len(doc["files"])}))
        return 0
    if args.command == "validate":
        doc = validate(run)
        print(json.dumps({"status": doc["status"], "errors": doc["errors"], "schema_check": str(run / STAGE_DIR / "schema-check.json")}))
        return 0 if doc["status"] == "pass" else 1
    result = finish(run)
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result["status"] == "complete" else 1


if __name__ == "__main__":
    sys.exit(main())
