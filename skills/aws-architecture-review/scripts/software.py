"""Software evidence: what each workload component runs, how current it is and which known vulnerabilities it carries.

review.py builds the facts from evidence the as-is stage already collected (no AWS calls) and judges them:

  - ECS task definitions (describe-task-definition): per container the image (repository, tag or digest), CPU and
    memory, runtimePlatform, healthCheck, readonlyRootFilesystem, privileged, user, log driver, the names of `secrets`
    and the NAMES of environment variables (their values were redacted when the evidence was written);
  - Amazon Inspector findings and coverage (inspector2 list-findings, list-coverage) and ECR basic scan results
    (ecr describe-image-scan-findings) for the images, instances and functions in scope;
  - EKS add-on versions (describe-addon, describe-addon-versions), upgrade insights (list-insights, describe-insight),
    node groups and Fargate profiles;
  - dependency manifests read from CodeCommit at a pinned commit (get-file) or by the optional host probe, parsed with
    the probe's own parser: runtime and framework versions (Dockerfile FROM, engines.node, requires-python,
    java.version, TargetFramework, go directive, .python-version), dependency versions and AWS SDK major versions;
  - Lambda runtimes from the function configuration (judged by LAMBDA_RUNTIME_DEPRECATED, shown here as facts).

Rules (static and deterministic; dates come from assets/lifecycle-tables.json and are quoted with the table's date):

  PACKAGE_VULNERABILITIES     Security   FAIL: an active CRITICAL or HIGH finding with a fix available; WARN: other active
                                         findings (or CRITICAL/HIGH from ECR basic scanning, which reports no fix); PASS:
                                         scanned, nothing active. Observation: counts by severity, top packages
                                         installed -> fixed version.
  VULNERABILITY_SCAN_COVERAGE Security   PASS: Inspector scans it; WARN (LOW): only ECR basic scanning (OS packages);
                                         WARN: not scanned (scan type off, inactive or no result); UNKNOWN: status unread.
  ECS_CONTAINER_PRIVILEGE     Security   FAIL: privileged; WARN: runs as root (user unset and no USER in the linked
                                         Dockerfile, or user root/0); PASS: a non-root user.
  ECS_SECRETS_IN_ENVIRONMENT  Security   FAIL: AWS_ACCESS_KEY_ID / AWS_SECRET_ACCESS_KEY / ECS_ENGINE_AUTH_DATA as plain
                                         environment; WARN: other secret-looking names outside `secrets`; PASS.
  ECS_READONLY_ROOT_FILESYSTEM Security  WARN (LOW): an essential Linux container without readonlyRootFilesystem; PASS.
  ECS_CONTAINER_HEALTH_CHECK  Reliability WARN (LOW): an essential container without a container health check; PASS.
  EKS_UPGRADE_INSIGHTS        Reliability FAIL: an upgrade-readiness insight in ERROR; WARN: WARNING; PASS: all passing.
  EKS_ADDON_VERSION           Operational Excellence WARN (LOW): an installed add-on older than the default version for
                                         the cluster's Kubernetes version; PASS.
  RUNTIME_END_OF_SUPPORT      Security   FAIL: the runtime or framework line is past end of support; WARN: within 365 days,
                                         or only a lower bound (>=) is declared and that bound is past or near the date;
                                         PASS otherwise. The date is in the observation.
  RUNTIME_UPGRADE_CANDIDATE   Operational Excellence WARN (LOW): a supported but older line with an upgrade path
                                         (.NET Framework 4.x, Java 8 and 11). Never FAIL.
  AWS_SDK_END_OF_SUPPORT      Security   FAIL: an AWS SDK major version past end of support (Java 1.x, JavaScript v2,
                                         Go v1, .NET 3.x, Boto 2); WARN within 365 days; PASS for a current major version.

With a Kubernetes export in the snapshot (k8s_rules.py, evidence k0001) each image the user workloads run is a component of
kind `k8s.image` (target "Kubernetes image <repository:tag>"): its runtime from the image name, its Inspector or ECR scan
records (supplement.py plans them from the export) and the workloads that run it. These findings name no AWS resource, so
they link to the image row and not to the EKS cluster row.

x86 tasks and nodes stay data (platform.cpu_architecture) for the containers specialist; the existing GRAVITON rule
already lists them as a LOW sustainability item, so no second rule judges them. Images deployed by a mutable tag are
judged by the existing IMAGE_TAG_TRACEABILITY and ECR_TAG_IMMUTABILITY rules.
"""
from collections import Counter
from datetime import date, datetime, timezone
import importlib.util
import json
from pathlib import Path
import re

import k8s_rules

HERE = Path(__file__).resolve().parent
TABLES = json.loads((HERE.parent / "assets/lifecycle-tables.json").read_text(encoding="utf-8"))
RUNTIME_TABLE = TABLES.get("runtime_support") or {"lines": {}}
SDK_TABLE = TABLES.get("aws_sdk_support") or {"sdks": {}, "current": {}}
RULES = ("PACKAGE_VULNERABILITIES", "VULNERABILITY_SCAN_COVERAGE", "ECS_CONTAINER_PRIVILEGE", "ECS_SECRETS_IN_ENVIRONMENT",
         "ECS_READONLY_ROOT_FILESYSTEM", "ECS_CONTAINER_HEALTH_CHECK", "EKS_UPGRADE_INSIGHTS", "EKS_ADDON_VERSION",
         "RUNTIME_END_OF_SUPPORT", "RUNTIME_UPGRADE_CANDIDATE", "AWS_SDK_END_OF_SUPPORT")
SEVERITY_RANK = {"CRITICAL": 0, "HIGH": 1, "MEDIUM": 2, "LOW": 3, "INFORMATIONAL": 4, "UNTRIAGED": 5}
SECRET_NAME = re.compile(r"(?i)(PASSWORD|PASSWD|PWD|SECRET|TOKEN|API_?KEY|PRIVATE_?KEY|ACCESS_?KEY|CREDENTIAL|AUTH_DATA)")
REFERENCE_NAME = re.compile(r"(?i)(_ARN|_NAME|_ID|_PATH|_FILE|_URL|_URI|_REGION|_ENDPOINT|_HOST|_PORT|_TTL|_EXPIRY|_ENABLED|_TYPE|_LENGTH)$")
STATIC_CREDENTIALS = {"AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "ECS_ENGINE_AUTH_DATA"}
LAMBDA_RUNTIME = re.compile(r"^(python|nodejs|java|dotnet|dotnetcore|ruby|go)(\d+(?:\.\d+)?)")
LAMBDA_NAMES = {"python": "Python", "nodejs": "Node.js", "java": "Java", "dotnet": ".NET", "dotnetcore": ".NET", "ruby": "Ruby", "go": "Go"}
URL = {
    "inspector": "https://docs.aws.amazon.com/inspector/latest/user/findings-understanding.html",
    "coverage": "https://docs.aws.amazon.com/inspector/latest/user/assessing-coverage.html",
    "ecr_basic": "https://docs.aws.amazon.com/AmazonECR/latest/userguide/image-scanning-basic.html",
    "ecs": "https://docs.aws.amazon.com/securityhub/latest/userguide/ecs-controls.html",
    "health": "https://docs.aws.amazon.com/AmazonECS/latest/developerguide/healthcheck.html",
    "secrets": "https://docs.aws.amazon.com/AmazonECS/latest/developerguide/specifying-sensitive-data.html",
    "insights": "https://docs.aws.amazon.com/eks/latest/userguide/cluster-insights.html",
    "addon": "https://docs.aws.amazon.com/eks/latest/userguide/updating-an-add-on.html",
    "transform": "https://docs.aws.amazon.com/transform/latest/userguide/custom.html",
}
_PROBE = None


def probe():
    """The host probe's manifest parser (one parser for CodeCommit files and host application roots)."""
    global _PROBE
    if _PROBE is None:
        spec = importlib.util.spec_from_file_location("review_host_probe", HERE.parents[1] / "aws-as-is-analysis/scripts/_host_probe.py")
        _PROBE = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(_PROBE)
    return _PROBE


def today():
    return datetime.now(timezone.utc).date()


def parse_date(value):
    try:
        return date.fromisoformat(str(value)[:10]) if value else None
    except ValueError:
        return None


def version_key(text):
    return [int(n) for n in re.findall(r"\d+", str(text or ""))[:6]]


def norm(text):
    return re.sub(r"[^a-z0-9]", "", str(text or "").lower())


def image_reference(image):
    """(registry, repository path, tag, digest) of a container image reference."""
    image = str(image or "")
    digest = image.split("@", 1)[1] if "@" in image else None
    name = image.split("@", 1)[0]
    tag = None
    if ":" in name.rsplit("/", 1)[-1]:
        name, tag = name.rsplit(":", 1)
    parts = name.split("/", 1)
    if len(parts) == 2 and ("." in parts[0] or ":" in parts[0] or parts[0] == "localhost"):
        return parts[0], parts[1], tag, digest
    return "docker.io", name, tag, digest


def image_label(ref):
    _, path, tag, digest = ref
    return f"{path}@{digest[:19]}" if digest else f"{path}:{tag or 'latest'}"


def plain(items, limit=4):
    """'a, b and c', at most `limit` names and the rest counted."""
    items = [str(i) for i in items if i]
    more = len(items) - limit
    items = items[:limit] + ([f"{more} more"] if more > 0 else [])
    if len(items) < 2:
        return items[0] if items else ""
    return ", ".join(items[:-1]) + " and " + items[-1]


# ---- lookups in the curated tables --------------------------------------------------------------------------------
def support(name, version, now):
    """Support status of one runtime line from runtime_support: end date (None = follows the Windows lifecycle), status
    (ended, ending, supported, no_end_date, below_table, newer_than_table) and the upgrade path of a legacy line."""
    line = (RUNTIME_TABLE.get("lines") or {}).get(name)
    if not line or not version:
        return None
    parts = str(version).split(".")
    key = {"major": parts[0], "minor": ".".join((parts + ["0"])[:2]), "exact": str(version)}[line.get("key", "exact")]
    if name == "Python":
        key = ".".join(parts[:2])
    versions = line["versions"]
    legacy = (line.get("legacy") or {}).get(key) or (line.get("legacy") or {}).get("*")
    out = {"line": name, "key": key, "source": line["source"], "distribution": line.get("distribution"), "legacy": legacy, "end": None, "days": None}
    if key in versions:
        end = parse_date(versions[key])
        if end is None:
            out["status"] = "no_end_date"
        else:
            days = (end - now).days
            out.update(end=end.isoformat(), days=days, status="ended" if days < 0 else "ending" if days <= 365 else "supported")
        return out
    known = sorted(versions, key=version_key)
    if known and version_key(key) < version_key(known[0]):
        out["status"] = "below_table"
    else:
        out["status"] = "newer_than_table" if known and version_key(key) > version_key(known[-1]) else "not_in_table"
    return out


def sdk_key(name, version):
    """The AWS SDK major version a dependency declares, or None."""
    n, low = str(name), str(name).lower()
    if re.match(r"^com\.amazonaws:aws-java-sdk", n):
        return "java-v1"
    if n.startswith("software.amazon.awssdk:"):
        return "java-v2"
    if n == "aws-sdk":
        return "javascript-v2"
    if n.startswith("@aws-sdk/"):
        return "javascript-v3"
    if n == "github.com/aws/aws-sdk-go":
        return "go-v1"
    if n.startswith("github.com/aws/aws-sdk-go-v2"):
        return "go-v2"
    if low.startswith("awssdk."):
        major = (re.search(r"(\d+)", str(version or "")) or [None, ""])[1]
        return {"3": "dotnet-v3", "4": "dotnet-v4"}.get(major)
    return {"boto3": "python-boto3", "boto": "python-boto2"}.get(low)


def lambda_runtime(runtime):
    match = LAMBDA_RUNTIME.match(str(runtime or ""))
    if not match:
        return None
    name, version = LAMBDA_NAMES[match.group(1)], match.group(2)
    if name == ".NET" and "." not in version:
        version += ".0"
    return {"name": name, "version": version, "from": f"Lambda runtime {runtime}", "lambda": True}


# ---- evidence readers --------------------------------------------------------------------------------------------
class Index:
    """The software-related records of one snapshot, read once."""

    def __init__(self, resources, evidence, scoped):
        self.evidence, self.scoped = evidence, scoped
        self.calls = evidence.calls
        self.by_id = {r["id"]: r for r in resources}
        self.task_definitions = {}
        for call in evidence.records("ecs", "describe-task-definition"):
            td = (evidence.data(call) or {}).get("taskDefinition") or {}
            if td.get("taskDefinitionArn"):
                self.task_definitions[td["taskDefinitionArn"]] = (call, td)
        self.findings = []  # (call, data) of Inspector list-findings
        for call in evidence.records("inspector2", "list-findings"):
            self.findings.append((call, evidence.data(call) or {}))
        self.coverage = [(call, evidence.data(call) or {}) for call in evidence.records("inspector2", "list-coverage")]
        self.image_scans = []  # (call, repository, tag, digest, data or None) including failed calls
        for call in self.attempted("ecr", "describe-image-scan-findings"):
            image_id = evidence.arg(call, "--image-id") or ""
            tag = image_id.split("=", 1)[1] if image_id.startswith("imageTag=") else None
            digest = image_id.split("=", 1)[1] if image_id.startswith("imageDigest=") else None
            data = evidence.data(call) if call.get("status") == "ok" and call.get("raw_path") else None
            self.image_scans.append((call, evidence.arg(call, "--repository-name"), tag, digest, data))
        self.sources = self.source_files()
        # Runs collected before the software calls existed have none of them: image coverage is then not judged.
        self.software_collected = bool(self.attempted("inspector2", "list-findings") or self.attempted("inspector2", "list-coverage")
                                       or self.attempted("ecr", "describe-image-scan-findings"))

    def attempted(self, service, operation):
        return [c for c in self.calls.values() if c.get("service") == service and c.get("operation") == operation]

    def source_files(self):
        """CodeCommit repository -> {revision, manifests: [(evidence id, path, summary)], dockerfile_users: {...}}."""
        out = {}
        parser = probe()
        for call in self.evidence.records("codecommit", "get-file"):
            data = self.evidence.data(call) or {}
            path = data.get("filePath") or self.evidence.arg(call, "--file-path") or ""
            kind = parser.manifest_kind(path)
            if not kind:
                continue
            repo = (call.get("provenance") or {}).get("origin") or self.evidence.arg(call, "--repository-name")
            entry = out.setdefault(repo, {"revision": (call.get("provenance") or {}).get("revision") or data.get("commitId") or "",
                                          "manifests": [], "users": {}})
            content = str(data.get("content") or "")
            try:
                summary = parser.manifest_summary(path, content.encode("utf-8"))
            except (ValueError, TypeError, AttributeError, UnicodeDecodeError):
                continue
            entry["manifests"].append((call["id"], path, summary))
            if kind == "Dockerfile":
                users = re.findall(r"(?im)^[ \t]*USER[ \t]+(\S+)", content)
                entry["users"][path] = users[-1] if users else None
        return out


def vulnerability_summary(findings, source, evidence_ids, truncated):
    """Counts by severity, fixable counts and the top packages (installed -> fixed) of a list of trimmed findings."""
    counts = Counter(str(f.get("severity") or "UNTRIAGED").upper() for f in findings)
    fixable = [f for f in findings if f.get("fixAvailable") in ("YES", "PARTIAL")]
    packages = {}
    for f in findings:
        severity = str(f.get("severity") or "UNTRIAGED").upper()
        for p in f.get("packages") or ([{"name": f.get("package"), "version": f.get("version")}] if f.get("package") else []):
            installed = "-".join(x for x in (str(p.get("version") or ""), str(p.get("release") or "")) if x)
            key = (p.get("name"), installed)
            entry = packages.setdefault(key, {"name": p.get("name"), "installed": installed or None, "fixed": None, "ids": [], "worst": severity, "fixable": False})
            if p.get("fixedInVersion") and p["fixedInVersion"] != "NotAvailable":
                if entry["fixed"] is None or version_key(p["fixedInVersion"]) > version_key(entry["fixed"]):
                    entry["fixed"] = p["fixedInVersion"]
                entry["fixable"] = True
            vid = f.get("vulnerabilityId") or f.get("name")
            if vid and vid not in entry["ids"]:
                entry["ids"].append(vid)
            if SEVERITY_RANK.get(severity, 9) < SEVERITY_RANK.get(entry["worst"], 9):
                entry["worst"] = severity
    top = sorted(packages.values(), key=lambda p: (SEVERITY_RANK.get(p["worst"], 9), -len(p["ids"]), str(p["name"])))[:5]
    for p in top:
        p["count"] = len(p["ids"])
        p["ids"] = p["ids"][:5]
    return {"source": source, "critical": counts.get("CRITICAL", 0), "high": counts.get("HIGH", 0), "medium": counts.get("MEDIUM", 0),
            "low": counts.get("LOW", 0), "total": sum(counts.values()), "fixable": len(fixable),
            "fixable_critical_high": sum(1 for f in fixable if str(f.get("severity")).upper() in ("CRITICAL", "HIGH")),
            "exploit_available": sum(1 for f in findings if f.get("exploitAvailable") == "YES"),
            "packages": top, "truncated": bool(truncated), "evidence_ids": sorted(set(evidence_ids))}


# ---- component facts ----------------------------------------------------------------------------------------------
def container_facts(c):
    env = [e.get("name") for e in c.get("environment") or [] if isinstance(e, dict) and e.get("name")]
    return {"name": c.get("name"), "image": c.get("image"), "essential": c.get("essential", True), "cpu": c.get("cpu"),
            "memory": c.get("memory") or c.get("memoryReservation"), "privileged": bool(c.get("privileged")), "user": c.get("user"),
            "readonly_root_filesystem": bool(c.get("readonlyRootFilesystem")), "health_check": bool(c.get("healthCheck")),
            "log_driver": (c.get("logConfiguration") or {}).get("logDriver"),
            "secrets": [s.get("name") for s in c.get("secrets") or [] if isinstance(s, dict)],
            "environment_names": env}


def link_source(index, images):
    """The CodeCommit repository behind a set of images: an image tag that is a prefix of the source commit, else a
    repository name that matches the image repository (shopnow-catalog-api ~ shopnow/catalog-api)."""
    for repo, src in index.sources.items():
        for _, path, tag, _ in images:
            if tag and re.fullmatch(r"[0-9a-f]{7,40}", tag) and str(src["revision"]).startswith(tag):
                return repo, "image tag matches the source commit"
    for repo in index.sources:
        for _, path, _, _ in images:
            if norm(repo) in {norm(path), norm(path.rsplit("/", 1)[-1])}:
                return repo, "repository names match; the running image may be older than the branch head"
    return None, None


def add_manifests(comp, manifests, where):
    """Fold parsed manifests into a component: runtimes, base images, dependencies and AWS SDKs (all source-declared)."""
    for eid, path, summary in manifests:
        for rt in summary.get("runtimes") or []:
            comp["runtimes"].append(dict(rt, where=f"{path} in {where}", evidence_id=eid, origin="source_declared"))
        for image in summary.get("base_images") or []:
            if image not in comp["base_images"]:
                comp["base_images"].append(image)
        for name, version in (summary.get("dependencies") or {}).items():
            comp["dependencies"].append({"name": name, "version": version, "manifest": path, "evidence_id": eid})
            key = sdk_key(name, version)
            if key and key not in {s["key"] for s in comp["sdks"]}:
                label = ((SDK_TABLE["sdks"].get(key) or {}).get("label") or SDK_TABLE["current"].get(key) or key)
                comp["sdks"].append({"key": key, "label": label, "dependency": name, "version": version, "manifest": path, "evidence_id": eid})
        comp["evidence_ids"].append(eid)


RUNTIME_PRIORITY = ("FROM ", ".python-version", "runtime.txt", ".nvmrc", "TargetFramework", "packages.config", "pom.xml", "Gradle", "go directive",
                    "Lambda runtime", "engines.node", "requires-python")


def primary_runtimes(runtimes):
    """One declaration per runtime name: an exact version over a lower bound, the image a container runs over build files."""
    def rank(r):
        source = str(r.get("from") or "")
        return (bool(r.get("minimum")), next((k for k, p in enumerate(RUNTIME_PRIORITY) if source.startswith(p)), len(RUNTIME_PRIORITY)))
    out = {}
    for r in sorted(runtimes, key=rank):
        out.setdefault(r["name"], r)
    return list(out.values())


def new_component(kind, name, resource, target=None):
    return {"id": f"{kind}:{name}", "kind": kind, "name": name, "resource_id": resource["id"] if resource else None, "target": target,
            "evidence_ids": list(resource["evidence_ids"]) if resource else [], "runtimes": [], "base_images": [], "images": [], "containers": [],
            "platform": {}, "dependencies": [], "sdks": [], "source": None, "vulnerabilities": None, "scan": None}


def findings_for(index, resource_ids, images=()):
    """Trimmed Inspector findings recorded for these resources (by the record's resource_ids) or for these images (by the
    image details on the finding), each finding once."""
    seen, out, calls, truncated = set(), [], [], False
    wanted = {(path, tag, digest) for _, path, tag, digest in images}
    for call, data in index.findings:
        if not set(call.get("resource_ids") or []) & set(resource_ids) and not wanted:
            continue
        hit_call = bool(set(call.get("resource_ids") or []) & set(resource_ids))
        for f in data.get("findings") or []:
            match = hit_call
            if not match and wanted:
                for r in f.get("resources") or []:
                    img = r.get("image") or {}
                    for path, tag, digest in wanted:
                        if img.get("repositoryName") == path and ((digest and img.get("imageHash") == digest) or (tag and tag in (img.get("imageTags") or []))):
                            match = True
            if match and f.get("findingArn") not in seen and f.get("status", "ACTIVE") == "ACTIVE":
                seen.add(f.get("findingArn"))
                out.append(f)
                calls.append(call["id"])
        if hit_call:
            calls.append(call["id"])
            truncated = truncated or bool(data.get("truncated"))
    return out, calls, truncated


def coverage_for(index, resource_ids):
    items, calls = [], []
    for call, data in index.coverage:
        if set(call.get("resource_ids") or []) & set(resource_ids):
            calls.append(call["id"])
            items += data.get("coveredResources") or []
    return items, calls


def attempted_for(index, service, operation, resource_ids):
    return [c for c in index.attempted(service, operation) if set(c.get("resource_ids") or []) & set(resource_ids)]


def scan_state(index, comp, kind, inspector, resource_ids, images=()):
    """Vulnerability facts and scan coverage of one component."""
    findings, finding_calls, truncated = findings_for(index, resource_ids, images)
    covered, coverage_calls = coverage_for(index, resource_ids)
    tried = attempted_for(index, "inspector2", "list-findings", resource_ids) + attempted_for(index, "inspector2", "list-coverage", resource_ids)
    on = kind in inspector["enabled"] or (kind == "lambda" and "lambdaCode" in inspector["enabled"])
    if finding_calls or coverage_calls:
        active = [c for c in covered if (c.get("scanStatus") or {}).get("statusCode") == "ACTIVE"]
        inactive = [c for c in covered if (c.get("scanStatus") or {}).get("statusCode") not in (None, "ACTIVE")]
        if active:
            state = {"source": "inspector", "status": "ACTIVE", "last_scanned": max((str(c.get("lastScannedAt") or "") for c in active), default="")[:10] or None}
        elif inactive:
            reason = (inactive[0].get("scanStatus") or {}).get("reason")
            state = {"source": "none", "status": "INACTIVE", "reason": reason}
        elif coverage_calls:
            state = {"source": "none", "status": "NOT_COVERED"}
        else:
            state = {"source": "inspector", "status": "FINDINGS_ONLY"}
        state["evidence_ids"] = sorted(set(finding_calls + coverage_calls))
        comp["scan"] = state
        if finding_calls and state["source"] != "none" or findings:
            comp["vulnerabilities"] = vulnerability_summary(findings, "inspector", finding_calls, truncated)
        return
    if tried:
        comp["scan"] = {"source": "unknown", "status": "UNREAD", "reason": tried[0].get("error_code") or tried[0].get("status"),
                        "evidence_ids": [c["id"] for c in tried]}
        return
    if kind == "ecr":
        scans = [s for s in index.image_scans if any(s[1] == path and ((tag and s[2] == tag) or (digest and s[3] == digest)) for _, path, tag, digest in images)]
        if ecr_basic_state(comp, scans):
            return
    if inspector["known"] and not on:
        comp["scan"] = {"source": "none", "status": "SCAN_TYPE_OFF", "evidence_ids": inspector["evidence_ids"],
                        "reason": f"Inspector {kind.upper() if kind != 'lambda' else 'Lambda'} scanning is not enabled"}
    elif not inspector["known"] and inspector["evidence_ids"] is not None and kind != "ecr":
        comp["scan"] = {"source": "unknown", "status": "UNREAD", "reason": "Inspector account status was not read", "evidence_ids": []}


def ecr_basic_state(comp, scans):
    """Vulnerability facts from ECR basic scan records of the component's images; False when there are none."""
    done = [s for s in scans if s[4] is not None and (s[4].get("imageScanStatus") or {}).get("status") in ("COMPLETE", "ACTIVE")]
    if done:
        counts = Counter()
        items, ids, truncated = [], [], False
        for call, _, _, _, data in done:
            counts.update({str(k).upper(): int(v) for k, v in (data.get("findingSeverityCounts") or {}).items() if isinstance(v, int)})
            items += data.get("findings") or []
            ids.append(call["id"])
            truncated = truncated or bool(data.get("truncated"))
        summary = vulnerability_summary(items, "ecr_basic", ids, truncated)
        summary.update({k.lower(): counts.get(k, 0) for k in ("CRITICAL", "HIGH", "MEDIUM", "LOW")}, total=sum(counts.values()))
        comp["vulnerabilities"] = summary
        comp["scan"] = {"source": "ecr_basic", "status": "COMPLETE", "last_scanned": str(done[0][4].get("imageScanCompletedAt") or "")[:10] or None,
                        "evidence_ids": ids}
        return True
    if scans:
        first = scans[0]
        status = (first[4].get("imageScanStatus") or {}).get("status") if first[4] else first[0].get("error_code") or first[0].get("status")
        comp["scan"] = {"source": "none", "status": "NOT_SCANNED", "reason": status, "evidence_ids": [s[0]["id"] for s in scans],
                        "judged": first[0].get("status") in ("ok", "not_found")}
        return True
    return False


def filter_value(index, call, key):
    try:
        criteria = json.loads(index.evidence.arg(call, "--filter-criteria") or "{}")
    except ValueError:
        return None
    items = criteria.get(key) if isinstance(criteria, dict) else None
    return items[0].get("value") if isinstance(items, list) and items and isinstance(items[0], dict) else None


def image_records(index, refs, records):
    """The Inspector records among `records` ((call, data) pairs or calls) that supplement.py planned for one of these
    images: same repository and the same digest, or the same tag (latest when none) when the image names no digest."""
    out = []
    for item in records:
        call = item[0] if isinstance(item, tuple) else item
        repo = filter_value(index, call, "ecrImageRepositoryName") or filter_value(index, call, "ecrRepositoryName")
        tag, digest = filter_value(index, call, "ecrImageTags"), filter_value(index, call, "ecrImageHash")
        for _, path, want_tag, want_digest in refs:
            if repo == path and ((want_digest and (digest == want_digest or (digest is None and tag is None)))
                                 or (not want_digest and digest is None and tag == (want_tag or "latest"))):
                out.append(item)
                break
    return out


def image_scan_state(index, comp, inspector, refs):
    """Vulnerability facts and scan coverage of Kubernetes images, from the records planned for exactly these images."""
    finding_records = image_records(index, refs, index.findings)
    coverage_records = image_records(index, refs, index.coverage)
    if finding_records or coverage_records:
        seen, findings, truncated = set(), [], False
        for _, data in finding_records:
            truncated = truncated or bool(data.get("truncated"))
            for f in data.get("findings") or []:
                if f.get("status", "ACTIVE") == "ACTIVE" and f.get("findingArn") not in seen:
                    seen.add(f.get("findingArn"))
                    findings.append(f)
        covered = [x for _, data in coverage_records for x in data.get("coveredResources") or []]
        active = [c for c in covered if (c.get("scanStatus") or {}).get("statusCode") == "ACTIVE"]
        inactive = [c for c in covered if (c.get("scanStatus") or {}).get("statusCode") not in (None, "ACTIVE")]
        if active:
            state = {"source": "inspector", "status": "ACTIVE", "last_scanned": max((str(c.get("lastScannedAt") or "") for c in active), default="")[:10] or None}
        elif inactive:
            state = {"source": "none", "status": "INACTIVE", "reason": (inactive[0].get("scanStatus") or {}).get("reason")}
        elif coverage_records:
            state = {"source": "none", "status": "NOT_COVERED"}
        else:
            state = {"source": "inspector", "status": "FINDINGS_ONLY"}
        state["evidence_ids"] = sorted({c["id"] for c, _ in finding_records + coverage_records})
        comp["scan"] = state
        if finding_records and state["source"] != "none" or findings:
            comp["vulnerabilities"] = vulnerability_summary(findings, "inspector", [c["id"] for c, _ in finding_records], truncated)
        return
    tried = [c for c in image_records(index, refs, index.attempted("inspector2", "list-findings") + index.attempted("inspector2", "list-coverage"))
             if c.get("status") != "ok"]
    if tried:
        comp["scan"] = {"source": "unknown", "status": "UNREAD", "reason": tried[0].get("error_code") or tried[0].get("status"),
                        "evidence_ids": [c["id"] for c in tried]}
        return
    scans = [s for s in index.image_scans if any(s[1] == path and ((digest and s[3] == digest) or (not digest and s[2] == (tag or "latest")))
                                                for _, path, tag, digest in refs)]
    if ecr_basic_state(comp, scans):
        return
    if inspector["known"] and "ecr" not in inspector["enabled"]:
        comp["scan"] = {"source": "none", "status": "SCAN_TYPE_OFF", "evidence_ids": inspector["evidence_ids"], "reason": "Inspector ECR scanning is not enabled"}


def inspector_status(resources):
    for r in resources:
        if r["type"] == "inspector2.account-status":
            if (r.get("collection") or {}).get("status", "ok") != "ok":
                return {"enabled": set(), "known": False, "evidence_ids": list(r["evidence_ids"])}
            accounts = r["attributes"].get("accounts") or []
            state = (accounts[0] if accounts else {}).get("resourceState") or {}
            return {"enabled": {k for k, v in state.items() if isinstance(v, dict) and v.get("status") == "ENABLED"}, "known": True,
                    "evidence_ids": list(r["evidence_ids"])}
    return {"enabled": set(), "known": False, "evidence_ids": None}


def components(resources, evidence, scoped, now=None, include_namespaces=()):
    """The software facts of every workload component in scope (written to 04-review/software.json)."""
    now = now or today()
    kube = k8s_rules.exports(evidence, scoped)
    kube_clusters = {bound for _, _, bound in kube if bound}
    index = Index(resources, evidence, scoped)
    inspector = inspector_status(resources)
    typed = lambda kind: [r for r in resources if r["type"] == kind and r["id"] in scoped]  # noqa: E731
    out, linked = [], set()

    for svc in typed("ecs.service"):
        call, td = index.task_definitions.get(svc["attributes"].get("taskDefinition"), (None, {}))
        comp = new_component("ecs.service", svc["name"], svc)
        if call:
            comp["evidence_ids"].append(call["id"])
            comp["containers"] = [container_facts(c) for c in td.get("containerDefinitions") or []]
            platform = td.get("runtimePlatform") or {}
            comp["platform"] = {"cpu_architecture": platform.get("cpuArchitecture") or "X86_64", "os": platform.get("operatingSystemFamily") or "LINUX",
                                "launch": svc["attributes"].get("launchType") or ", ".join(td.get("requiresCompatibilities") or []) or None,
                                "cpu": td.get("cpu"), "memory": td.get("memory"), "task_definition": f"{td.get('family')}:{td.get('revision')}"}
        refs = [image_reference(c["image"]) for c in comp["containers"] if c.get("image")]
        comp["images"] = [image_label(r) for r in refs]
        for ref, c in zip(refs, [c for c in comp["containers"] if c.get("image")]):
            rt = probe().image_runtime(c["image"])
            if rt:
                comp["runtimes"].append(dict(rt, where=f"image of container {c['name']}", evidence_id=call["id"] if call else None, origin="configuration"))
        repo, basis = link_source(index, refs)
        if repo:
            linked.add(repo)
            src = index.sources[repo]
            comp["source"] = {"repository": repo, "revision": src["revision"], "link": basis, "dockerfile_users": src["users"]}
            add_manifests(comp, src["manifests"], f"{repo}@{str(src['revision'])[:8]}")
        ecr = [r for r in refs if ".dkr.ecr." in r[0]]
        if ecr and index.software_collected:
            scan_state(index, comp, "ecr", inspector, [svc["id"]], ecr)
            if comp["scan"] and call:  # the task definition shows which image runs; it backs a judged absence of scan results
                comp["scan"]["evidence_ids"] = sorted(set(comp["scan"].get("evidence_ids") or []) | {call["id"]})
        out.append(comp)

    for fn in typed("lambda.function"):
        a = fn["attributes"]
        comp = new_component("lambda.function", fn["name"], fn)
        rt = lambda_runtime(a.get("Runtime"))
        if rt:
            comp["runtimes"].append(dict(rt, where="function configuration", evidence_id=(fn["evidence_ids"] or [None])[0], origin="configuration"))
        comp["platform"] = {"cpu_architecture": ",".join(a.get("Architectures") or ["x86_64"]), "package": a.get("PackageType")}
        scan_state(index, comp, "lambda", inspector, [fn["id"]])
        out.append(comp)

    hosts = {}
    for app in [r for r in resources if r["type"] == "host.application"]:
        hosts.setdefault(str(app["native_id"]).rsplit(":", 1)[0], []).append(app)
    managed = {m["native_id"]: m for m in resources if m["type"] == "ssm.managed-instance"}
    eks_nodes = {}
    for inst in typed("ec2.instance"):
        tags = {t.get("Key"): t.get("Value") for t in inst["attributes"].get("Tags") or [] if isinstance(t, dict)}
        cluster = tags.get("aws:eks:cluster-name") or tags.get("eks:cluster-name")
        if cluster:
            eks_nodes.setdefault(cluster, []).append(inst)
            continue
        if (inst["attributes"].get("State") or {}).get("Name", "running") != "running":
            continue
        comp = new_component("ec2.instance", inst["name"], inst)
        comp["platform"] = {"cpu_architecture": inst["attributes"].get("Architecture"), "instance_type": inst["attributes"].get("InstanceType"),
                            "ami": inst["attributes"].get("ImageId")}
        m = managed.get(inst["native_id"])
        if m:
            comp["platform"]["os"] = f"{m['attributes'].get('PlatformName') or ''} {m['attributes'].get('PlatformVersion') or ''}".strip() or None
        for app in hosts.get(inst["native_id"], []):
            manifests = [(app["evidence_ids"][0], f"{app['name']}/{m.get('file')}", m) for m in app["attributes"].get("manifests") or [] if m.get("file")]
            add_manifests(comp, manifests, f"host {inst['native_id']}")
        scan_state(index, comp, "ec2", inspector, [inst["id"]])
        out.append(comp)

    nodegroups = {}
    for call in evidence.records("eks", "describe-nodegroup"):
        ng = (evidence.data(call) or {}).get("nodegroup") or {}
        nodegroups.setdefault(ng.get("clusterName"), []).append((call, ng))
    addons, defaults = {}, {}
    for call in evidence.records("eks", "describe-addon"):
        a = (evidence.data(call) or {}).get("addon") or {}
        addons.setdefault(a.get("clusterName") or evidence.arg(call, "--cluster-name"), []).append((call, a))
    for call in evidence.records("eks", "describe-addon-versions"):
        for a in (evidence.data(call) or {}).get("addons") or []:
            defaults[(a.get("addonName"), a.get("clusterVersion"))] = (call, a)
    insights = {}
    for call in evidence.records("eks", "list-insights"):
        insights.setdefault(evidence.arg(call, "--cluster-name"), {"list": (call, (evidence.data(call) or {}).get("insights") or []), "details": {}})
    for call in evidence.records("eks", "describe-insight"):
        i = (evidence.data(call) or {}).get("insight") or {}
        insights.setdefault(evidence.arg(call, "--cluster-name"), {"list": None, "details": {}})["details"][i.get("id")] = (call, i)
    fargate = {}
    for call in evidence.records("eks", "describe-fargate-profile"):
        p = (evidence.data(call) or {}).get("fargateProfile") or {}
        fargate.setdefault(p.get("clusterName") or evidence.arg(call, "--cluster-name"), []).append(
            {"name": p.get("fargateProfileName"), "namespaces": [s.get("namespace") for s in p.get("selectors") or []], "status": p.get("status"), "evidence_id": call["id"]})
    for eks in typed("eks.cluster"):
        name = eks["attributes"].get("name") or eks["native_id"]
        version = str(eks["attributes"].get("version") or "")
        comp = new_component("eks.cluster", name, eks)
        comp["platform"] = {"kubernetes_version": version, "platform_version": eks["attributes"].get("platformVersion")}
        comp["eks"] = {"nodegroups": [{"name": ng.get("nodegroupName"), "ami_type": ng.get("amiType"), "release_version": ng.get("releaseVersion"),
                                       "version": ng.get("version"), "instance_types": ng.get("instanceTypes"), "capacity": ng.get("capacityType"),
                                       "evidence_id": c["id"]} for c, ng in nodegroups.get(name, [])],
                       "addons": [], "insights": [], "fargate_profiles": fargate.get(name, [])}
        for call, a in addons.get(name, []):
            dcall, d = defaults.get((a.get("addonName"), version), (None, {}))
            installed, default = a.get("addonVersion"), d.get("defaultVersion")
            comp["eks"]["addons"].append({"name": a.get("addonName"), "version": installed, "default": default, "latest": d.get("latestVersion"),
                                          "behind": bool(installed and default and version_key(installed) < version_key(default)),
                                          "evidence_ids": [call["id"]] + ([dcall["id"]] if dcall else [])})
        found = insights.get(name) or {}
        listed = (found.get("list") or (None, []))[1]
        for i in listed:
            dcall, detail = (found.get("details") or {}).get(i.get("id"), (None, {}))
            comp["eks"]["insights"].append({"id": i.get("id"), "name": i.get("name"), "category": i.get("category"), "kubernetes_version": i.get("kubernetesVersion"),
                                            "status": (i.get("insightStatus") or {}).get("status"), "deprecations": detail.get("deprecationDetails") or [],
                                            "evidence_ids": [found["list"][0]["id"]] + ([dcall["id"]] if dcall else [])})
        comp["eks"]["insights_read"] = bool(found.get("list"))
        node_ids = [n["id"] for n in eks_nodes.get(name, [])]
        repos = {p for c, d in index.findings for f in d.get("findings") or [] for r in f.get("resources") or []
                 for p in [(r.get("image") or {}).get("repositoryName")] if p and eks["id"] in (c.get("resource_ids") or [])}
        repos |= {m.group(1) for c, d in index.coverage if eks["id"] in (c.get("resource_ids") or []) for x in d.get("coveredResources") or []
                  for m in [re.search(r":repository/(.+?)(?:/sha256:[0-9a-f]+)?$", str(x.get("resourceId") or ""))] if m}
        repos = sorted(repos)
        comp["images"] = [f"{r} (in use)" for r in repos]
        for repo in index.sources:
            if repo not in linked and any(norm(repo) in {norm(r), norm(r.rsplit("/", 1)[-1])} for r in repos):
                linked.add(repo)
                src = index.sources[repo]
                comp["source"] = {"repository": repo, "revision": src["revision"], "link": "repository names match an in-use image repository"}
                add_manifests(comp, src["manifests"], f"{repo}@{str(src['revision'])[:8]}")
        if node_ids or attempted_for(index, "inspector2", "list-findings", [eks["id"]]):
            scan_state(index, comp, "ec2" if node_ids else "ecr", inspector, node_ids + [eks["id"]])
            if node_ids and (comp.get("scan") or {}).get("status") == "SCAN_TYPE_OFF":
                comp["scan"]["reason"] += f" for its {len(node_ids)} node instance(s)" + (
                    "" if eks["id"] in kube_clusters else ", and the images its pods run are not listed without the Kubernetes API")
        out.append(comp)

    for call, document, bound in kube:
        for image, users in sorted(k8s_rules.importer().user_images(document, include_namespaces).items()):
            ref = image_reference(image)
            label = image_label(ref)
            comp = new_component("k8s.image", label, None, target=f"Kubernetes image {label}")
            comp["evidence_ids"] = [call["id"]]
            comp.update(images=[label], source_images=[image], workloads=users, cluster_resource_id=bound)
            rt = probe().image_runtime(image)
            if rt:
                comp["runtimes"].append(dict(rt, where=f"image of {plain(users, 3)}", evidence_id=call["id"], origin="configuration"))
            repo, basis = link_source(index, [ref])
            if repo and repo not in linked:
                linked.add(repo)
                src = index.sources[repo]
                comp["source"] = {"repository": repo, "revision": src["revision"], "link": basis, "dockerfile_users": src["users"]}
                add_manifests(comp, src["manifests"], f"{repo}@{str(src['revision'])[:8]}")
            if ".dkr.ecr." in ref[0] and index.software_collected:
                image_scan_state(index, comp, inspector, [ref])
            out.append(comp)

    repo_resources = {r["name"]: r for r in typed("codecommit.repository")}
    for repo, src in sorted(index.sources.items()):
        if repo in linked or not src["manifests"]:
            continue
        resource = repo_resources.get(repo)
        comp = new_component("source", repo, resource, None if resource else f"CodeCommit repository {repo}")
        comp["source"] = {"repository": repo, "revision": src["revision"], "link": "not linked to a running component"}
        add_manifests(comp, src["manifests"], f"{repo}@{str(src['revision'])[:8]}")
        out.append(comp)

    for comp in out:
        comp["evidence_ids"] = list(dict.fromkeys(e for e in comp["evidence_ids"] if e))
        comp["primary_runtimes"] = []
        for rt in primary_runtimes(comp["runtimes"]):
            info = support(rt["name"], rt["version"], now)
            if rt.get("lambda"):
                end = (TABLES.get("lambda_runtime_deprecation") or {}).get(str(rt["from"]).rsplit(" ", 1)[-1])
                info = {"line": rt["name"], "end": end, "status": "lambda", "source": (TABLES.get("sources") or {}).get("lambda")}
            comp["primary_runtimes"].append(dict(rt, support=info))
        pinned = [d for d in comp["dependencies"] if re.match(r"^(==|v?\d)", str(d.get("version") or ""))]
        comp["dependency_count"] = len({d["name"] for d in comp["dependencies"]})
        comp["dependency_pinned"] = len({d["name"] for d in pinned})
        comp["dependencies"] = comp["dependencies"][:60]
    return {"schema_version": "1.0", "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "runtime_table_checked_on": RUNTIME_TABLE.get("checked_on"), "sdk_table_checked_on": SDK_TABLE.get("checked_on"),
            "inspector": {"known": inspector["known"], "enabled": sorted(inspector["enabled"])}, "components": out}


# ---- rules --------------------------------------------------------------------------------------------------------
def evaluate(emit, resources, evidence, scoped, now=None, include_namespaces=()):
    """Judge the software facts; returns the facts document (components) for software.json."""
    now = now or today()
    doc = components(resources, evidence, scoped, now, include_namespaces)
    by_id = {r["id"]: r for r in resources}
    for comp in doc["components"]:
        resource = by_id.get(comp["resource_id"])
        label = {"ecs.service": "ECS service", "lambda.function": "Lambda function", "ec2.instance": "EC2 instance",
                 "eks.cluster": "EKS cluster", "source": "Source repository", "k8s.image": "Kubernetes image"}[comp["kind"]] + f" {comp['name']}"
        target = comp.get("target")
        judge_vulnerabilities(emit, comp, resource, label, target)
        judge_containers(emit, comp, resource, label, target)
        judge_eks(emit, comp, resource, label)
        judge_runtimes(emit, comp, resource, label, target, now)
    return doc


def judge_vulnerabilities(emit, comp, resource, label, target):
    v, scan = comp.get("vulnerabilities"), comp.get("scan")
    if v is not None:
        source = "Amazon Inspector" if v["source"] == "inspector" else "ECR basic scanning"
        counts = f"{v['critical']} critical, {v['high']} high, {v['medium']} medium, {v['low']} low"
        top = [f"{p['name']} {p['installed'] or '?'}" + (f" -> {p['fixed']}" if p.get("fixed") else "") + f" ({p['count']} {'CVE' if p['count'] == 1 else 'CVEs'}, {p['worst'].lower()})"
               for p in v["packages"] if p.get("name")]
        cap = " Only the first findings were kept (most severe first), so the counts are a lower bound." if v["truncated"] and v["source"] == "inspector" else ""
        url = URL["inspector"] if v["source"] == "inspector" else URL["ecr_basic"]
        subject = f"{v['critical'] + v['high']} critical/high findings in {comp['name']}"
        if v["total"] == 0:
            emit("PACKAGE_VULNERABILITIES", "Security", resource, "PASS", f"{label}: {source} reports no active package vulnerabilities.",
                 "Keep the scan on and rebuild images regularly so base-image fixes arrive.", url, weight=3, severity="HIGH",
                 evidence=v["evidence_ids"], target=target)
        else:
            severe_fix = v["fixable_critical_high"] if v["source"] == "inspector" else 0
            status = "FAIL" if severe_fix else "WARN"
            fix_text = (f"; {v['fixable']} have a fix available ({severe_fix} of them critical or high)" if v["source"] == "inspector" else
                        "; basic scanning reports no fixed versions")
            exploit = f"; {v['exploit_available']} with a known exploit" if v.get("exploit_available") else ""
            emit("PACKAGE_VULNERABILITIES", "Security", resource, status,
                 f"{label}: {source} reports {v['total']} active package vulnerabilities ({counts}){fix_text}{exploit}." +
                 (f" Top packages: {'; '.join(top)}." if top else "") + cap,
                 "Upgrade the listed packages to the fixed versions, starting with the critical and high ones that have a fix: update the "
                 "dependency pins or the base image, rebuild and redeploy, then confirm the findings close in the next scan." if status == "FAIL" else
                 "Review the open findings with the owner: rebuild on a patched base image where a fix exists and record an exception for the rest.",
                 url, weight=3, severity="HIGH" if status == "FAIL" else "MEDIUM", evidence=v["evidence_ids"], target=target, subject=subject)
    if scan is None:
        return
    reason = scan.get("reason")
    ids = scan.get("evidence_ids") or []
    if scan["source"] == "inspector":
        emit("VULNERABILITY_SCAN_COVERAGE", "Security", resource, "PASS",
             f"{label}: Amazon Inspector scans it" + (f" (last scanned {scan['last_scanned']})." if scan.get("last_scanned") else "."),
             "Keep continuous scanning on for this resource type.", URL["coverage"], weight=2, severity="MEDIUM", evidence=ids, target=target)
    elif scan["source"] == "ecr_basic":
        emit("VULNERABILITY_SCAN_COVERAGE", "Security", resource, "WARN",
             f"{label}: only ECR basic scanning covers the image" + (f" (last scan {scan['last_scanned']})" if scan.get("last_scanned") else "") +
             "; basic scanning reports operating-system packages, not language libraries, and gives no fixed versions.",
             "Consider Amazon Inspector enhanced scanning for the repository: it adds language packages (npm, pip, Maven, NuGet ...), fixed "
             "versions and continuous rescans when new CVEs are published.", URL["coverage"], weight=1, severity="LOW", evidence=ids, target=target,
             subject=f"{comp['name']} scanned by ECR basic scanning only")
    elif scan["status"] in ("SCAN_TYPE_OFF", "INACTIVE", "NOT_COVERED") or (scan["status"] == "NOT_SCANNED" and scan.get("judged")):
        what = {"SCAN_TYPE_OFF": reason, "INACTIVE": f"Inspector lists it as INACTIVE ({reason or 'no reason given'})",
                "NOT_COVERED": "Inspector is on for this resource type but does not list this resource as covered",
                "NOT_SCANNED": f"the image has no ECR scan result ({reason or 'not scanned'})"}[scan["status"]]
        emit("VULNERABILITY_SCAN_COVERAGE", "Security", resource, "WARN" if ids else "UNKNOWN",
             f"{label}: no vulnerability scan covers it; {what}. Its packages and their known CVEs are not visible to this assessment.",
             "Consider enabling Amazon Inspector for this resource type (EC2 scanning needs the SSM agent; ECR enhanced scanning; Lambda standard "
             "scanning), or confirm which other scanner covers it and where its results go.", URL["coverage"], weight=2, severity="MEDIUM",
             evidence=ids, target=target, subject=f"{comp['name']} not covered by a vulnerability scan")
    elif scan["status"] in ("UNREAD", "NOT_SCANNED"):
        question = f"Which vulnerability scanner covers {label}, and can its latest results be shared?"
        emit("VULNERABILITY_SCAN_COVERAGE", "Security", resource, "UNKNOWN",
             f"{label}: the scan status could not be read ({reason or 'no record'}).", question, URL["coverage"], evidence=ids,
             target=target, question=question)


def judge_containers(emit, comp, resource, label, target):
    containers = comp.get("containers") or []
    if comp["kind"] != "ecs.service" or not containers:
        return
    ev = comp["evidence_ids"]
    windows = str((comp.get("platform") or {}).get("os") or "").upper().startswith("WINDOWS")
    essential = [c for c in containers if c.get("essential", True)] or containers
    users = ((comp.get("source") or {}).get("dockerfile_users") or {})
    dockerfile_read = bool(users)
    dockerfile_user = next((u for u in users.values() if u), None)
    non_root_image = bool(dockerfile_user and dockerfile_user.split(":")[0] not in ("root", "0"))
    privileged = [c["name"] for c in containers if c.get("privileged")]
    explicit = [c["name"] for c in essential if str(c.get("user") or "").split(":")[0] in ("root", "0")]
    unset = [c["name"] for c in essential if not c.get("user")]
    root = explicit + ([n for n in unset] if dockerfile_read and not non_root_image else [])
    unknown_user = [] if dockerfile_read or explicit else unset
    if not windows:
        if privileged:
            emit("ECS_CONTAINER_PRIVILEGE", "Security", resource, "FAIL",
                 f"{label}: container(s) {plain(privileged)} run privileged, with root-equivalent access to the host.",
                 "Remove `privileged` from the container definition and grant only the Linux capabilities the process needs.",
                 URL["ecs"] + "#ecs-4", weight=3, severity="HIGH", evidence=ev, target=target)
        elif root:
            how = ("the task definition sets user root" if explicit else
                   "no `user` is set in the task definition and the linked Dockerfile has no non-root USER instruction")
            emit("ECS_CONTAINER_PRIVILEGE", "Security", resource, "WARN",
                 f"{label}: container(s) {plain(root)} run as root: {how}. A compromise of the process then has root inside the container.",
                 "Run the process as a non-root user: add a USER instruction to the Dockerfile or set `user` in the container definition, "
                 "and check that the files it writes are owned by that user.", URL["ecs"] + "#ecs-4", weight=2, severity="MEDIUM", evidence=ev, target=target)
        elif unknown_user:
            question = f"Which user do the images of {label} run as (container(s) {plain(unknown_user)} set no `user`, and their Dockerfile was not read)?"
            emit("ECS_CONTAINER_PRIVILEGE", "Security", resource, "UNKNOWN",
                 f"{label}: container(s) {plain(unknown_user)} set no `user`, so they run as the image's default user, which is root unless the "
                 "image sets USER; the Dockerfile was not among the files read.", question, URL["ecs"] + "#ecs-4", evidence=ev, target=target,
                 question=question)
        else:
            emit("ECS_CONTAINER_PRIVILEGE", "Security", resource, "PASS",
                 f"{label}: no container runs privileged, and the essential containers run as a non-root user.",
                 "Keep the non-root user in the image and the task definition.", URL["ecs"] + "#ecs-4", weight=2, severity="MEDIUM", evidence=ev, target=target)
    static, secretish = [], []
    for c in containers:
        for name in c.get("environment_names") or []:
            if name.upper() in STATIC_CREDENTIALS:
                static.append(f"{name} ({c['name']})")
            elif name != "PWD" and SECRET_NAME.search(name) and not REFERENCE_NAME.search(name):
                secretish.append(f"{name} ({c['name']})")
    referenced = sorted({s for c in containers for s in c.get("secrets") or []})
    if static:
        emit("ECS_SECRETS_IN_ENVIRONMENT", "Security", resource, "FAIL",
             f"{label}: plain environment variables {plain(static)} carry static AWS credentials (the values were not collected). Anyone who can "
             "describe the task definition can read them.",
             "Remove the keys, give the task an IAM task role instead, and rotate the exposed access key.", URL["ecs"] + "#ecs-8",
             weight=3, severity="HIGH", evidence=ev, target=target)
    elif secretish:
        emit("ECS_SECRETS_IN_ENVIRONMENT", "Security", resource, "WARN",
             f"{label}: environment variables {plain(secretish)} look like secrets but are passed as plain `environment` values, not through "
             "`secrets` (values were not collected, so whether they hold a secret or a reference is not known).",
             "If they hold credentials, move them to Secrets Manager or Parameter Store and reference them under `secrets`, so the value is "
             "not readable from the task definition; a variable that only names a secret can stay.", URL["secrets"], weight=2, severity="MEDIUM",
             evidence=ev, target=target)
    else:
        emit("ECS_SECRETS_IN_ENVIRONMENT", "Security", resource, "PASS",
             f"{label}: no environment variable name looks like a credential" + (f"; secrets come through `secrets` ({plain(referenced)})." if referenced else "."),
             "Keep credentials in Secrets Manager or Parameter Store referenced through `secrets`.", URL["ecs"] + "#ecs-8", weight=2,
             severity="MEDIUM", evidence=ev, target=target)
    if not windows:
        writable = [c["name"] for c in essential if not c.get("readonly_root_filesystem")]
        emit("ECS_READONLY_ROOT_FILESYSTEM", "Security", resource, "WARN" if writable else "PASS",
             (f"{label}: container(s) {plain(writable)} can write to their root file system." if writable else
              f"{label}: the essential containers mount their root file system read-only."),
             "Consider `readonlyRootFilesystem: true` with a writable volume only for the paths the process writes (for example /tmp); "
             "it keeps a compromised process from changing the image's files.", URL["ecs"] + "#ecs-5", weight=1, severity="LOW", evidence=ev, target=target)
    missing = [c["name"] for c in essential if not c.get("health_check")]
    emit("ECS_CONTAINER_HEALTH_CHECK", "Reliability", resource, "WARN" if missing else "PASS",
         (f"{label}: essential container(s) {plain(missing)} have no container health check, so ECS replaces the task only when the process "
          "exits or a load balancer health check fails." if missing else f"{label}: every essential container has a container health check."),
         "Consider a `healthCheck` command that exercises the service (an HTTP call to a health endpoint, for example) with a start period that "
         "covers start-up; the deployment circuit breaker then also sees unhealthy tasks.", URL["health"], weight=1, severity="LOW", evidence=ev, target=target)


def judge_eks(emit, comp, resource, label):
    eks = comp.get("eks")
    if comp["kind"] != "eks.cluster" or not eks:
        return
    upgrade = [i for i in eks["insights"] if i.get("category") == "UPGRADE_READINESS"]
    if eks.get("insights_read") and upgrade:
        ids = sorted({e for i in upgrade for e in i["evidence_ids"]})
        bad = [i for i in upgrade if i.get("status") in ("ERROR", "WARNING")]
        if bad:
            parts = []
            for i in bad[:3]:
                deps = [f"{d.get('usage')} -> {d.get('replacedWith') or 'removed'} (stops in {d.get('stopServingVersion')})" for d in i.get("deprecations") or [] if d.get("usage")]
                parts.append(f"'{i.get('name')}' {i.get('status')} for Kubernetes {i.get('kubernetes_version')}" + (f": {plain(deps, 3)}" if deps else ""))
            status = "FAIL" if any(i.get("status") == "ERROR" for i in bad) else "WARN"
            emit("EKS_UPGRADE_INSIGHTS", "Reliability", resource, status,
                 f"{label}: {len(bad)} of {len(upgrade)} upgrade-readiness insights need action before the next Kubernetes version: {'; '.join(parts)}.",
                 "Update the manifests, charts and clients that call the deprecated APIs to the replacement API version, then check that the "
                 "insight passes before upgrading the control plane.", URL["insights"], weight=2, severity="MEDIUM", evidence=ids,
                 subject=f"EKS {comp['name']} deprecated API use")
        elif all(i.get("status") == "PASSING" for i in upgrade):
            emit("EKS_UPGRADE_INSIGHTS", "Reliability", resource, "PASS",
                 f"{label}: all {len(upgrade)} upgrade-readiness insights pass for Kubernetes {upgrade[0].get('kubernetes_version')}.",
                 "Check the insights again before each upgrade; they refresh daily.", URL["insights"], weight=2, severity="MEDIUM", evidence=ids)
        else:
            emit("EKS_UPGRADE_INSIGHTS", "Reliability", resource, "UNKNOWN",
                 f"{label}: upgrade-readiness insights report UNKNOWN status (not enough audit-log data yet).",
                 "Look at the cluster insights again after the cluster has run for a day.", URL["insights"], evidence=ids)
    judged = [a for a in eks["addons"] if a.get("default")]
    if judged:
        behind = [a for a in judged if a["behind"]]
        ids = sorted({e for a in judged for e in a["evidence_ids"]})
        version = comp["platform"].get("kubernetes_version")
        emit("EKS_ADDON_VERSION", "Operational Excellence", resource, "WARN" if behind else "PASS",
             (f"{label}: add-on(s) {plain([a['name'] + ' ' + str(a['version']) + ' (default ' + str(a['default']) + ')' for a in behind])} are older than the "
              f"default version for Kubernetes {version}." if behind else
              f"{label}: the {len(judged)} add-on(s) {'is' if len(judged) == 1 else 'are'} at or above the default version for Kubernetes {version}."),
             "Update the add-ons to the default version (one minor version at a time for vpc-cni) before or with the next cluster upgrade, "
             "checking the add-on's release notes for configuration changes.", URL["addon"], weight=1, severity="LOW", evidence=ids,
             subject=f"EKS {comp['name']} add-ons behind default" if behind else None)


def judge_runtimes(emit, comp, resource, label, target, now):
    checked = RUNTIME_TABLE.get("checked_on", "unknown")
    for rt in comp.get("primary_runtimes") or []:
        info = rt.get("support")
        if rt.get("lambda") or not info:
            continue  # Lambda runtimes are judged by LAMBDA_RUNTIME_DEPRECATED; Go and others have no curated dates
        where = f"{rt['name']} {rt['version']}" + (" or later" if rt.get("minimum") else "") + f" ({rt.get('from')}, {rt.get('where')})"
        who = f" ({info['distribution']} dates; other distributions differ)" if info.get("distribution") else ""
        ev = [rt["evidence_id"]] if rt.get("evidence_id") else comp["evidence_ids"][:1]
        rtarget = f"{rt['name']} in {comp['name']}"
        subject = f"{rt['name']} {rt['version']} in {comp['name']}"
        urls = [URL["transform"], info["source"]]
        state = info["status"]
        if state in ("ended", "ending", "below_table"):
            ended = state != "ending"
            when = (f"end of support {info['end']} ({'passed ' + str(-info['days']) + ' days ago' if info['days'] < 0 else 'in ' + str(info['days']) + ' days'})"
                    if info.get("end") else "older than every line in the support table")
            status = "WARN" if rt.get("minimum") or not ended else "FAIL"
            observation = (f"{label} declares {where}; {rt['name']} {info['key']}{who}: {when}; table checked {checked}." +
                           (" Only a lower bound is declared, so the version that runs is not visible." if rt.get("minimum") else ""))
            emit("RUNTIME_END_OF_SUPPORT", "Security", resource, status, observation,
                 f"Plan the upgrade to a supported {rt['name']} line before the date and run the test suite on it; after end of support no security "
                 "fixes arrive. AWS Transform custom offers language-version upgrade transformations that make the code changes for review.",
                 urls, weight=3, severity="HIGH" if status == "FAIL" else "MEDIUM", evidence=ev, target=rtarget, subject=subject,
                 related_pillars=["Operational Excellence"], confidence=rt.get("origin"))
        elif state in ("supported", "no_end_date"):
            when = f"supported until {info['end']} (in {info['days']} days)" if info.get("end") else "no announced end date; it follows the lifecycle of the Windows version it runs on"
            emit("RUNTIME_END_OF_SUPPORT", "Security", resource, "PASS", f"{label} declares {where}; {rt['name']} {info['key']}{who}: {when}; table checked {checked}.",
                 "Track the vendor's support dates and upgrade before the line ends.", urls, weight=3, severity="MEDIUM", evidence=ev, target=rtarget,
                 confidence=rt.get("origin"))
        if info.get("legacy") and state not in ("ended", "below_table"):
            emit("RUNTIME_UPGRADE_CANDIDATE", "Operational Excellence", resource, "WARN",
                 f"{label} runs {rt['name']} {rt['version']} ({rt.get('from')}), an older line that is still supported"
                 + (f" until {info['end']}" if info.get("end") else "") + f". The upgrade path is {info['legacy']}.",
                 "Consider the upgrade as a planned modernization step rather than an urgent fix: AWS Transform automates language-version upgrades "
                 "(for example Java 8 to 17 or 21) and, through AWS Transform for Windows, .NET Framework to cross-platform .NET; the team reviews and tests the result.",
                 URL["transform"], weight=1, severity="LOW", evidence=ev, target=rtarget, subject=subject, confidence=rt.get("origin"))
    for sdk in comp.get("sdks") or []:
        entry = SDK_TABLE["sdks"].get(sdk["key"])
        ev = [sdk["evidence_id"]] if sdk.get("evidence_id") else comp["evidence_ids"][:1]
        starget = f"{sdk['label']} in {comp['name']}"
        if entry:
            end = parse_date(entry.get("end_of_support"))
            days = (end - now).days if end else None
            status = "FAIL" if end is None or days < 0 else ("WARN" if days <= 365 else "PASS")
            when = (f"end of support {end.isoformat()} ({'passed ' + str(-days) + ' days ago' if days < 0 else 'in ' + str(days) + ' days'})" if end else "end of support")
            emit("AWS_SDK_END_OF_SUPPORT", "Security", resource, status,
                 f"{label} depends on {sdk['label']} ({sdk['dependency']} {sdk.get('version') or 'unpinned'} in {sdk['manifest']}); {when}; table checked {SDK_TABLE.get('checked_on')}.",
                 f"Migrate to {entry['upgrade_to']}; AWS Transform custom offers AWS SDK migration transformations (for example Java v1 to v2) that make the "
                 "code changes for review.", [URL["transform"], entry["source"]], weight=2, severity="HIGH" if status == "FAIL" else "MEDIUM",
                 evidence=ev, target=starget, subject=f"{sdk['label']} in {comp['name']}", related_pillars=["Operational Excellence"],
                 confidence="source_declared")
        elif sdk["key"] in SDK_TABLE.get("current", {}):
            emit("AWS_SDK_END_OF_SUPPORT", "Security", resource, "PASS",
                 f"{label} depends on {sdk['label']} ({sdk['dependency']} {sdk.get('version') or 'unpinned'} in {sdk['manifest']}), a current major version.",
                 "Keep the SDK within its supported major version and update it with the other dependencies.", SDK_TABLE["source"], weight=2,
                 severity="MEDIUM", evidence=ev, target=starget, confidence="source_declared")


def link_findings(doc, checks):
    """Record, on each component, the ids of the software findings about it (the report links them)."""
    for comp in doc.get("components") or []:
        targets = {comp.get("target")} | {f"{rt['name']} in {comp['name']}" for rt in comp.get("primary_runtimes") or []} | \
                  {f"{s['label']} in {comp['name']}" for s in comp.get("sdks") or []}
        comp["finding_ids"] = [c["id"] for c in checks if c.get("rule_id") in RULES and
                               ((comp.get("resource_id") and c.get("resource_id") == comp["resource_id"]) or (c.get("target") and c["target"] in targets))]
    return doc
