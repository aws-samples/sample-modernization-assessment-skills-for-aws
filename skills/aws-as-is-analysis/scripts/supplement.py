#!/usr/bin/env python3
"""Read-only workload enrichment and scope resolution after collect.py. Python stdlib + AWS CLI v2.

Follows the scoped workload instead of the whole account:

1. Stacks named by scope.json (type=stack), stacks carrying the scope tags (type=tag), or every stack
   (type=account, capped): describe-stacks without Output/Parameter values, the original template,
   and the stack resource list.
2. Scope resolution: inventory resources whose identifiers match a stack physical ID or the scope tags,
   plus every inventory resource inside a VPC that is itself in scope (this picks up resources created
   outside CloudFormation, such as load balancers made by the AWS Load Balancer Controller or EKS nodes).
   Written to scope-resources.json with the reason for each resource.
3. Type-driven metadata for in-scope resources (listener rules and attributes, WAF association, task
   definitions and task placement, EKS node groups/add-ons/access entries, ElastiCache, secret rotation
   metadata, ECR settings, IAM role policy documents, pipelines and builds, alarm subscriptions,
   Bedrock invocation logging and guardrails, optional pinned source files).
4. Software evidence: Amazon Inspector findings and scan coverage for the in-scope EC2 instances, Lambda functions
   and the ECR images the task definitions run, only for scan types the account status reports ENABLED (metadata
   only, at most --max-findings per resource); ECR basic scan results as the fallback when Inspector does not scan
   ECR; EKS upgrade insights, the default add-on version for the cluster's Kubernetes version and Fargate profiles;
   dependency manifests (package.json, requirements.txt, pom.xml, *.csproj, Dockerfile ...) first among the pinned
   source files. Nothing starts a scan, creates an export or reads code snippets.

Every operation is a describe/list/get metadata call checked against an allowlist. Secret values,
decrypted parameters, object contents, log events and database data are never requested. Values under
sensitive keys, task definition environment values and inline credential patterns are redacted before
anything is written; the record names what was removed. Output matches merge_supplementary_evidence.py.

  python3 supplement.py --as-is RUN/03-as-is --scope RUN/scope.json --profile P --output RUN/03-supplementary
  python3 supplement.py --as-is RUN/03-as-is --scope RUN/scope.json --environment --output RUN/03-supplementary
"""
import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import threading

HERE = Path(__file__).resolve().parent
READ_VERBS = ("describe-", "list-", "get-", "batch-get-")
DENY = {
    ("secretsmanager", "get-secret-value"), ("ssm", "get-parameter"), ("ssm", "get-parameters"),
    ("ssm", "get-parameters-by-path"), ("s3api", "get-object"), ("logs", "get-log-events"),
    ("logs", "get-query-results"), ("lambda", "get-function"), ("kms", "decrypt"),
    ("dynamodb", "get-item"), ("ecr", "get-login-password"), ("ecr", "get-authorization-token"),
    ("sts", "get-session-token"), ("codecommit", "get-blob"), ("eks", "get-token"),
    # Source code of a Lambda code-vulnerability finding, and image layer content.
    ("inspector2", "batch-get-code-snippet"), ("ecr", "get-download-url-for-layer"),
}
SENSITIVE_KEY = re.compile(r"(?i)(password|passwd|secret(?!sarn|arn|name|manager|id)|token|apikey|api_key|privatekey|credential|masteruserpassword)")
NON_SECRET_KEYS = {"HttpTokens", "imagePullCredentialsType", "HttpPutResponseHopLimit", "SecretsManagerSecretArn",
                   "KmsKeyId", "AuthTokenEnabled", "AuthTokenLastModifiedDate", "TokenValidity"}
SAFE_REF = re.compile(r"(?i)^(\{\{resolve:|arn:aws[a-z-]*:secretsmanager|arn:aws[a-z-]*:ssm|!Ref|\$\{)")
INLINE = [
    (re.compile(r"(?i)(password|passwd|pwd|secret|token|api[_-]?key)([ \t]*[=:][ \t]*)(['\"]?)(?!\{\{resolve:|!|\$\{|\[REDACTED)[^\s'\"]{4,}"), r"\1\2\3[REDACTED]"),
    (re.compile(r"AKIA[0-9A-Z]{16}"), "[REDACTED-AKID]"),
    (re.compile(r"(X-Amz-(?:Signature|Credential|Security-Token)=)[^&\"\s]+"), r"\1[REDACTED]"),
]
# Lists of {name, value} environment variables: ECS container definitions and task overrides, CodeBuild projects and builds.
ENV_LISTS = {"environment", "environmentVariables", "environmentVariablesOverride"}
AUTH_FATAL = {"ExpiredToken", "ExpiredTokenException", "InvalidClientTokenId", "UnrecognizedClientException",
              "SignatureDoesNotMatch"}
ACCOUNT_LEVEL = {"iam.account-summary", "s3.account-public-access-block"}


def load_collect():
    spec = importlib.util.spec_from_file_location("supplement_collect", HERE / "collect.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_probe():
    """The manifest parser the host probe ships, so CodeCommit files and host roots are classified the same way."""
    spec = importlib.util.spec_from_file_location("supplement_probe", HERE / "_host_probe.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


PROBE = load_probe()
SKIP_FOLDERS = re.compile(r"(?i)^(\.|node_modules$|vendor$|tests?$|docs?$|examples?$|dist$|build$|target$|bin$|obj$)")


def now():
    return datetime.now(timezone.utc).isoformat()


def checked_arguments(arguments):
    """Guard for every CLI invocation: list form only (no shell), the program name is a literal at the call site
    (`["aws", *checked_arguments(...)]`, resolved through PATH exactly as shutil.which resolved it), and every argument
    is a string without NUL or newline. Arguments come from our own tables, resource identifiers read from AWS
    responses, or validated CLI options."""
    if not isinstance(arguments, (list, tuple)) or not arguments:
        raise ValueError("command arguments must be a non-empty list")
    for item in arguments:
        if not isinstance(item, str) or "\x00" in item or "\n" in item or "\r" in item:
            raise ValueError("command arguments must be strings without control characters")
    return list(arguments)


def redact(value, path, removed):
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            here = f"{path}.{key}"
            if (SENSITIVE_KEY.search(key) and key not in NON_SECRET_KEYS and isinstance(item, str)
                    and not SAFE_REF.match(item)):
                out[key] = "[REDACTED]"
                removed.append(here)
            elif key in ENV_LISTS and isinstance(item, list):
                # Environment variable values can be credentials: only the names (and CodeBuild's value type) are kept.
                out[key] = [dict({"name": e.get("name"), "value": "[REDACTED]"}, **({"type": e["type"]} if e.get("type") else {}))
                            if isinstance(e, dict) else e for e in item]
                removed.append(here + "[*].value")
            elif key == "Variables" and isinstance(item, dict) and path.endswith(".Environment"):
                out[key] = {name: "[REDACTED]" for name in item}
                removed.append(here + ".*")
            else:
                out[key] = redact(item, here, removed)
        return out
    if isinstance(value, list):
        return [redact(item, f"{path}[{i}]", removed) for i, item in enumerate(value)]
    if isinstance(value, str) and not value.startswith("arn:"):
        for pattern, replacement in INLINE:
            changed = pattern.sub(replacement, value)
            if changed != value:
                removed.append(path + " (inline pattern)")
                value = changed
    return value


def strip_stacks(data):
    for stack in data.get("Stacks", []):
        stack.pop("Outputs", None)
        stack["Parameters"] = [{"ParameterKey": p.get("ParameterKey")} for p in stack.get("Parameters", [])]
    return data


def decode_user_data(data):
    raw = (data.get("UserData") or {}).get("Value") or ""
    try:
        text = base64.b64decode(raw).decode("utf-8", "replace")
    except ValueError:
        text = ""
    return {"InstanceId": data.get("InstanceId"), "UserData": {"Decoded": text}}


def decode_launch_templates(data):
    for version in data.get("LaunchTemplateVersions", []):
        user = (version.get("LaunchTemplateData") or {}).get("UserData")
        if user:
            try:
                version["LaunchTemplateData"]["UserData"] = {"Decoded": base64.b64decode(user).decode("utf-8", "replace")}
            except ValueError:
                version["LaunchTemplateData"]["UserData"] = {"Decoded": ""}
    return data


def decode_file(limit):
    def transform(data):
        raw = base64.b64decode(data.get("fileContent", "") or b"")
        return {"filePath": data.get("filePath"), "blobId": data.get("blobId"), "commitId": data.get("commitId"),
                "fileSize": data.get("fileSize"), "content": raw.decode("utf-8", "replace")[:limit]}
    return transform


def trim_builds(data):
    keys = ("id", "buildStatus", "startTime", "endTime", "sourceVersion", "resolvedSourceVersion", "currentPhase")
    return {"builds": [{k: b.get(k) for k in keys} for b in data.get("builds", [])]}


def redact_subscriptions(data):
    return {"Subscriptions": [{"Protocol": s.get("Protocol"), "SubscriptionArn": (s.get("SubscriptionArn") or "")[:120],
                               "Endpoint": "[REDACTED]"} for s in data.get("Subscriptions", [])]}


# ---- software evidence: Inspector, ECR basic scanning, EKS insights and add-on versions -----------------------------
ECR_IMAGE = re.compile(r"^(\d{12})\.dkr\.ecr\.([a-z0-9-]+)\.amazonaws\.com(?:\.cn)?/([^:@]+)(?::([^@]+))?(?:@(sha256:[0-9a-f]{64}))?$")
FINDING_KEYS = ("findingArn", "type", "severity", "inspectorScore", "status", "fixAvailable", "exploitAvailable",
                "firstObservedAt", "lastObservedAt")
PACKAGE_KEYS = ("name", "version", "release", "epoch", "fixedInVersion", "packageManager")


def ecr_image(reference, account, region):
    """(repository, tag, digest) of an image in this account's ECR registry in the run's region, else None."""
    match = ECR_IMAGE.match(str(reference or ""))
    if not match or match.group(1) != account or match.group(2) != region:
        return None
    return match.group(3), match.group(4), match.group(5)


def string_filter(*values):
    return [{"comparison": "EQUALS", "value": v} for v in values]


def trim_findings(data):
    """Inspector findings as metadata: type, severity, score, CVE, package name, installed and fixed version, fix and
    exploit availability, resource and dates. Descriptions, remediation text, code snippets and file locations of code
    findings are dropped. `truncated` says more findings exist than the --max-items cap kept."""
    out = []
    for f in data.get("findings") or []:
        item = {k: f.get(k) for k in FINDING_KEYS if f.get(k) is not None}
        if f.get("type") == "CODE_VULNERABILITY":
            code = f.get("codeVulnerabilityDetails") or {}
            item["code"] = {k: code.get(k) for k in ("detectorName", "ruleId", "cwes") if code.get(k)}
        else:
            item["title"] = str(f.get("title") or "")[:120]
        details = f.get("packageVulnerabilityDetails") or {}
        if details:
            item["vulnerabilityId"] = details.get("vulnerabilityId")
            item["relatedVulnerabilities"] = (details.get("relatedVulnerabilities") or [])[:5]
            item["packages"] = [{k: p.get(k) for k in PACKAGE_KEYS if p.get(k) not in (None, "")}
                                for p in (details.get("vulnerablePackages") or [])[:5]]
        resources = []
        for r in (f.get("resources") or [])[:3]:
            d = r.get("details") or {}
            image = d.get("awsEcrContainerImage") or {}
            entry = {"type": r.get("type"), "id": r.get("id")}
            if image:
                entry["image"] = {k: image.get(k) for k in ("repositoryName", "imageTags", "imageHash", "inUseCount", "lastInUseAt") if image.get(k) is not None}
            if d.get("awsLambdaFunction"):
                entry["function"] = {k: d["awsLambdaFunction"].get(k) for k in ("functionName", "runtime", "version")}
            resources.append(entry)
        item["resources"] = resources
        out.append(item)
    return {"findings": out, "kept": len(out), "truncated": bool(data.get("NextToken") or data.get("nextToken"))}


def trim_coverage(data):
    out = []
    for c in data.get("coveredResources") or []:
        meta = c.get("resourceMetadata") or {}
        item = {k: c.get(k) for k in ("resourceId", "resourceType", "scanType", "scanMode", "lastScannedAt") if c.get(k) is not None}
        item["scanStatus"] = {k: (c.get("scanStatus") or {}).get(k) for k in ("statusCode", "reason")}
        image = meta.get("ecrImage") or {}
        if image:
            item["image"] = {k: image.get(k) for k in ("tags", "inUseCount", "lastInUseAt", "imagePulledAt") if image.get(k) is not None}
        if meta.get("ecrRepository"):
            item["repository"] = {k: meta["ecrRepository"].get(k) for k in ("name", "scanFrequency")}
        if meta.get("lambdaFunction"):
            item["function"] = {k: meta["lambdaFunction"].get(k) for k in ("functionName", "runtime")}
        if meta.get("ec2"):
            item["ec2"] = {k: meta["ec2"].get(k) for k in ("amiId", "platform")}
        out.append(item)
    return {"coveredResources": out, "truncated": bool(data.get("NextToken") or data.get("nextToken"))}


def trim_image_scan(data):
    """ECR basic scan result of one image: status, severity counts (complete even when the list is capped) and the
    first findings as CVE, severity, package and installed version. Descriptions and links are dropped."""
    found = data.get("imageScanFindings") or {}
    items = []
    for x in found.get("findings") or []:
        attrs = {a.get("key"): a.get("value") for a in x.get("attributes") or [] if isinstance(a, dict)}
        items.append({"name": x.get("name"), "severity": x.get("severity"), "package": attrs.get("package_name"),
                      "version": attrs.get("package_version")})
    enhanced = trim_findings({"findings": [dict(f, type=f.get("type") or "PACKAGE_VULNERABILITY") for f in found.get("enhancedFindings") or []]})["findings"]
    return {"repositoryName": data.get("repositoryName"), "imageId": data.get("imageId"),
            "imageScanStatus": {k: (data.get("imageScanStatus") or {}).get(k) for k in ("status", "description")},
            "imageScanCompletedAt": found.get("imageScanCompletedAt"), "vulnerabilitySourceUpdatedAt": found.get("vulnerabilitySourceUpdatedAt"),
            "findingSeverityCounts": found.get("findingSeverityCounts") or {}, "findings": items, "enhancedFindings": enhanced,
            "truncated": bool(data.get("NextToken") or data.get("nextToken"))}


def trim_insights(data):
    keys = ("id", "name", "category", "kubernetesVersion", "insightStatus", "lastRefreshTime")
    return {"insights": [{k: i.get(k) for k in keys} for i in data.get("insights") or []]}


def trim_insight(data):
    """One EKS insight: status, the deprecated APIs with their replacement and the version that stops serving them, the
    add-on compatibility it checked and up to 20 affected Kubernetes resources."""
    i = data.get("insight") or {}
    summary = i.get("categorySpecificSummary") or {}
    return {"insight": {
        **{k: i.get(k) for k in ("id", "name", "category", "kubernetesVersion", "insightStatus", "lastRefreshTime")},
        "deprecationDetails": [dict({k: d.get(k) for k in ("usage", "replacedWith", "stopServingVersion", "startServingReplacementVersion")},
                                    clientStats=[{k: c.get(k) for k in ("userAgent", "numberOfRequestsLast30Days", "lastRequestTime")}
                                                 for c in (d.get("clientStats") or [])[:5]])
                               for d in (summary.get("deprecationDetails") or [])[:20]],
        "addonCompatibilityDetails": [{"name": a.get("name"), "compatibleVersions": (a.get("compatibleVersions") or [])[:5]}
                                      for a in (summary.get("addonCompatibilityDetails") or [])[:20]],
        "resources": [{"kubernetesResourceUri": r.get("kubernetesResourceUri"), "status": (r.get("insightStatus") or {}).get("status")}
                      for r in (i.get("resources") or [])[:20]]}}


def version_key(text):
    return [int(n) for n in re.findall(r"\d+", str(text or ""))[:6]]


def trim_addon_versions(cluster_version):
    def transform(data):
        out = []
        for addon in data.get("addons") or []:
            compatible = [v for v in addon.get("addonVersions") or []
                          if any(c.get("clusterVersion") == cluster_version for c in v.get("compatibilities") or [])]
            default = next((v.get("addonVersion") for v in compatible for c in v.get("compatibilities") or []
                            if c.get("clusterVersion") == cluster_version and c.get("defaultVersion")), None)
            ordered = sorted((v.get("addonVersion") for v in compatible if v.get("addonVersion")), key=version_key, reverse=True)
            out.append({"addonName": addon.get("addonName"), "clusterVersion": cluster_version, "defaultVersion": default,
                        "latestVersion": ordered[0] if ordered else None, "compatibleVersions": ordered[:10]})
        return {"addons": out}
    return transform


# CloudFormation service -> the inventory type prefixes (collect.py `service.kind`) its resources can have.
CFN_SERVICE = {
    "EC2": {"ec2"}, "ECS": {"ecs"}, "EKS": {"eks"}, "RDS": {"rds"}, "ElastiCache": {"elasticache"}, "ElasticLoadBalancingV2": {"elbv2"},
    "ElasticLoadBalancing": {"elb"}, "Lambda": {"lambda"}, "S3": {"s3"}, "SQS": {"sqs"}, "SNS": {"sns"}, "DynamoDB": {"dynamodb"},
    "IAM": {"iam"}, "KMS": {"kms"}, "Logs": {"logs"}, "CloudWatch": {"cloudwatch"}, "Events": {"events"}, "StepFunctions": {"stepfunctions"},
    "ApiGateway": {"apigateway"}, "ApiGatewayV2": {"apigatewayv2"}, "SecretsManager": {"secretsmanager"}, "CodeBuild": {"codebuild"},
    "CodePipeline": {"codepipeline"}, "CodeCommit": {"codecommit"}, "ECR": {"ecr"}, "AutoScaling": {"autoscaling"},
    "CloudFront": {"cloudfront"}, "Route53": {"route53"}, "WAFv2": {"wafv2"}, "Cognito": {"cognito"}, "Bedrock": {"bedrock"},
    "Glue": {"glue"}, "Athena": {"athena"}, "OpenSearchService": {"opensearch"}, "MSK": {"kafka"}, "Kinesis": {"kinesis"},
    "EFS": {"efs"}, "CertificateManager": {"acm"}, "SSM": {"ssm"}, "Backup": {"backup"}, "Redshift": {"redshift"},
}

class Supplement:
    def __init__(self, args, inventory, manifest, scope):
        self.args, self.inventory, self.manifest, self.scope = args, inventory, manifest, scope
        collect = load_collect()
        self.env = collect.environment(args.profile)
        self.aws = shutil.which("aws")
        if not self.aws:
            raise ValueError("AWS CLI v2 missing")
        self.records, self.lock, self.used, self.fatal = [], threading.Lock(), 0, False
        self.region = inventory["regions"][0]
        self.inspector_enabled, self.inspector_known = set(), False
        self.images_seen, self.repos_used, self.addon_versions_seen, self.image_records = set(), set(), set(), {}
        self.by_native = {}
        for r in inventory["resources"]:
            for key in self.identifiers(r):
                self.by_native.setdefault(key, []).append(r["id"])

    @staticmethod
    def identifiers(resource):
        keys = {resource["native_id"], resource.get("name") or ""}
        a = resource["attributes"]
        for k in ("Arn", "LoadBalancerArn", "TargetGroupArn", "DBClusterIdentifier", "DBInstanceIdentifier", "GroupId",
                  "InstanceId", "VpcId" if resource["type"] == "ec2.vpc" else "", "SubnetId" if resource["type"] == "ec2.subnet" else "",
                  "TopicArn", "QueueUrl", "FunctionName", "logGroupName", "AlarmName", "clusterName", "serviceName", "name"):
            if k and isinstance(a.get(k), str):
                keys.add(a[k])
        if resource["type"] == "ecs.service" and isinstance(a.get("serviceArn"), str):
            keys.add(a["serviceArn"])
        return {k for k in keys if k}

    # ---- calls -------------------------------------------------------------------------------
    def plan(self, service, operation, *arguments, kind="configuration", origin="workload", locator="",
             resource_ids=(), complete=True, transform=None, empty_ok=False):
        if not operation.startswith(READ_VERBS) or (service, operation) in DENY:
            raise ValueError(f"operation not allowed: {service} {operation}")
        with self.lock:
            rid = f"s{len(self.records) + 1:04d}"
            record = {"id": rid, "service": service, "operation": operation, "region": self.region,
                      "arguments": [str(a) for a in arguments], "collection_method": "aws_cli",
                      "collected_at": None, "evidence_kind": kind, "response_complete": complete,
                      "resource_ids": sorted(set(resource_ids)),
                      "provenance": {"origin": origin, "locator": locator, "redactions": []}}
            self.records.append(record)
        return record, transform, empty_ok

    def execute(self, planned):
        record, transform, empty_ok = planned
        record["collected_at"] = now()
        with self.lock:
            over = self.used >= self.args.max_calls
            if not over:
                self.used += 1
        if self.fatal or over:
            record.update(status="skipped", error_code="auth_failed" if self.fatal else "supplement_budget_exhausted",
                          raw_path=None, sha256=None, raw_format="json")
            return None
        argv = [record["service"], record["operation"], *record["arguments"], "--region", self.region,
                "--output", "json", "--no-cli-pager"] + (["--profile", self.args.profile] if self.args.profile else [])
        try:
            response = subprocess.run(["aws", *checked_arguments(argv)], capture_output=True, text=True, env=self.env,  # nosec B603 B607 - see checked_arguments
                                      timeout=self.args.timeout)
        except subprocess.TimeoutExpired:
            record.update(status="error", error_code="timeout", return_code=-1, raw_path=None, sha256=None,
                          raw_format="json", validation_error="timeout")
            return None
        record["return_code"] = response.returncode
        if response.returncode:
            match = re.search(r"\(([A-Za-z0-9_.-]+)\)", response.stderr)
            code = match.group(1) if match else "cli_or_network_error"
            status = "error"
            if code in AUTH_FATAL:
                status, self.fatal = "expired_token", True
            elif "AccessDenied" in code or "Unauthorized" in code or "not authorized" in response.stderr:
                status = "access_denied"
            elif "Throttl" in code or code in {"RequestLimitExceeded", "TooManyRequestsException"}:
                status = "throttled"
            elif any(w in code for w in ("NotFound", "NoSuch", "NotExist")) or "does not exist" in response.stderr:
                status = "not_found"
            record.update(status=status, error_code=code, raw_path=None, sha256=None, raw_format="json")
            return None
        text = response.stdout.strip()
        if not text:
            if not empty_ok:
                record.update(status="error", error_code="blank_stdout", validation_error="blank stdout",
                              raw_path=None, sha256=None, raw_format="json")
                return None
            data = {}
        else:
            try:
                data = json.loads(text)
            except json.JSONDecodeError:
                record.update(status="error", error_code="parse_error", validation_error="invalid JSON",
                              raw_path=None, sha256=None, raw_format="json")
                return None
        if transform:
            data = transform(data)
        removed = []
        data = redact(data, "$", removed)
        body = json.dumps(data, indent=1, ensure_ascii=False, default=str).encode()
        name = f"{record['id']}-{record['service']}-{record['operation']}.json"
        (self.args.output / name).write_bytes(body)
        record.update(status="ok", error_code=None, raw_path=name, sha256=hashlib.sha256(body).hexdigest(), raw_format="json")
        record["provenance"]["redactions"] = sorted(set(removed))[:200]
        return data

    def run(self, planned):
        """Execute planned calls concurrently; return payloads in plan order."""
        if not planned:
            return []
        with ThreadPoolExecutor(max_workers=max(1, min(self.args.max_workers, len(planned)))) as pool:
            return list(pool.map(self.execute, planned))

    # ---- discovery ---------------------------------------------------------------------------
    def inv_ids_of(self, cfn_type, native):
        """inv_ids for a stack resource, kept to inventory resources of its service: a physical ID is often a plain name
        ("shopnow"), and an ECS cluster and an EKS cluster of that name are different resources of different stacks."""
        found = self.inv_ids(native)
        service = CFN_SERVICE.get(str(cfn_type or "").split("::")[1] if str(cfn_type or "").count("::") >= 2 else "")
        if not service:
            return found
        return {rid for rid in found if (rid.split(":")[2].split(".")[0] if rid.count(":") >= 3 else "") in service}

    def inv_ids(self, *natives):
        found = set()
        for n in natives:
            if not n:
                continue
            for key, ids in self.by_native.items():
                if key == n or (len(n) > 8 and (key.endswith("/" + n) or key.endswith(":" + n))):
                    found.update(ids)
        return found

    def stacks(self):
        wl = self.scope["workload"]
        excluded = set(wl.get("exclude_stacks") or [])
        if wl["type"] == "stack":
            return [s for s in wl["stack_names"] if s not in excluded]
        listing = self.run([self.plan("cloudformation", "describe-stacks", locator="stack names and tags only",
                                      transform=lambda d: {"Stacks": [{"StackName": s.get("StackName"), "Tags": s.get("Tags", []),
                                                                        "StackStatus": s.get("StackStatus")} for s in d.get("Stacks", [])]})])[0] or {}
        names = []
        for s in listing.get("Stacks", []):
            if s["StackName"] in excluded or str(s.get("StackStatus", "")).startswith("DELETE"):
                continue
            tags = {t.get("Key"): t.get("Value") for t in s.get("Tags", [])}
            if wl["type"] == "account" or all(tags.get(k) == v for k, v in (wl.get("tags") or {}).items()):
                names.append(s["StackName"])
        return names[: self.args.max_stacks]

    def collect(self):
        names = self.stacks()
        plans = []
        for name in names:
            plans += [self.plan("cloudformation", "describe-stacks", "--stack-name", name, origin=name,
                                locator="Stacks[0] (Outputs and Parameter values dropped)", transform=strip_stacks),
                      self.plan("cloudformation", "get-template", "--stack-name", name, "--template-stage", "Original",
                                kind="template_declared", origin=name, locator="TemplateBody"),
                      self.plan("cloudformation", "list-stack-resources", "--stack-name", name, origin=name,
                                locator="StackResourceSummaries")]
        results = self.run(plans)
        stack_resources = []
        templates = {}
        for i, name in enumerate(names):
            templates[name] = (results[3 * i + 1] or {}).get("TemplateBody")
            for r in (results[3 * i + 2] or {}).get("StackResourceSummaries", []):
                stack_resources.append(dict(r, StackName=name))
        scope = self.resolve_scope(names, stack_resources)
        self.enrich(stack_resources, scope, templates)
        return names, scope

    def resolve_scope(self, names, stack_resources):
        reasons = {}

        def add(rid, why):
            reasons.setdefault(rid, set()).add(why)
        for r in stack_resources:
            for rid in self.inv_ids_of(r.get("ResourceType"), r.get("PhysicalResourceId")):
                add(rid, f"stack:{r['StackName']}/{r['LogicalResourceId']}")
        tags = self.scope["workload"].get("tags") or {}
        if tags:
            for res in self.inventory["resources"]:
                a = res["attributes"]
                found = {t.get("Key") or t.get("key"): t.get("Value") or t.get("value") for t in (a.get("Tags") or a.get("tags") or []) if isinstance(t, dict)}
                if isinstance(a.get("tags"), dict):
                    found.update(a["tags"])
                if all(found.get(k) == v for k, v in tags.items()):
                    add(res["id"], "tag")
        if self.scope["workload"]["type"] == "account":
            for res in self.inventory["resources"]:
                add(res["id"], "account")
        by_id = {r["id"]: r for r in self.inventory["resources"]}
        vpcs = {by_id[rid]["native_id"] for rid in reasons if by_id[rid]["type"] == "ec2.vpc"}
        subnet_vpc = {r["native_id"]: r["attributes"].get("VpcId") for r in self.inventory["resources"] if r["type"] == "ec2.subnet"}
        for res in self.inventory["resources"]:
            vpc = self.vpc_of(res, subnet_vpc)
            if vpc in vpcs and res["id"] not in reasons:
                add(res["id"], f"in-scope-vpc:{vpc}")
        scoped_instances = {by_id[rid]["native_id"] for rid in reasons if by_id[rid]["type"] == "ec2.instance"}
        for res in self.inventory["resources"]:
            if res["type"] == "ec2.volume" and any(x.get("InstanceId") in scoped_instances for x in res["attributes"].get("Attachments", [])):
                add(res["id"], "attached-to-scoped-instance")
            # The SSM record of a scoped instance (OS name and version) belongs to that instance, not to a VPC.
            if res["type"] == "ssm.managed-instance" and res["native_id"] in scoped_instances:
                add(res["id"], "managed-instance-of-scoped-instance")
        # Context: the VPCs and subnets of scoped resources whose VPC is not itself in scope are kept as
        # placement context so the diagram can show where those resources sit.
        for rid in list(reasons):
            vpc = self.vpc_of(by_id[rid], subnet_vpc)
            for res in self.inventory["resources"]:
                if vpc and vpc not in vpcs and ((res["type"] == "ec2.vpc" and res["native_id"] == vpc) or
                                                 (res["type"] == "ec2.subnet" and res["attributes"].get("VpcId") == vpc)):
                    add(res["id"], f"placement-context:{vpc}")
        for res in self.inventory["resources"]:
            # Account posture, discovery summaries and account-wide settings are not workload resources; the review
            # reads them through their `level` marker, so they stay out of the workload scope here.
            if res["type"] in ACCOUNT_LEVEL or (res.get("level") == "account" and res["type"] != "cloudtrail.trail"):
                reasons.pop(res["id"], None)
            elif res["type"] == "cloudtrail.trail":
                add(res["id"], "account-level-governance")
        return {"resources": [{"id": rid, "reasons": sorted(why)} for rid, why in sorted(reasons.items())],
                "vpcs": sorted(vpcs), "stack_resources": [
                    {k: r.get(k) for k in ("StackName", "LogicalResourceId", "PhysicalResourceId", "ResourceType")}
                    for r in stack_resources]}

    @staticmethod
    def vpc_of(res, subnet_vpc):
        a = res["attributes"]
        if res["type"] == "ec2.vpc":
            return res["native_id"]
        def field(name, key):
            value = a.get(name)
            return value.get(key) if isinstance(value, dict) else None
        vpc = a.get("VpcId") or field("resourcesVpcConfig", "vpcId") or field("DBSubnetGroup", "VpcId")
        if vpc:
            return vpc
        if a.get("SubnetId"):
            return subnet_vpc.get(a["SubnetId"])
        subnets = (((a.get("networkConfiguration") or {}).get("awsvpcConfiguration") or {}).get("subnets") or [])
        return subnet_vpc.get(subnets[0]) if subnets else None

    def enrich(self, stack_resources, scope, templates):
        scoped = {x["id"] for x in scope["resources"]}
        res = [r for r in self.inventory["resources"] if r["id"] in scoped]
        typed = lambda kind: [r for r in res if r["type"] == kind]  # noqa: E731
        by_type = {}
        for r in stack_resources:
            by_type.setdefault(r.get("ResourceType"), []).append(r)
        phys = lambda t: sorted({r["PhysicalResourceId"] for r in by_type.get(t, []) if r.get("PhysicalResourceId")})  # noqa: E731
        plans = []

        # Load balancers: every scoped LB, including ones created outside CloudFormation.
        for lb in typed("elbv2.load-balancer"):
            arn, ids = lb["native_id"], [lb["id"]]
            plans.append(self.plan("elbv2", "describe-load-balancer-attributes", "--load-balancer-arn", arn, resource_ids=ids))
            if lb["attributes"].get("Type") == "application":
                plans.append(self.plan("wafv2", "get-web-acl-for-resource", "--resource-arn", arn, resource_ids=ids, empty_ok=True))
            for listener in (lb["observations"].get("listeners", {}).get("data") or {}).get("Listeners", []):
                plans.append(self.plan("elbv2", "describe-rules", "--listener-arn", listener["ListenerArn"], resource_ids=ids))
        for tg in typed("elbv2.target-group"):
            plans.append(self.plan("elbv2", "describe-target-group-attributes", "--target-group-arn", tg["native_id"], resource_ids=[tg["id"]]))
        # API Gateway: stage throttling, tracing and logging, authorizers, usage plans (the agent-facing edge).
        rest = typed("apigateway.rest-api")
        for api in rest:
            ids = [api["id"]]
            plans.append(self.plan("apigateway", "get-stages", "--rest-api-id", api["native_id"], resource_ids=ids))
            plans.append(self.plan("apigateway", "get-authorizers", "--rest-api-id", api["native_id"], resource_ids=ids, empty_ok=True))
        if rest:
            plans.append(self.plan("apigateway", "get-usage-plans", locator="usage plans (throttle and quota only; API key values are not read)",
                                   resource_ids=[a["id"] for a in rest], empty_ok=True,
                                   transform=lambda d: {"items": [{k: p.get(k) for k in ("id", "name", "apiStages", "throttle", "quota")}
                                                                  for p in d.get("items") or []]}))
        for api in typed("apigatewayv2.api"):
            ids = [api["id"]]
            plans.append(self.plan("apigatewayv2", "get-stages", "--api-id", api["native_id"], resource_ids=ids))
            plans.append(self.plan("apigatewayv2", "get-authorizers", "--api-id", api["native_id"], resource_ids=ids, empty_ok=True))
        # ECS: task definitions, running task placement.
        clusters = {}
        for svc in typed("ecs.service"):
            a = svc["attributes"]
            if a.get("taskDefinition"):
                plans.append(self.plan("ecs", "describe-task-definition", "--task-definition", a["taskDefinition"],
                                       locator="taskDefinition (environment values redacted)", resource_ids=[svc["id"]]))
            if a.get("clusterArn"):
                clusters.setdefault(a["clusterArn"], []).append(svc["id"])
        if typed("ecs.service"):
            plans.append(self.plan("application-autoscaling", "describe-scalable-targets", "--service-namespace", "ecs",
                                   resource_ids=[x["id"] for x in typed("ecs.service")]))
        for cluster, ids in clusters.items():
            plans.append(self.plan("ecs", "list-tasks", "--cluster", cluster, "--desired-status", "RUNNING", resource_ids=ids))
        # EKS
        for eks in typed("eks.cluster"):
            name, ids = eks["attributes"].get("name") or eks["native_id"], [eks["id"]]
            for op in ("list-nodegroups", "list-addons", "list-access-entries", "list-pod-identity-associations", "list-fargate-profiles"):
                plans.append(self.plan("eks", op, "--cluster-name", name, resource_ids=ids))
            plans.append(self.plan("eks", "list-insights", "--cluster-name", name, resource_ids=ids, transform=trim_insights,
                                   locator="upgrade-readiness and configuration insights (status only)"))
        # EC2 instances: bootstrap and management state (no command execution).
        instances = typed("ec2.instance")
        for inst in instances[: self.args.max_instances]:
            plans.append(self.plan("ec2", "describe-instance-attribute", "--instance-id", inst["native_id"], "--attribute", "userData",
                                   kind="template_declared", locator="UserData decoded, inline secrets redacted",
                                   resource_ids=[inst["id"]], transform=decode_user_data))
            profile = (inst["attributes"].get("IamInstanceProfile") or {}).get("Arn")
            if profile:
                plans.append(self.plan("iam", "get-instance-profile", "--instance-profile-name", profile.rsplit("/", 1)[-1], resource_ids=[inst["id"]]))
        if instances:
            plans.append(self.plan("ssm", "describe-instance-information", "--filters",
                                   "Key=InstanceIds,Values=" + ",".join(i["native_id"] for i in instances[:50]),
                                   resource_ids=[i["id"] for i in instances[:50]]))
        for lt in phys("AWS::EC2::LaunchTemplate"):
            plans.append(self.plan("ec2", "describe-launch-template-versions", "--launch-template-id", lt, "--versions", "$Latest",
                                   kind="template_declared", locator="UserData decoded, inline secrets redacted", transform=decode_launch_templates))
        # Engine lifecycle: standard-support end dates for every RDS/Aurora engine major version and for the
        # Kubernetes versions in use. Judged in review against today's date (RDS_ENGINE_VERSION_SUPPORT, EKS_VERSION_SUPPORT).
        engines = {}
        for db in typed("rds.instance") + typed("rds.cluster"):
            engine, version = db["attributes"].get("Engine"), str(db["attributes"].get("EngineVersion") or "")
            if engine and version:
                major = version.split(".")[0] if not str(engine).startswith("aurora") or version[:1].isdigit() else version.split(".mysql_aurora.")[0]
                if str(engine) in ("mysql", "aurora-mysql", "mariadb") and version.count(".") >= 1:
                    major = ".".join(version.split(".")[:2])
                engines.setdefault((engine, major), []).append(db["id"])
        for (engine, major), ids in sorted(engines.items()):
            plans.append(self.plan("rds", "describe-db-major-engine-versions", "--engine", engine, "--major-engine-version", major,
                                   locator="lifecycle support dates for this major version", resource_ids=ids, empty_ok=True))
        if typed("eks.cluster"):
            plans.append(self.plan("eks", "describe-cluster-versions", locator="Kubernetes version support dates",
                                   resource_ids=[c["id"] for c in typed("eks.cluster")]))
        # Data tier
        for cluster in typed("rds.cluster"):
            plans.append(self.plan("rds", "describe-db-cluster-snapshots", "--db-cluster-identifier", cluster["native_id"],
                                   "--max-items", "20", complete=False, locator="latest 20 snapshots", resource_ids=[cluster["id"]]))
        for group in phys("AWS::ElastiCache::ReplicationGroup"):
            plans.append(self.plan("elasticache", "describe-replication-groups", "--replication-group-id", group))
        for cache in phys("AWS::ElastiCache::CacheCluster"):
            plans.append(self.plan("elasticache", "describe-cache-clusters", "--cache-cluster-id", cache, "--show-cache-node-info"))
        for secret in phys("AWS::SecretsManager::Secret"):
            plans.append(self.plan("secretsmanager", "describe-secret", "--secret-id", secret, locator="metadata only; no GetSecretValue"))
        if typed("rds.cluster") or typed("rds.instance") or typed("dynamodb.table") or by_type.get("AWS::EFS::FileSystem"):
            plans += [self.plan("backup", "list-backup-plans"), self.plan("backup", "list-protected-resources")]
        # Containers registry
        repos = [p.rsplit("/", 1)[-1] if p.startswith("arn:") else p for p in phys("AWS::ECR::Repository")]
        if repos:
            plans.append(self.plan("ecr", "describe-repositories", "--repository-names", *repos))
            for repo in repos:
                plans.append(self.plan("ecr", "describe-images", "--repository-name", repo, "--max-items", "20", complete=False,
                                       locator="up to 20 images"))
        # Delivery
        for pipeline in phys("AWS::CodePipeline::Pipeline"):
            plans += [self.plan("codepipeline", "get-pipeline", "--name", pipeline),
                      self.plan("codepipeline", "get-pipeline-state", "--name", pipeline),
                      self.plan("codepipeline", "list-pipeline-executions", "--pipeline-name", pipeline, "--max-items", "20",
                                complete=False, locator="latest 20 executions")]
        projects = phys("AWS::CodeBuild::Project")
        if projects:
            plans.append(self.plan("codebuild", "batch-get-projects", "--names", *projects))
        if self.args.source_files and phys("AWS::CodeCommit::Repository"):
            plans.append(self.plan("codecommit", "list-repositories", locator="names and IDs only"))
        # Observability: log groups in scope plus the newest stream of each (is anything still being written?),
        # CloudWatch agent metrics for EC2 hosts, and the alarms that cover scoped resources (judged in review).
        log_groups = sorted(set(phys("AWS::Logs::LogGroup")) | {g["native_id"] for g in typed("logs.group")})
        for group in log_groups:
            plans.append(self.plan("logs", "describe-log-groups", "--log-group-name-prefix", group))
            plans.append(self.plan("logs", "describe-log-streams", "--log-group-name", group, "--order-by", "LastEventTime",
                                   "--descending", "--max-items", "1", complete=False, locator="newest stream: name and lastEventTimestamp only",
                                   resource_ids=self.inv_ids(group) & scoped,
                                   transform=lambda d: {"logStreams": [{k: x.get(k) for k in ("logStreamName", "lastEventTimestamp", "lastIngestionTime")}
                                                                       for x in d.get("logStreams", [])[:1]]}))
        if instances:
            plans.append(self.plan("cloudwatch", "list-metrics", "--namespace", "CWAgent", "--max-items", "50", complete=False,
                                   locator="CloudWatch agent metric names and dimensions (no values)",
                                   resource_ids=[i["id"] for i in instances[:50]],
                                   transform=lambda d: {"Metrics": [{"MetricName": m.get("MetricName"),
                                                                     "InstanceIds": sorted({x.get("Value") for x in m.get("Dimensions", []) if x.get("Name") == "InstanceId"})}
                                                                    for m in d.get("Metrics", [])]}))
        for topic in sorted(set(phys("AWS::SNS::Topic")) | {t["native_id"] for t in typed("sns.topic")}):
            plans.append(self.plan("sns", "list-subscriptions-by-topic", "--topic-arn", topic, transform=redact_subscriptions,
                                   resource_ids=self.inv_ids(topic) & scoped))
        for dash in phys("AWS::CloudWatch::Dashboard"):
            plans.append(self.plan("cloudwatch", "get-dashboard", "--dashboard-name", dash))
        for rule in phys("AWS::Events::Rule"):
            plans.append(self.plan("events", "describe-rule", "--name", rule.split("|")[-1]))
        # GenAI governance: only when the workload declares Bedrock use.
        text = json.dumps(templates, default=str) + json.dumps([r["attributes"] for r in res], default=str)
        if re.search(r"bedrock", text, re.I):
            plans += [self.plan("bedrock", "get-model-invocation-logging-configuration", empty_ok=True,
                                locator="account/region invocation logging"),
                      self.plan("bedrock", "list-guardrails", locator="guardrails defined in region")]
        # Software evidence: Inspector findings and coverage of instances and functions; images follow the task definitions.
        plans += self.software_plans(typed)
        # Images the pods of an imported Kubernetes export run (03-kubernetes, written before this helper): each ECR image
        # of this account and region once, like a task definition image, so the in-use repository reads below skip them.
        plans += self.kubernetes_image_plans(scoped)
        self.scoped, self.roles_seen = scoped, set()
        self.repo_ids = set(phys("AWS::CodeCommit::Repository"))
        for arn in phys("AWS::IAM::Role"):
            plans += self.role_plans(arn if arn.startswith("arn:") else f"role/{arn}", set())
        pending = plans
        while pending:  # follow discoveries wave by wave until nothing new is planned
            results = self.run(pending)
            pending = [x for planned, data in zip(pending, results) if data for x in self.follow(planned[0], data)]
        # Repositories no task definition runs (images pulled by EKS pods): the images Inspector marks as in use.
        self.run(self.repository_plans(typed, repos))

    # ---- software evidence ---------------------------------------------------------------------------------------
    def inspector_types(self):
        """(scan types Amazon Inspector reports ENABLED in the run's region, whether that status could be read)."""
        for r in self.inventory["resources"]:
            if r["type"] == "inspector2.account-status" and r.get("region") == self.region:
                if (r.get("collection") or {}).get("status", "ok") != "ok":
                    return set(), False
                accounts = r["attributes"].get("accounts") or []
                state = (accounts[0] if accounts else {}).get("resourceState") or {}
                return {k for k, v in state.items() if isinstance(v, dict) and v.get("status") == "ENABLED"}, True
        return set(), False

    def finding_plan(self, criteria, ids, label):
        cap = str(getattr(self.args, "max_findings", 50))
        criteria = dict(criteria, findingStatus=string_filter("ACTIVE"))
        return self.plan("inspector2", "list-findings", "--filter-criteria", json.dumps(criteria, separators=(",", ":")),
                         "--sort-criteria", "field=SEVERITY,sortOrder=DESC", "--max-items", cap, complete=False,
                         resource_ids=ids, transform=trim_findings,
                         locator=f"active findings of {label}: at most {cap}, most severe first; metadata only")

    def coverage_plan(self, criteria, ids, label):
        return self.plan("inspector2", "list-coverage", "--filter-criteria", json.dumps(criteria, separators=(",", ":")),
                         resource_ids=ids, transform=trim_coverage, locator=f"Inspector scan status of {label}")

    def software_plans(self, typed):
        """Inspector findings (capped per resource) and scan coverage of the scoped EC2 instances and Lambda functions,
        only for the scan types the account status reports ENABLED."""
        self.inspector_enabled, self.inspector_known = self.inspector_types()
        enabled, cap, plans = self.inspector_enabled, getattr(self.args, "max_scan_targets", 30), []
        if "ec2" in enabled:
            instances = [i for i in typed("ec2.instance") if (i["attributes"].get("State") or {}).get("Name", "running") == "running"][:cap]
            for inst in instances:
                plans.append(self.finding_plan({"resourceId": string_filter(inst["native_id"])}, [inst["id"]], inst["native_id"]))
            for k in range(0, len(instances), 10):  # a filter takes at most ten values
                part = instances[k:k + 10]
                plans.append(self.coverage_plan({"resourceId": string_filter(*[i["native_id"] for i in part])}, [i["id"] for i in part], "EC2 instances"))
        if enabled & {"lambda", "lambdaCode"}:
            functions = [(f, f["attributes"].get("FunctionName") or f["name"]) for f in typed("lambda.function")[:cap]]
            for fn, name in functions:
                plans.append(self.finding_plan({"lambdaFunctionName": string_filter(name)}, [fn["id"]], f"function {name}"))
            for k in range(0, len(functions), 10):
                part = functions[k:k + 10]
                plans.append(self.coverage_plan({"lambdaFunctionName": string_filter(*[n for _, n in part])}, [f["id"] for f, _ in part], "Lambda functions"))
        return plans

    def kubernetes_image_plans(self, scoped):
        """Findings and scan status of the images in the user workloads of RUN/03-kubernetes, when scope.json records the
        person's Kubernetes inspection and k8s_import.py wrote that directory. Records name the EKS cluster the export is
        bound to when it is in scope."""
        folder = getattr(self.args, "kubernetes", None)
        if folder is None and self.scope.get("kubernetes_inspection") and getattr(self.args, "scope", None):
            folder = Path(self.args.scope).resolve().parent / "03-kubernetes"
        if not folder or not (Path(folder) / "kubernetes-manifest.json").is_file():
            return []
        spec = importlib.util.spec_from_file_location("supplement_k8s_import", HERE / "k8s_import.py")
        k8s = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(k8s)
        meta, document, _ = k8s.verify_dir(folder, self.inventory)
        bound = (meta.get("binding") or {}).get("resource_id")
        ids = [bound] if bound and bound in scoped else []
        include = (self.scope.get("kubernetes_inspection") or {}).get("include_namespaces") or []
        self.kubernetes_images = sorted(k8s.user_images(document, include))
        return [p for image in self.kubernetes_images for p in self.image_plans(image, ids)]

    def image_plans(self, image, ids):
        """Findings and scan status of one ECR image a task definition runs: Inspector when it scans ECR, otherwise the
        ECR basic scan result. Images of other accounts or regions and public images are not read; each image once."""
        ref = ecr_image(image, self.inventory["account_id"], self.region)
        if ref in self.images_seen:  # another service runs the same image: its records name that service too
            for record in self.image_records.get(ref, []):
                record["resource_ids"] = sorted(set(record["resource_ids"]) | set(ids))
            return []
        if not ref or len(self.images_seen) >= getattr(self.args, "max_scan_targets", 30):
            return []
        self.images_seen.add(ref)
        planned = self.image_plan_list(ref, ids)
        self.image_records[ref] = [p[0] for p in planned]
        return planned

    def image_plan_list(self, ref, ids):
        repo, tag, digest = ref
        self.repos_used.add(repo)
        label = f"{repo}@{digest[:19]}" if digest else f"{repo}:{tag or 'latest'}"
        if "ecr" in self.inspector_enabled:
            criteria = {"ecrImageRepositoryName": string_filter(repo)}
            criteria.update({"ecrImageHash": string_filter(digest)} if digest else {"ecrImageTags": string_filter(tag or "latest")})
            coverage = {"ecrRepositoryName": string_filter(repo)}
            if not digest:
                coverage["ecrImageTags"] = string_filter(tag or "latest")
            return [self.finding_plan(criteria, ids, f"image {label}"), self.coverage_plan(coverage, ids, f"image {label}")]
        cap = str(getattr(self.args, "max_findings", 50))
        return [self.plan("ecr", "describe-image-scan-findings", "--repository-name", repo, "--image-id",
                          f"imageDigest={digest}" if digest else f"imageTag={tag or 'latest'}", "--max-items", cap,
                          complete=False, resource_ids=ids, transform=trim_image_scan,
                          locator=f"ECR basic scan of {label}: severity counts and at most {cap} findings")]

    def repository_plans(self, typed, repos):
        """For EKS workloads (no Kubernetes API access): findings and coverage of the images in the scoped repositories
        that no task definition runs and that Inspector reports as in use by a task or pod."""
        if "ecr" not in self.inspector_enabled or not typed("eks.cluster"):
            return []
        names = set(repos) | {r["attributes"].get("repositoryName") or r["name"] for r in typed("ecr.repository")}
        clusters = [c["id"] for c in typed("eks.cluster")]
        in_use = [{"lowerInclusive": 1, "upperInclusive": 1000000}]
        plans = []
        for repo in sorted(n for n in names - self.repos_used if n)[: getattr(self.args, "max_scan_targets", 30)]:
            ids = clusters + [r["id"] for r in typed("ecr.repository") if (r["attributes"].get("repositoryName") or r["name"]) == repo]
            plans += [self.finding_plan({"ecrImageRepositoryName": string_filter(repo), "ecrImageInUseCount": in_use}, ids, f"in-use images of {repo}"),
                      self.coverage_plan({"ecrRepositoryName": string_filter(repo), "ecrImageInUseCount": in_use}, ids, f"in-use images of {repo}")]
        return plans

    def cluster_version(self, ids):
        for r in self.inventory["resources"]:
            if r["id"] in ids and r["type"] == "eks.cluster" and r["attributes"].get("version"):
                return str(r["attributes"]["version"])
        return None

    def role_plans(self, arn, ids):
        name = arn.rsplit("/", 1)[-1]
        if name in self.roles_seen:
            return []
        self.roles_seen.add(name)
        ids = set(ids) & self.scoped
        return [self.plan("iam", op, "--role-name", name, origin=arn, resource_ids=ids)
                for op in ("get-role", "list-attached-role-policies", "list-role-policies")]

    def follow(self, record, data):
        """Plan the next metadata calls a successful response makes possible."""
        op, ids, args = (record["service"], record["operation"]), record["resource_ids"], record["arguments"]
        out = []
        if op == ("ecs", "describe-task-definition"):
            td = data.get("taskDefinition", {})
            for key in ("taskRoleArn", "executionRoleArn"):
                if td.get(key):
                    out += self.role_plans(td[key], ids)
            for container in td.get("containerDefinitions") or []:
                out += self.image_plans(container.get("image"), ids)
        elif op == ("ecs", "list-tasks") and data.get("taskArns"):
            out.append(self.plan("ecs", "describe-tasks", "--cluster", args[1], "--tasks", *data["taskArns"][:20],
                                 locator="task placement (AZ, subnet)", resource_ids=ids,
                                 transform=lambda d: {"tasks": [{k: t.get(k) for k in ("taskArn", "group", "availabilityZone", "lastStatus",
                                                                                       "taskDefinitionArn", "attachments", "healthStatus")}
                                                                for t in d.get("tasks", [])]}))
        elif op == ("eks", "list-nodegroups"):
            out += [self.plan("eks", "describe-nodegroup", "--cluster-name", args[1], "--nodegroup-name", ng, resource_ids=ids)
                    for ng in data.get("nodegroups", [])]
        elif op == ("eks", "describe-nodegroup") and (data.get("nodegroup") or {}).get("nodeRole"):
            out += self.role_plans(data["nodegroup"]["nodeRole"], ids)
        elif op == ("eks", "list-addons"):
            out += [self.plan("eks", "describe-addon", "--cluster-name", args[1], "--addon-name", a, resource_ids=ids)
                    for a in data.get("addons", [])]
        elif op == ("eks", "describe-addon"):
            name, version = (data.get("addon") or {}).get("addonName"), self.cluster_version(ids)
            if name and version and (name, version) not in self.addon_versions_seen:
                self.addon_versions_seen.add((name, version))
                out.append(self.plan("eks", "describe-addon-versions", "--addon-name", name, "--kubernetes-version", version,
                                     resource_ids=ids, transform=trim_addon_versions(version),
                                     locator=f"default and latest {name} versions for Kubernetes {version}"))
        elif op == ("eks", "list-insights"):
            flagged = [i for i in data.get("insights") or [] if (i.get("insightStatus") or {}).get("status") in ("ERROR", "WARNING") and i.get("id")]
            out += [self.plan("eks", "describe-insight", "--cluster-name", args[1], "--id", i["id"], resource_ids=ids, transform=trim_insight,
                              locator="insight status, deprecated APIs and affected resources") for i in flagged[:10]]
        elif op == ("eks", "list-fargate-profiles"):
            out += [self.plan("eks", "describe-fargate-profile", "--cluster-name", args[1], "--fargate-profile-name", n, resource_ids=ids)
                    for n in (data.get("fargateProfileNames") or [])[:10]]
        elif op == ("eks", "describe-fargate-profile") and (data.get("fargateProfile") or {}).get("podExecutionRoleArn"):
            out += self.role_plans(data["fargateProfile"]["podExecutionRoleArn"], ids)
        elif op == ("eks", "list-pod-identity-associations"):
            out += [self.plan("eks", "describe-pod-identity-association", "--cluster-name", args[1], "--association-id",
                              a["associationId"], resource_ids=ids) for a in data.get("associations", [])]
        elif op == ("eks", "describe-pod-identity-association") and (data.get("association") or {}).get("roleArn"):
            out += self.role_plans(data["association"]["roleArn"], ids)
        elif op == ("iam", "get-instance-profile"):
            for role in (data.get("InstanceProfile") or {}).get("Roles", []):
                out += self.role_plans(role["Arn"], ids)
        elif op == ("iam", "list-role-policies"):
            out += [self.plan("iam", "get-role-policy", "--role-name", args[1], "--policy-name", name, origin=record["provenance"]["origin"],
                              locator="inline policy document", resource_ids=ids) for name in data.get("PolicyNames", [])]
        elif op == ("iam", "list-attached-role-policies"):
            # AWS managed policies are public; only customer managed documents are fetched.
            out += [self.plan("iam", "get-policy", "--policy-arn", p["PolicyArn"], origin=record["provenance"]["origin"], resource_ids=ids)
                    for p in data.get("AttachedPolicies", []) if ":aws:policy/" not in p["PolicyArn"]]
        elif op == ("iam", "get-policy"):
            policy = data.get("Policy") or {}
            out.append(self.plan("iam", "get-policy-version", "--policy-arn", policy.get("Arn", ""), "--version-id",
                                 policy.get("DefaultVersionId", "v1"), origin=record["provenance"]["origin"],
                                 locator="default policy version document", resource_ids=ids))
        elif op == ("codebuild", "batch-get-projects"):
            for project in data.get("projects", []):
                if project.get("serviceRole"):
                    out += self.role_plans(project["serviceRole"], set())
                out.append(self.plan("codebuild", "list-builds-for-project", "--project-name", project["name"], "--max-items", "10",
                                     complete=False, locator="latest 10 builds"))
        elif op == ("codebuild", "list-builds-for-project") and data.get("ids"):
            out.append(self.plan("codebuild", "batch-get-builds", "--ids", *data["ids"][:10], complete=False, transform=trim_builds))
        elif op == ("codepipeline", "get-pipeline") and (data.get("pipeline") or {}).get("roleArn"):
            out += self.role_plans(data["pipeline"]["roleArn"], set())
        elif op == ("codecommit", "list-repositories"):
            for repo in data.get("repositories", []):
                if repo.get("repositoryId") in self.repo_ids or repo.get("repositoryName") in self.repo_ids:
                    out.append(self.plan("codecommit", "get-repository", "--repository-name", repo["repositoryName"], origin=repo["repositoryName"]))
        elif op == ("codecommit", "get-repository"):
            meta = data.get("repositoryMetadata") or {}
            out.append(self.plan("codecommit", "get-branch", "--repository-name", meta.get("repositoryName", ""), "--branch-name",
                                 meta.get("defaultBranch") or "main", origin=meta.get("repositoryName", "")))
        elif op == ("codecommit", "get-branch"):
            commit = (data.get("branch") or {}).get("commitId")
            if commit:
                out.append(self.plan("codecommit", "get-folder", "--repository-name", args[1], "--commit-specifier", commit,
                                     "--folder-path", "/", kind="source_declared", origin=args[1], locator=f"@{commit}:/"))
                out[-1][0]["provenance"]["revision"] = commit
        elif op == ("codecommit", "get-folder"):
            repo, commit = args[1], record["provenance"]["revision"]
            depth = record["provenance"].get("depth", 0)
            files = [f["absolutePath"] for f in data.get("files", [])]
            # Dependency manifests first (package.json, requirements.txt, pom.xml, *.csproj, Dockerfile ...), then build and
            # entry files. A first-level subfolder (src/, service/) contributes its manifests only.
            key = lambda p: (PROBE.manifest_kind(p) is None, not re.search(r"(buildspec|\.ya?ml|app\.|main\.|server\.)", p), p)  # noqa: E731
            chosen = sorted(files, key=key)
            chosen = chosen[: self.args.source_files] if depth == 0 else [f for f in chosen if PROBE.manifest_kind(f)][:5]
            for path in chosen:
                out.append(self.plan("codecommit", "get-file", "--repository-name", repo, "--commit-specifier", commit, "--file-path", path,
                                     kind="source_declared", origin=repo, locator=f"@{commit}:{path}", transform=decode_file(20000)))
                out[-1][0]["provenance"]["revision"] = commit
            if depth == 0:
                folders = [f.get("absolutePath") for f in data.get("subFolders") or [] if f.get("absolutePath") and not SKIP_FOLDERS.match(f.get("relativePath") or f["absolutePath"])]
                for folder in sorted(folders)[:4]:
                    out.append(self.plan("codecommit", "get-folder", "--repository-name", repo, "--commit-specifier", commit,
                                         "--folder-path", folder, kind="source_declared", origin=repo, locator=f"@{commit}:/{folder}"))
                    out[-1][0]["provenance"].update(revision=commit, depth=1)
        return out


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--as-is", type=Path, required=True, help="03-as-is snapshot from collect.py")
    parser.add_argument("--scope", type=Path, required=True, help="scope.json from aws-cli-setup")
    auth = parser.add_mutually_exclusive_group(required=True)
    auth.add_argument("--profile", help="the run's AWS profile (an empty value means the environment credentials)")
    auth.add_argument("--environment", action="store_true", help="the AWS_* credentials in the environment, as for collect.py")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--max-calls", type=int, default=400)
    parser.add_argument("--max-workers", type=int, default=8)
    parser.add_argument("--max-stacks", type=int, default=20)
    parser.add_argument("--max-instances", type=int, default=30)
    parser.add_argument("--source-files", type=int, default=25, help="pinned CodeCommit files to read for in-scope build projects (0 = none)")
    parser.add_argument("--max-findings", type=int, default=50, help="Inspector or ECR scan findings kept per resource (most severe first)")
    parser.add_argument("--max-scan-targets", type=int, default=30, help="instances, functions and images whose findings are read, per kind")
    parser.add_argument("--timeout", type=int, default=60)
    parser.add_argument("--kubernetes", type=Path, help="RUN/03-kubernetes from k8s_import.py (default: next to scope.json when scope.json "
                                                          "records kubernetes_inspection): plan the reads for the images its pods run")
    args = parser.parse_args()
    args.profile = (args.profile or "").strip() or None
    shared = load_collect()
    problem = (shared.verify_skill_files() or shared.assessment_gate(args.output)
               or shared.identity_problem(args.scope, args.profile))
    if problem:
        print(f"Supplement stopped: {problem}", file=sys.stderr)
        return 1
    try:
        inventory = json.loads((args.as_is / "inventory.json").read_text(encoding="utf-8"))
        manifest = json.loads((args.as_is / "collection-manifest.json").read_text(encoding="utf-8"))
        scope = json.loads(args.scope.read_text(encoding="utf-8"))
        if scope.get("account_id") != inventory["account_id"]:
            raise ValueError("scope.json account differs from the snapshot")
        if args.output.exists():
            raise ValueError("output exists; use a fresh directory")
        args.output.mkdir(parents=True)
        job = Supplement(args, inventory, manifest, scope)
        stacks, resolved = job.collect()
        records = [r for r in job.records if r.get("status")]
        if not records:
            raise ValueError("no supplementary records")
        meta = {"schema_version": "1.0", "account_id": inventory["account_id"], "regions": [job.region],
                "stacks": stacks, "max_calls": args.max_calls, "calls_executed": job.used, "records": records}
        (args.output / "supplementary-manifest.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        scope_doc = {"schema_version": "1.0", "account_id": inventory["account_id"], "run_id": inventory["run_id"],
                     "workload": scope.get("workload_name"), "scope_type": scope["workload"]["type"], "stacks": stacks, **resolved}
        (args.output / "scope-resources.json").write_text(json.dumps(scope_doc, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        status = {}
        for r in records:
            status[r["status"]] = status.get(r["status"], 0) + 1
        print(json.dumps({"status": "collected", "records": len(records), "by_status": status, "stacks": len(stacks),
                          "in_scope_resources": len(resolved["resources"]), "output": str(args.output)}))
        return 0 if not job.fatal else 1
    except (ValueError, KeyError, OSError, subprocess.SubprocessError) as exc:
        print(f"Supplement stopped: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
