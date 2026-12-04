"""Software evidence: Inspector, ECR scan, EKS insight and add-on planning, environment value redaction, the software rules,
manifest and version parsing, next-step evidence, the AS-IS software table, the specialist briefs and the read-only guard.
All evidence is synthetic; no AWS calls."""
import argparse
import base64
from datetime import date
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zlib

from harness import completed, run_python

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "skills/aws-architecture-review/scripts"))
sys.path.insert(0, str(ROOT / "skills/aws-modernization-pathway/scripts"))


def load(name, relative):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


supplement = load("sw_supplement", "skills/aws-as-is-analysis/scripts/supplement.py")
probe = load("sw_probe", "skills/aws-as-is-analysis/scripts/_host_probe.py")
host = load("sw_host", "skills/aws-as-is-analysis/scripts/inspect_host.py")
review = load("sw_review", "skills/aws-architecture-review/scripts/review.py")
software = sys.modules["software"]
hook = load("sw_hook", "skills/moda-skill/scripts/hook.py")
next_steps = load("sw_next_steps", "skills/aws-modernization-pathway/scripts/next_steps.py")
report = load("sw_report", "skills/aws-modernization-pathway/scripts/assessment_report.py")
advice = load("sw_advice", "skills/aws-modernization-pathway/scripts/advice.py")

ACCOUNT, REGION = "111111111111", "us-east-1"
TODAY = date(2026, 12, 1)
REGISTRY = f"{ACCOUNT}.dkr.ecr.{REGION}.amazonaws.com"
SVC = f"arn:aws:ecs:{REGION}:{ACCOUNT}:service/main/api"
TD = f"arn:aws:ecs:{REGION}:{ACCOUNT}:task-definition/api:4"
SECRET_VALUE = "hunter2-not-a-real-secret"


def rid(kind, native):
    return f"{ACCOUNT}:{REGION}:{kind}:{native}"


def res(kind, native, attributes, evidence=("e0001",), level="workload", collection=None, name=None):
    r = {"id": rid(kind, native), "type": kind, "native_id": native, "name": name or native, "account_id": ACCOUNT, "region": REGION,
         "attributes": attributes, "observations": {}, "evidence_ids": list(evidence), "level": level}
    if collection:
        r["collection"] = collection
    return r


def account_status(**state):
    return res("inspector2.account-status", ACCOUNT, {"accounts": [{"resourceState": {k: {"status": v} for k, v in state.items()}}]},
               ["e0009"], level="account", collection={"status": "ok", "error_code": None})


# ---- planning ------------------------------------------------------------------------------------------------------
def planning_inventory(inspector):
    resources = [
        res("ec2.vpc", "vpc-1", {"VpcId": "vpc-1"}),
        res("ec2.instance", "i-1", {"InstanceId": "i-1", "VpcId": "vpc-1", "State": {"Name": "running"}}),
        res("lambda.function", f"arn:aws:lambda:{REGION}:{ACCOUNT}:function:orders-fn", {"FunctionName": "orders-fn", "Runtime": "python3.9"}, name="orders-fn"),
        res("ecs.service", SVC, {"serviceName": "api", "serviceArn": SVC, "taskDefinition": TD, "clusterArn": f"arn:aws:ecs:{REGION}:{ACCOUNT}:cluster/main"}, name="api"),
        res("eks.cluster", "shop", {"name": "shop", "version": "1.31", "resourcesVpcConfig": {"vpcId": "vpc-1"}}),
        res("ecr.repository", f"arn:aws:ecr:{REGION}:{ACCOUNT}:repository/app/storefront", {"repositoryName": "app/storefront"}, name="app/storefront"),
    ]
    if inspector is not None:
        resources.append(inspector)
    return {"schema_version": "1.0", "account_id": ACCOUNT, "run_id": "r1", "regions": [REGION], "services": ["ec2"], "resources": resources, "relationships": []}


FINDING = {"findingArn": f"arn:aws:inspector2:{REGION}:{ACCOUNT}:finding/" + "a" * 32, "type": "PACKAGE_VULNERABILITY", "severity": "CRITICAL",
           "inspectorScore": 9.8, "status": "ACTIVE", "fixAvailable": "YES", "exploitAvailable": "YES", "title": "CVE-2024-0001 - openssl",
           "description": "DESCRIPTION_MARKER long text", "remediation": {"recommendation": {"text": "REMEDIATION_MARKER"}},
           "firstObservedAt": "2026-11-01T00:00:00Z", "lastObservedAt": "2026-11-30T00:00:00Z",
           "packageVulnerabilityDetails": {"vulnerabilityId": "CVE-2024-0001", "sourceUrl": "https://example.invalid", "vulnerablePackages": [
               {"name": "openssl", "version": "3.0.2", "release": "0ubuntu1.10", "fixedInVersion": "3.0.2-0ubuntu1.12", "packageManager": "OS",
                "remediation": "REMEDIATION_MARKER", "filePath": "/usr/lib/x"}]},
           "resources": [{"type": "AWS_ECR_CONTAINER_IMAGE", "id": "img", "details": {"awsEcrContainerImage": {
               "repositoryName": "app/api", "imageTags": ["1a2b3c4d"], "imageHash": "sha256:" + "b" * 64, "author": "AUTHOR_MARKER"}}}]}
CODE_FINDING = {"findingArn": f"arn:aws:inspector2:{REGION}:{ACCOUNT}:finding/" + "c" * 32, "type": "CODE_VULNERABILITY", "severity": "HIGH",
                "status": "ACTIVE", "title": "CWE-117 TITLE_MARKER", "description": "CODE_DESCRIPTION_MARKER",
                "codeVulnerabilityDetails": {"detectorName": "log-injection", "cwes": ["CWE-117"], "filePath": {"fileName": "handler.py", "startLine": 10},
                                             "codeSnippet": "SNIPPET_MARKER"}, "resources": [{"type": "AWS_LAMBDA_FUNCTION", "id": "fn"}]}


def replies(command):
    service, operation = command[1], command[2]
    table = {
        ("cloudformation", "list-stack-resources"): {"StackResourceSummaries": [
            {"LogicalResourceId": "Vpc", "PhysicalResourceId": "vpc-1", "ResourceType": "AWS::EC2::VPC"},
            {"LogicalResourceId": "Api", "PhysicalResourceId": SVC, "ResourceType": "AWS::ECS::Service"},
            {"LogicalResourceId": "Fn", "PhysicalResourceId": "orders-fn", "ResourceType": "AWS::Lambda::Function"},
            {"LogicalResourceId": "Build", "PhysicalResourceId": "api-build", "ResourceType": "AWS::CodeBuild::Project"},
            {"LogicalResourceId": "Store", "PhysicalResourceId": "app/storefront", "ResourceType": "AWS::ECR::Repository"}]},
        ("cloudformation", "describe-stacks"): {"Stacks": [{"StackName": "app"}]},
        ("cloudformation", "get-template"): {"TemplateBody": "Resources: {}"},
        ("ecs", "describe-task-definition"): {"taskDefinition": {"taskDefinitionArn": TD, "family": "api", "revision": 4, "containerDefinitions": [
            {"name": "api", "image": f"{REGISTRY}/app/api:1a2b3c4d", "environment": [{"name": "DB_PASSWORD", "value": SECRET_VALUE}, {"name": "MODE", "value": "prod"}],
             "secrets": [{"name": "TOKEN", "valueFrom": f"arn:aws:secretsmanager:{REGION}:{ACCOUNT}:secret:t"}]},
            {"name": "sidecar", "image": "public.ecr.aws/docker/library/node:16"},
            {"name": "foreign", "image": f"222222222222.dkr.ecr.{REGION}.amazonaws.com/other/img:1"}]}},
        ("codebuild", "batch-get-projects"): {"projects": [{"name": "api-build", "environment": {"environmentVariables": [
            {"name": "DEPLOY_KEY", "value": SECRET_VALUE, "type": "PLAINTEXT"}]}}]},
        ("eks", "list-insights"): {"insights": [{"id": "ins-1", "name": "Deprecated APIs removed in 1.32", "category": "UPGRADE_READINESS", "kubernetesVersion": "1.32",
                                                 "insightStatus": {"status": "ERROR"}, "description": "x"},
                                                {"id": "ins-2", "category": "UPGRADE_READINESS", "insightStatus": {"status": "PASSING"}}]},
        ("eks", "describe-insight"): {"insight": {"id": "ins-1", "category": "UPGRADE_READINESS", "insightStatus": {"status": "ERROR"}, "categorySpecificSummary": {
            "deprecationDetails": [{"usage": "/apis/flowcontrol.apiserver.k8s.io/v1beta3", "replacedWith": "/apis/flowcontrol.apiserver.k8s.io/v1",
                                    "stopServingVersion": "1.32", "clientStats": [{"userAgent": "kube-controller-manager", "numberOfRequestsLast30Days": 10}]}]}}},
        ("eks", "list-addons"): {"addons": ["vpc-cni"]},
        ("eks", "describe-addon"): {"addon": {"addonName": "vpc-cni", "addonVersion": "v1.18.0-eksbuild.1", "clusterName": "shop"}},
        ("eks", "describe-addon-versions"): {"addons": [{"addonName": "vpc-cni", "addonVersions": [
            {"addonVersion": "v1.19.0-eksbuild.1", "compatibilities": [{"clusterVersion": "1.31", "defaultVersion": True}]},
            {"addonVersion": "v1.19.2-eksbuild.1", "compatibilities": [{"clusterVersion": "1.31", "defaultVersion": False}]},
            {"addonVersion": "v1.20.0-eksbuild.1", "compatibilities": [{"clusterVersion": "1.32", "defaultVersion": True}]}]}]},
        ("eks", "list-fargate-profiles"): {"fargateProfileNames": ["fp1"]},
        ("eks", "describe-fargate-profile"): {"fargateProfile": {"fargateProfileName": "fp1", "clusterName": "shop",
                                                                 "podExecutionRoleArn": f"arn:aws:iam::{ACCOUNT}:role/fp-role"}},
        ("inspector2", "list-findings"): {"findings": [FINDING, CODE_FINDING], "NextToken": "more"},
        ("inspector2", "list-coverage"): {"coveredResources": [{"resourceId": "i-1", "resourceType": "AWS_EC2_INSTANCE", "scanType": "PACKAGE",
                                                                "scanStatus": {"statusCode": "ACTIVE", "reason": "SUCCESSFUL"}, "resourceMetadata": {"ec2": {"tags": {"Owner": "x"}}}}]},
        ("ecr", "describe-image-scan-findings"): {"imageScanStatus": {"status": "COMPLETE"}, "imageScanFindings": {"findingSeverityCounts": {"HIGH": 2},
                                                  "findings": [{"name": "CVE-2023-1", "severity": "HIGH", "description": "DESCRIPTION_MARKER",
                                                                "attributes": [{"key": "package_name", "value": "zlib"}, {"key": "package_version", "value": "1.2.11"}]}]}},
    }
    return table.get((service, operation), {})


def plan_run(test, inspector, profile="p", **extra):
    tmp = tempfile.TemporaryDirectory()
    test.addCleanup(tmp.cleanup)
    out = Path(tmp.name) / "out"
    out.mkdir()
    commands = []

    def fake(command, **kwargs):
        commands.append(command)
        return completed(0, json.dumps(replies(command)), "")
    args = argparse.Namespace(profile=profile, output=out, max_calls=400, max_workers=4, max_stacks=5, max_instances=5, source_files=0, timeout=10,
                              max_findings=50, max_scan_targets=30, **extra)
    scope = {"account_id": ACCOUNT, "workload_name": "app", "workload": {"type": "stack", "stack_names": ["app"]}}
    inventory = planning_inventory(inspector)
    with patch.object(supplement.shutil, "which", return_value="/fake/aws"), patch.object(supplement.subprocess, "run", side_effect=fake):
        job = supplement.Supplement(args, inventory, {}, scope)
        job.collect()
    return job, commands, out


def calls_of(commands, service, operation):
    return [c for c in commands if c[1] == service and c[2] == operation]


def option(command, flag):
    return command[command.index(flag) + 1]


class SoftwarePlanning(unittest.TestCase):
    def test_environment_credentials_send_no_profile(self):
        """Field case: --profile was required, so runs on environment credentials passed --profile "" and reported it as a
        workaround. --environment (or an empty profile) now sends no --profile to the AWS CLI."""
        _, commands, _ = plan_run(self, account_status(ec2="ENABLED"))
        self.assertTrue(commands and all(option(c, "--profile") == "p" for c in commands))
        with patch.dict(os.environ, {"AWS_ACCESS_KEY_ID": "ASIAEXAMPLE", "AWS_SECRET_ACCESS_KEY": "x", "AWS_SESSION_TOKEN": "t"}):
            _, commands, _ = plan_run(self, account_status(ec2="ENABLED"), profile=None)
        self.assertTrue(commands)
        self.assertFalse(any("--profile" in c for c in commands))
        usage = run_python(str(ROOT / "skills/aws-as-is-analysis/scripts/supplement.py"), "--help", capture_output=True, text=True).stdout
        self.assertIn("--environment", usage)

    def test_inspector_findings_and_coverage_are_planned_per_scoped_resource_when_enabled(self):
        job, commands, out = plan_run(self, account_status(ec2="ENABLED", ecr="ENABLED", **{"lambda": "ENABLED"}))
        findings = [json.loads(option(c, "--filter-criteria")) for c in calls_of(commands, "inspector2", "list-findings")]
        self.assertTrue(all(f["findingStatus"] == [{"comparison": "EQUALS", "value": "ACTIVE"}] for f in findings))
        self.assertIn([{"comparison": "EQUALS", "value": "i-1"}], [f.get("resourceId") for f in findings])
        self.assertIn([{"comparison": "EQUALS", "value": "orders-fn"}], [f.get("lambdaFunctionName") for f in findings])
        image = next(f for f in findings if "ecrImageRepositoryName" in f and "ecrImageTags" in f)
        self.assertEqual((image["ecrImageRepositoryName"][0]["value"], image["ecrImageTags"][0]["value"]), ("app/api", "1a2b3c4d"))
        # public and other-account images are not read
        self.assertFalse(any("other/img" in json.dumps(f) or "node" in json.dumps(f) for f in findings))
        for c in calls_of(commands, "inspector2", "list-findings"):
            self.assertEqual(option(c, "--max-items"), "50")
            self.assertEqual(option(c, "--sort-criteria"), "field=SEVERITY,sortOrder=DESC")
        in_use = next(f for f in findings if f.get("ecrImageInUseCount"))
        self.assertEqual(in_use["ecrImageRepositoryName"][0]["value"], "app/storefront", "EKS images: the scoped repository no task definition runs")
        self.assertEqual(in_use["ecrImageInUseCount"][0]["lowerInclusive"], 1)
        self.assertTrue(calls_of(commands, "inspector2", "list-coverage"))
        self.assertFalse(calls_of(commands, "ecr", "describe-image-scan-findings"), "Inspector scans ECR, so no basic-scan fallback")
        records = {r["id"]: r for r in job.records}
        listed = [r for r in records.values() if r["operation"] == "list-findings" and r.get("status") == "ok"]
        self.assertTrue(listed and all(r["response_complete"] is False and r["resource_ids"] for r in listed))
        self.assertTrue(all("at most 50" in r["provenance"]["locator"] for r in listed))
        image_record = next(r for r in listed if "app/api" in r["provenance"]["locator"])
        self.assertEqual(image_record["resource_ids"], [rid("ecs.service", SVC)])
        stored = json.loads((out / image_record["raw_path"]).read_text())
        self.assertTrue(stored["truncated"])
        text = json.dumps(stored)
        for marker in ("DESCRIPTION_MARKER", "REMEDIATION_MARKER", "SNIPPET_MARKER", "CODE_DESCRIPTION_MARKER", "TITLE_MARKER", "AUTHOR_MARKER", "handler.py"):
            self.assertNotIn(marker, text)
        kept = stored["findings"][0]
        self.assertEqual((kept["vulnerabilityId"], kept["packages"][0]["fixedInVersion"], kept["fixAvailable"]), ("CVE-2024-0001", "3.0.2-0ubuntu1.12", "YES"))
        self.assertEqual(stored["findings"][1]["code"], {"detectorName": "log-injection", "cwes": ["CWE-117"]})

    def test_inspector_off_or_unreadable_plans_only_the_ecr_basic_fallback(self):
        unreadable = account_status()
        unreadable["collection"] = {"status": "access_denied", "error_code": "AccessDeniedException"}
        for label, status in (("off", account_status(ec2="DISABLED", ecr="DISABLED", **{"lambda": "DISABLED"})), ("unreadable", unreadable), ("absent", None)):
            with self.subTest(label):
                _, commands, _ = plan_run(self, status)
                self.assertFalse([c for c in commands if c[1] == "inspector2"], "no Inspector call without an ENABLED scan type")
                scans = calls_of(commands, "ecr", "describe-image-scan-findings")
                self.assertEqual([(option(c, "--repository-name"), option(c, "--image-id")) for c in scans], [("app/api", "imageTag=1a2b3c4d")])

    def test_eks_insights_addon_versions_and_fargate_profiles_follow_the_listing(self):
        job, commands, out = plan_run(self, account_status())
        self.assertEqual([option(c, "--id") for c in calls_of(commands, "eks", "describe-insight")], ["ins-1"], "only ERROR and WARNING insights")
        versions = calls_of(commands, "eks", "describe-addon-versions")
        self.assertEqual([(option(c, "--addon-name"), option(c, "--kubernetes-version")) for c in versions], [("vpc-cni", "1.31")])
        record = next(r for r in job.records if r["operation"] == "describe-addon-versions")
        trimmed = json.loads((out / record["raw_path"]).read_text())["addons"][0]
        self.assertEqual((trimmed["defaultVersion"], trimmed["latestVersion"]), ("v1.19.0-eksbuild.1", "v1.19.2-eksbuild.1"))
        self.assertTrue(calls_of(commands, "eks", "describe-fargate-profile"))
        self.assertIn("fp-role", " ".join(" ".join(c) for c in calls_of(commands, "iam", "get-role")))

    def test_every_planned_operation_is_read_only_for_the_supplement_and_the_guard(self):
        _, commands, _ = plan_run(self, account_status(ec2="ENABLED", ecr="ENABLED", **{"lambda": "ENABLED"}))
        for c in commands:
            self.assertTrue(c[2].startswith(supplement.READ_VERBS), c[:3])
            self.assertIsNone(hook.judge(c[1], c[2], c[3:]), c[:3])
        job = supplement.Supplement.__new__(supplement.Supplement)
        job.records, job.lock, job.region = [], __import__("threading").Lock(), REGION
        for service, operation in (("inspector2", "create-sbom-export"), ("inspector2", "create-findings-report"), ("inspector2", "enable"),
                                   ("ecr", "start-image-scan"), ("inspector2", "batch-get-code-snippet"), ("ecr", "get-download-url-for-layer"),
                                   ("ecr", "get-authorization-token"), ("eks", "get-token")):
            with self.subTest(operation=operation), self.assertRaises(ValueError):
                job.plan(service, operation)

    def test_manifests_come_first_among_source_files_and_one_subfolder_level_is_followed(self):
        job = supplement.Supplement.__new__(supplement.Supplement)
        job.records, job.lock, job.region = [], __import__("threading").Lock(), REGION
        job.args = argparse.Namespace(source_files=3)
        record = {"service": "codecommit", "operation": "get-folder", "resource_ids": [], "arguments": ["--repository-name", "billing"],
                  "provenance": {"origin": "billing", "revision": "c" * 40}}
        data = {"files": [{"absolutePath": p} for p in ("README.md", "app.py", "notes.txt", "Billing.csproj", "Dockerfile", "requirements.txt")],
                "subFolders": [{"absolutePath": "src", "relativePath": "src"}, {"absolutePath": "node_modules", "relativePath": "node_modules"},
                               {"absolutePath": ".github", "relativePath": ".github"}]}
        planned = [p[0] for p in job.follow(record, data)]
        files = [option(r["arguments"], "--file-path") for r in planned if r["operation"] == "get-file"]
        self.assertEqual(files, ["Billing.csproj", "Dockerfile", "requirements.txt"])
        folders = [r for r in planned if r["operation"] == "get-folder"]
        self.assertEqual([option(r["arguments"], "--folder-path") for r in folders], ["src"])
        self.assertEqual(folders[0]["provenance"]["depth"], 1)
        sub = job.follow(dict(folders[0], arguments=folders[0]["arguments"]), {"files": [{"absolutePath": "src/pom.xml"}, {"absolutePath": "src/Main.java"}]})
        self.assertEqual([option(p[0]["arguments"], "--file-path") for p in sub], ["src/pom.xml"], "a subfolder contributes its manifests only")


class EnvironmentRedaction(unittest.TestCase):
    def test_environment_values_are_redacted_at_write_time_and_names_kept(self):
        job, commands, out = plan_run(self, account_status())
        td = next(r for r in job.records if r["operation"] == "describe-task-definition")
        text = (out / td["raw_path"]).read_text()
        self.assertNotIn(SECRET_VALUE, text)
        self.assertNotIn('"prod"', text)
        container = json.loads(text)["taskDefinition"]["containerDefinitions"][0]
        self.assertEqual([e["name"] for e in container["environment"]], ["DB_PASSWORD", "MODE"])
        self.assertTrue(all(e["value"] == "[REDACTED]" for e in container["environment"]))
        self.assertIn("$.taskDefinition.containerDefinitions[0].environment[*].value", td["provenance"]["redactions"])
        self.assertEqual(container["secrets"][0]["valueFrom"].split(":")[2], "secretsmanager", "secret references are ARNs and stay")
        self.assertNotIn(SECRET_VALUE, "".join(p.read_text() for p in out.glob("*.json")), "CodeBuild environment values too")
        removed = []
        lam = supplement.redact({"Configuration": {"Environment": {"Variables": {"API_URL": SECRET_VALUE}}}}, "$", removed)
        self.assertEqual(lam["Configuration"]["Environment"]["Variables"], {"API_URL": "[REDACTED]"})
        build = supplement.redact({"environment": {"environmentVariables": [{"name": "K", "value": SECRET_VALUE, "type": "PLAINTEXT"}]}}, "$", removed)
        self.assertEqual(build["environment"]["environmentVariables"], [{"name": "K", "value": "[REDACTED]", "type": "PLAINTEXT"}])


# ---- manifest parsing ---------------------------------------------------------------------------------------------
class ManifestParsing(unittest.TestCase):
    def summary(self, name, text):
        return probe.manifest_summary(name, text.encode())

    def test_versions_runtimes_and_base_images_are_read_without_urls_or_comments(self):
        req = self.summary("requirements.txt", "fastapi==0.115.6\nuvicorn[standard]==0.34.0\nredis>=5.2,<6\nboto3\n-r more.txt\n"
                                               "git+https://user:PRIVATE_MARKER@example.invalid/x.git\n")
        self.assertEqual(req["dependencies"], {"fastapi": "==0.115.6", "uvicorn": "==0.34.0", "redis": ">=5.2,<6", "boto3": ""})
        node = self.summary("package.json", json.dumps({"dependencies": {"aws-sdk": "^2.1500.0", "x": "https://u:PRIVATE_MARKER@h/x"}, "engines": {"node": ">=16"}}))
        self.assertEqual(node["dependencies"], {"aws-sdk": "^2.1500.0", "x": ""})
        self.assertEqual(node["runtimes"], [{"name": "Node.js", "version": "16", "from": "engines.node", "minimum": True}])
        pom = self.summary("pom.xml", "<project><!-- <java.version>99</java.version> --><properties><java.version>1.8</java.version><sdk>1.12.261</sdk></properties>"
                                      "<dependencies><dependency><groupId>com.amazonaws</groupId><artifactId>aws-java-sdk-s3</artifactId><version>${sdk}</version>"
                                      "</dependency></dependencies></project>")
        self.assertEqual((pom["runtimes"][0]["version"], pom["dependencies"]), ("8", {"com.amazonaws:aws-java-sdk-s3": "1.12.261"}))
        csproj = self.summary("Billing.csproj", '<Project><PropertyGroup><TargetFrameworkVersion>v4.8</TargetFrameworkVersion></PropertyGroup>'
                                                '<ItemGroup><PackageReference Include="AWSSDK.S3" Version="3.7.300" /><PackageReference Include="Newtonsoft.Json">'
                                                '<Version>12.0.1</Version></PackageReference></ItemGroup></Project>')
        self.assertEqual(csproj["runtimes"][0], {"name": ".NET Framework", "version": "4.8", "from": "TargetFramework"})
        self.assertEqual(csproj["dependencies"], {"AWSSDK.S3": "3.7.300", "Newtonsoft.Json": "12.0.1"})
        self.assertEqual(self.summary("Api.csproj", "<TargetFramework>net8.0-windows</TargetFramework>")["runtimes"][0]["version"], "8.0")
        gradle = self.summary("build.gradle", "java { toolchain { languageVersion = JavaLanguageVersion.of(11) } }\n  implementation 'com.amazonaws:aws-java-sdk-dynamodb:1.12.500'\n")
        self.assertEqual((gradle["runtimes"][0]["version"], list(gradle["dependencies"])), ("11", ["com.amazonaws:aws-java-sdk-dynamodb"]))
        gomod = self.summary("go.mod", "module x\n\ngo 1.21\n\nrequire (\n\tgithub.com/aws/aws-sdk-go v1.50.0\n)\n")
        self.assertEqual((gomod["runtimes"][0]["version"], gomod["dependencies"]), ("1.21", {"github.com/aws/aws-sdk-go": "v1.50.0"}))
        docker = self.summary("Dockerfile", "FROM maven:3.9-amazoncorretto-17 AS build\nRUN mvn package\nFROM build AS test\nFROM amazoncorretto:8-alpine\nUSER app\n")
        self.assertEqual(docker["base_images"], ["maven:3.9-amazoncorretto-17", "amazoncorretto:8-alpine"])
        self.assertEqual(docker["runtimes"], [{"name": "Java", "version": "8", "from": "FROM amazoncorretto:8-alpine"}])
        self.assertEqual(self.summary(".python-version", "3.9.18\n")["runtimes"][0]["version"], "3.9")
        self.assertEqual(self.summary("runtime.txt", "python-3.8.10")["runtimes"][0]["version"], "3.8")
        for image, expected in (("mcr.microsoft.com/dotnet/framework/aspnet:4.8-windowsservercore-ltsc2019", (".NET Framework", "4.8")),
                                ("mcr.microsoft.com/dotnet/aspnet:6.0", (".NET", "6.0")), ("public.ecr.aws/lambda/nodejs:18", ("Node.js", "18")),
                                ("eclipse-temurin:17-jre", ("Java", "17")), ("python:3.12-slim", ("Python", "3.12"))):
            found = probe.image_runtime(image)
            self.assertEqual((found["name"], found["version"]), expected, image)
        self.assertIsNone(probe.image_runtime(f"{REGISTRY}/app/api:1a2b3c4d"))
        self.assertNotIn("PRIVATE_MARKER", json.dumps([req, node]))

    def test_probe_schema_accepts_versions_and_rejects_free_form_values(self):
        def sample(manifest):
            return {"schema_version": "1.0", "platform": "Linux", "collector": "moda-host-metadata-v1", "status": "observed", "processes": [],
                    "services": {"status": "observed", "items": []}, "containers": {"status": "observed", "items": []}, "limitations": [],
                    "kernel": "6", "effective_uid": 0, "os_release": None,
                    "applications": [{"root": "/srv/app", "status": "observed", "manifests": [manifest]}]}
        good = {"file": "requirements.txt", "sha256": "0" * 64, "dependencies": {"boto3": "==1.34.0"},
                "runtimes": [{"name": "Python", "version": "3.9", "from": ".python-version"}], "base_images": []}
        self.assertEqual(host.parse_probe(json.dumps(sample(good)))["applications"][0]["manifests"][0]["dependencies"], {"boto3": "==1.34.0"})
        for bad in (dict(good, dependencies={"x": {"nested": 1}}), dict(good, dependencies=["boto3"]), dict(good, runtimes=[{"name": "Python", "cmd": "x"}]),
                    dict(good, base_images=["x" * 200])):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                host.parse_probe(json.dumps(sample(bad)))

    def test_the_ssm_command_carries_the_compressed_probe(self):
        code = host.payload(["/srv/app"])
        command = host.ssm_command(code)
        encoded = command[command.index("b64decode('") + len("b64decode('"):command.rindex("')")]
        self.assertEqual(zlib.decompress(base64.b64decode(encoded)).decode(), code)
        self.assertLess(len(command), len(base64.b64encode(code.encode())) * 0.6)
        self.assertLess(len(command), 16000)


# ---- rules --------------------------------------------------------------------------------------------------------
def write_snapshot(root, resources, calls):
    (root / "raw").mkdir(parents=True, exist_ok=True)
    records = []
    for call in calls:
        record = {"id": call["id"], "service": call["service"], "operation": call["operation"], "region": REGION, "arguments": call.get("arguments", []),
                  "status": call.get("status", "ok"), "error_code": call.get("error_code"), "raw_path": None, "sha256": None, "raw_format": "json",
                  "resource_ids": call.get("resource_ids", []), "provenance": call.get("provenance", {"origin": "workload"})}
        if record["status"] == "ok":
            body = json.dumps(call.get("data", {})).encode()
            record["raw_path"] = f"raw/{call['id']}.json"
            (root / record["raw_path"]).write_bytes(body)
            record["sha256"] = hashlib.sha256(body).hexdigest()
        records.append(record)
    common = {"schema_version": "1.0", "run_id": "sw", "account_id": ACCOUNT, "regions": [REGION], "services": ["ec2", "ecs", "eks", "inspector2"]}
    (root / "inventory.json").write_text(json.dumps(dict(common, collection_status="complete", resources=resources, relationships=[])))
    (root / "collection-manifest.json").write_text(json.dumps(dict(common, status="complete", completed_at="2026-12-01T00:00:00Z", calls=records,
                                                                    truncations=[], coverage={"ok": len(records)})))


def service(name, td):
    arn = f"arn:aws:ecs:{REGION}:{ACCOUNT}:service/main/{name}"
    return res("ecs.service", arn, {"serviceName": name, "taskDefinition": td}, name=name)


def task(name, **container):
    arn = f"arn:aws:ecs:{REGION}:{ACCOUNT}:task-definition/{name}:1"
    base = {"name": name, "image": f"{REGISTRY}/app/{name}:{container.pop('tag', 'v1')}", "essential": True,
            "logConfiguration": {"logDriver": "awslogs"}}
    return arn, {"taskDefinition": {"taskDefinitionArn": arn, "family": name, "revision": 1, "containerDefinitions": [dict(base, **container)],
                                    "runtimePlatform": {"cpuArchitecture": "X86_64", "operatingSystemFamily": "LINUX"}}}


def source(eid, repo, revision, path, content):
    return {"id": eid, "service": "codecommit", "operation": "get-file", "arguments": ["--repository-name", repo, "--file-path", path],
            "provenance": {"origin": repo, "revision": revision}, "data": {"filePath": path, "commitId": revision, "content": content}}


def software_workload():
    td_api, api_doc = task("api", tag="abc1234", privileged=True, environment=[{"name": "AWS_SECRET_ACCESS_KEY", "value": "[REDACTED]"}])
    td_web, web_doc = task("web", user="1000", readonlyRootFilesystem=True, healthCheck={"command": ["CMD", "true"]},
                           secrets=[{"name": "DB_PASSWORD", "valueFrom": "arn:aws:ssm:x"}], environment=[{"name": "DB_SECRET_ARN", "value": "[REDACTED]"}])
    td_batch, batch_doc = task("batch", tag="v7", environment=[{"name": "JWT_SECRET", "value": "[REDACTED]"}])
    api, web, batch = service("api", td_api), service("web", td_web), service("batch", td_batch)
    resources = [api, web, batch,
                 res("ec2.instance", "i-1", {"InstanceId": "i-1", "State": {"Name": "running"}, "InstanceType": "m5.large"}),
                 res("eks.cluster", "shop", {"name": "shop", "version": "1.31"}), res("eks.cluster", "shop2", {"name": "shop2", "version": "1.31"}),
                 account_status(ecr="ENABLED", ec2="DISABLED", **{"lambda": "DISABLED"})]
    finding = dict(FINDING, packageVulnerabilityDetails=None, packages=[{"name": "openssl", "version": "3.0.2", "release": "0ubuntu1.10",
                                                                      "fixedInVersion": "3.0.2-0ubuntu1.12"}], vulnerabilityId="CVE-2024-0001")
    medium = {"findingArn": "arn:f2", "type": "PACKAGE_VULNERABILITY", "severity": "MEDIUM", "status": "ACTIVE", "fixAvailable": "NO",
              "vulnerabilityId": "CVE-2024-0002", "packages": [{"name": "zlib", "version": "1.2.11"}]}
    addon = lambda cluster, version: {"addon": {"addonName": "vpc-cni", "addonVersion": version, "clusterName": cluster}}  # noqa: E731
    calls = [
        {"id": "e0001", "service": "ecs", "operation": "describe-services", "data": {"services": []}},
        {"id": "e0009", "service": "inspector2", "operation": "batch-get-account-status", "data": {"accounts": []}},
        {"id": "s0001", "service": "ecs", "operation": "describe-task-definition", "resource_ids": [api["id"]], "data": api_doc},
        {"id": "s0002", "service": "ecs", "operation": "describe-task-definition", "resource_ids": [web["id"]], "data": web_doc},
        {"id": "s0003", "service": "ecs", "operation": "describe-task-definition", "resource_ids": [batch["id"]], "data": batch_doc},
        {"id": "s0004", "service": "inspector2", "operation": "list-findings", "resource_ids": [api["id"]], "data": {"findings": [finding, medium], "truncated": False}},
        {"id": "s0005", "service": "inspector2", "operation": "list-coverage", "resource_ids": [api["id"]],
         "data": {"coveredResources": [{"resourceId": "img", "scanStatus": {"statusCode": "ACTIVE"}, "lastScannedAt": "2026-11-30T00:00:00Z"}]}},
        {"id": "s0006", "service": "inspector2", "operation": "list-findings", "resource_ids": [web["id"]], "data": {"findings": [], "truncated": False}},
        {"id": "s0007", "service": "inspector2", "operation": "list-coverage", "resource_ids": [web["id"]],
         "data": {"coveredResources": [{"resourceId": "img2", "scanStatus": {"statusCode": "ACTIVE"}}]}},
        {"id": "s0008", "service": "ecr", "operation": "describe-image-scan-findings", "arguments": ["--repository-name", "app/batch", "--image-id", "imageTag=v7"],
         "resource_ids": [batch["id"]], "data": {"imageScanStatus": {"status": "COMPLETE"}, "findingSeverityCounts": {"HIGH": 2, "LOW": 1},
                                                 "findings": [{"name": "CVE-2023-9", "severity": "HIGH", "package": "zlib", "version": "1.2.11"}]}},
        source("s0010", "app-api", "abc1234" + "0" * 33, "Dockerfile", "FROM python:3.8-slim\nRUN pip install -r requirements.txt\n"),
        source("s0011", "app-api", "abc1234" + "0" * 33, "requirements.txt", "boto3==1.34.0\n"),
        source("s0012", "app-web", "d" * 40, "pom.xml", "<project><properties><java.version>1.8</java.version></properties><dependencies><dependency>"
                                                      "<groupId>com.amazonaws</groupId><artifactId>aws-java-sdk-s3</artifactId><version>1.12.261</version>"
                                                      "</dependency></dependencies></project>"),
        source("s0013", "billing", "e" * 40, "Billing.csproj", "<Project><PropertyGroup><TargetFramework>net48</TargetFramework></PropertyGroup></Project>"),
        {"id": "s0020", "service": "eks", "operation": "describe-addon", "arguments": ["--cluster-name", "shop"], "resource_ids": [rid("eks.cluster", "shop")],
         "data": addon("shop", "v1.18.0-eksbuild.1")},
        {"id": "s0021", "service": "eks", "operation": "describe-addon", "arguments": ["--cluster-name", "shop2"], "resource_ids": [rid("eks.cluster", "shop2")],
         "data": addon("shop2", "v1.19.0-eksbuild.1")},
        {"id": "s0022", "service": "eks", "operation": "describe-addon-versions", "data": {"addons": [{"addonName": "vpc-cni", "clusterVersion": "1.31",
                                                                                                         "defaultVersion": "v1.19.0-eksbuild.1"}]}},
        {"id": "s0023", "service": "eks", "operation": "list-insights", "arguments": ["--cluster-name", "shop"], "data": {"insights": [
            {"id": "ins-1", "name": "Deprecated APIs removed in Kubernetes v1.32", "category": "UPGRADE_READINESS", "kubernetesVersion": "1.32",
             "insightStatus": {"status": "ERROR"}}]}},
        {"id": "s0024", "service": "eks", "operation": "describe-insight", "arguments": ["--cluster-name", "shop", "--id", "ins-1"], "data": {"insight": {
            "id": "ins-1", "deprecationDetails": [{"usage": "/apis/flowcontrol.apiserver.k8s.io/v1beta3", "replacedWith": "/apis/flowcontrol.apiserver.k8s.io/v1",
                                                   "stopServingVersion": "1.32"}]}}},
        {"id": "s0025", "service": "eks", "operation": "list-insights", "arguments": ["--cluster-name", "shop2"], "data": {"insights": [
            {"id": "ins-2", "name": "Deprecated APIs removed in Kubernetes v1.32", "category": "UPGRADE_READINESS", "kubernetesVersion": "1.32",
             "insightStatus": {"status": "PASSING"}}]}},
    ]
    return resources, calls


class SoftwareRules(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.tmp.name) / "snap"
        write_snapshot(cls.root, *software_workload())
        inventory, manifest, calls = review.verify_inputs(cls.root)
        cls.facts = {}
        with patch.object(software, "today", return_value=TODAY):
            cls.checks = review.evaluate(inventory, manifest, calls, cls.root, None, None, facts=cls.facts)
        review.score(cls.checks, calls, {r["id"] for r in inventory["resources"]})  # the review's own validation accepts every check
        software.link_findings(cls.facts, cls.checks)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def find(self, rule, name=None, target=None):
        items = [c for c in self.checks if c["rule_id"] == rule and (name is None or str(c.get("resource_id") or "").endswith(name)
                                                                     or name in str(c.get("target"))) and (target is None or c.get("target") == target)]
        self.assertTrue(items, (rule, name, target))
        return items[0]

    def test_vulnerable_packages_and_scan_coverage(self):
        api = self.find("PACKAGE_VULNERABILITIES", "/api")
        self.assertEqual((api["status"], api["severity"], api["pillar"]), ("FAIL", "HIGH", "Security"))
        self.assertIn("1 critical, 0 high, 1 medium", api["observation"])
        self.assertIn("openssl 3.0.2-0ubuntu1.10 -> 3.0.2-0ubuntu1.12 (1 CVE, critical)", api["observation"])
        self.assertEqual(api["evidence_ids"], ["s0004"])
        self.assertTrue(api["source_urls"][0].startswith("https://docs.aws.amazon.com/inspector/"))
        self.assertEqual(self.find("PACKAGE_VULNERABILITIES", "/web")["status"], "PASS")
        batch = self.find("PACKAGE_VULNERABILITIES", "/batch")
        self.assertEqual(batch["status"], "WARN", "ECR basic scanning reports no fix, so it is never a FAIL")
        self.assertIn("ECR basic scanning reports 3 active", batch["observation"])
        self.assertEqual(self.find("VULNERABILITY_SCAN_COVERAGE", "/api")["status"], "PASS")
        basic = self.find("VULNERABILITY_SCAN_COVERAGE", "/batch")
        self.assertEqual((basic["status"], basic["severity"]), ("WARN", "LOW"))
        off = self.find("VULNERABILITY_SCAN_COVERAGE", ":i-1")
        self.assertEqual((off["status"], off["evidence_ids"]), ("WARN", ["e0009"]))
        self.assertIn("Inspector EC2 scanning is not enabled", off["observation"])

    def test_container_settings(self):
        self.assertEqual(self.find("ECS_CONTAINER_PRIVILEGE", "/api")["status"], "FAIL")
        self.assertEqual(self.find("ECS_CONTAINER_PRIVILEGE", "/web")["status"], "PASS")
        self.assertEqual(self.find("ECS_CONTAINER_PRIVILEGE", "/batch")["status"], "UNKNOWN", "no user and no Dockerfile read")
        secrets = self.find("ECS_SECRETS_IN_ENVIRONMENT", "/api")
        self.assertEqual((secrets["status"], secrets["severity"]), ("FAIL", "HIGH"))
        self.assertIn("AWS_SECRET_ACCESS_KEY", secrets["observation"])
        self.assertEqual(self.find("ECS_SECRETS_IN_ENVIRONMENT", "/batch")["status"], "WARN")
        self.assertEqual(self.find("ECS_SECRETS_IN_ENVIRONMENT", "/web")["status"], "PASS", "DB_SECRET_ARN names a secret; DB_PASSWORD comes through secrets")
        self.assertEqual(self.find("ECS_READONLY_ROOT_FILESYSTEM", "/api")["status"], "WARN")
        self.assertEqual(self.find("ECS_READONLY_ROOT_FILESYSTEM", "/web")["status"], "PASS")
        self.assertEqual(self.find("ECS_CONTAINER_HEALTH_CHECK", "/api")["status"], "WARN")
        self.assertEqual(self.find("ECS_CONTAINER_HEALTH_CHECK", "/web")["status"], "PASS")
        self.assertEqual(self.find("ECS_CONTAINER_HEALTH_CHECK", "/web")["pillar"], "Reliability")
        api = next(c for c in self.facts["components"] if c["name"] == "api")
        self.assertEqual(api["containers"][0]["environment_names"], ["AWS_SECRET_ACCESS_KEY"])
        self.assertEqual(api["platform"]["cpu_architecture"], "X86_64", "x86 stays data for the containers specialist")
        self.assertFalse([c for c in self.checks if c["rule_id"].startswith("GRAVITON") and c["status"] == "FAIL"])

    def test_eks_insights_and_addons(self):
        insight = self.find("EKS_UPGRADE_INSIGHTS", ":shop")
        self.assertEqual((insight["status"], insight["pillar"]), ("FAIL", "Reliability"))
        self.assertIn("flowcontrol.apiserver.k8s.io/v1beta3 -> /apis/flowcontrol.apiserver.k8s.io/v1 (stops in 1.32)", insight["observation"])
        self.assertEqual(self.find("EKS_UPGRADE_INSIGHTS", ":shop2")["status"], "PASS")
        behind = self.find("EKS_ADDON_VERSION", ":shop")
        self.assertEqual((behind["status"], behind["severity"]), ("WARN", "LOW"))
        self.assertIn("vpc-cni v1.18.0-eksbuild.1 (default v1.19.0-eksbuild.1)", behind["observation"])
        self.assertEqual(self.find("EKS_ADDON_VERSION", ":shop2")["status"], "PASS")

    def test_runtime_framework_and_sdk_support_dates(self):
        python = self.find("RUNTIME_END_OF_SUPPORT", target="Python in api")
        self.assertEqual((python["status"], python["severity"], python["confidence"]), ("FAIL", "HIGH", "source_declared"))
        self.assertIn("end of support 2024-10-07", python["observation"])
        self.assertIn("table checked", python["observation"])
        self.assertEqual(python["subject"], "Python 3.8 in api")
        self.assertIn("https://devguide.python.org/versions/", python["source_urls"])
        java = self.find("RUNTIME_END_OF_SUPPORT", target="Java in web")
        self.assertEqual(java["status"], "PASS")
        self.assertIn("Amazon Corretto dates", java["observation"])
        self.assertIn("2030-12-31", java["observation"])
        candidate = self.find("RUNTIME_UPGRADE_CANDIDATE", target="Java in web")
        self.assertEqual((candidate["status"], candidate["severity"], candidate["pillar"]), ("WARN", "LOW", "Operational Excellence"))
        netfx = self.find("RUNTIME_UPGRADE_CANDIDATE", target=".NET Framework in billing")
        self.assertEqual(netfx["subject"], ".NET Framework 4.8 in billing")
        self.assertEqual(self.find("RUNTIME_END_OF_SUPPORT", target=".NET Framework in billing")["status"], "PASS")
        sdk = self.find("AWS_SDK_END_OF_SUPPORT", target="AWS SDK for Java 1.x in web")
        self.assertEqual((sdk["status"], sdk["subject"]), ("FAIL", "AWS SDK for Java 1.x in web"))
        self.assertIn("end of support 2025-12-31", sdk["observation"])
        self.assertEqual(self.find("AWS_SDK_END_OF_SUPPORT", target="AWS SDK for Python (Boto3) in api")["status"], "PASS")
        self.assertFalse([c for c in self.checks if c["rule_id"] == "RUNTIME_UPGRADE_CANDIDATE" and c["status"] == "FAIL"])

    def test_facts_document_links_components_sources_and_findings(self):
        by_name = {c["name"]: c for c in self.facts["components"]}
        api = by_name["api"]
        self.assertEqual(api["source"]["link"], "image tag matches the source commit")
        self.assertEqual([(r["name"], r["version"]) for r in api["primary_runtimes"]], [("Python", "3.8")])
        self.assertEqual((api["vulnerabilities"]["critical"], api["vulnerabilities"]["fixable_critical_high"]), (1, 1))
        self.assertEqual(by_name["web"]["source"]["repository"], "app-web")
        self.assertEqual(by_name["billing"]["kind"], "source")
        self.assertEqual(by_name["batch"]["scan"]["source"], "ecr_basic")
        self.assertIn(self.find("PACKAGE_VULNERABILITIES", "/api")["id"], api["finding_ids"])
        self.assertIn(self.find("RUNTIME_END_OF_SUPPORT", target="Python in api")["id"], api["finding_ids"])


class OlderRuns(unittest.TestCase):
    def test_evidence_without_software_records_adds_no_image_judgement(self):
        resources, calls = software_workload()
        calls = [c for c in calls if c["service"] == "ecs" or c["id"] == "e0009"]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "snap"
            write_snapshot(root, resources, calls)
            inventory, manifest, recorded = review.verify_inputs(root)
            checks = review.evaluate(inventory, manifest, recorded, root, None, None)
            review.score(checks, recorded, {r["id"] for r in inventory["resources"]})
            ecs = {c["rule_id"] for c in checks if str(c.get("resource_id")).startswith(rid("ecs.service", ""))}
            self.assertNotIn("VULNERABILITY_SCAN_COVERAGE", ecs)
            self.assertNotIn("PACKAGE_VULNERABILITIES", ecs)


# ---- modernization side -------------------------------------------------------------------------------------------
class NextStepsEvidence(unittest.TestCase):
    CANDIDATES = [{"pathway": "container", "status": "candidate", "finding_ids": []}, {"pathway": "modern-devops", "status": "conditional", "finding_ids": []}]

    def checks(self):
        return [{"id": "f0001", "rule_id": "RUNTIME_UPGRADE_CANDIDATE", "status": "WARN", "subject": ".NET Framework 4.8 in billing-api", "observation": "", "recommendation": ""},
                {"id": "f0002", "rule_id": "AWS_SDK_END_OF_SUPPORT", "status": "FAIL", "subject": "AWS SDK for Java 1.x in orders", "observation": "", "recommendation": ""},
                {"id": "f0003", "rule_id": "PACKAGE_VULNERABILITIES", "status": "FAIL", "subject": "12 critical/high findings in catalog-api", "observation": "", "recommendation": ""},
                {"id": "f0004", "rule_id": "RUNTIME_END_OF_SUPPORT", "status": "PASS", "subject": "Python 3.12 in web", "observation": "", "recommendation": ""}]

    def test_transform_and_inspector_name_their_evidence(self):
        picked = next_steps.select(self.CANDIDATES, self.checks(), {"resources": []})
        transform = next(s for s in picked["container"]["services"] if s["id"] == "aws-transform")
        self.assertIn("evidence .NET Framework 4.8 in billing-api, AWS SDK for Java 1.x in orders", transform["because"])
        self.assertNotIn("Python 3.12", transform["because"], "a passing check is not evidence")
        inspector = next(s for s in picked["modern-devops"]["services"] if s["id"] == "inspector")
        self.assertIn("evidence 12 critical/high findings in catalog-api", inspector["because"])
        merged = next_steps.merged(picked, {"container": "Containers", "modern-devops": "Modern DevOps"}, "ko")
        self.assertTrue(any("\uadfc\uac70 .NET Framework 4.8" in b for b in merged["services"]["aws-transform"]["because_all"]))

    def test_nothing_is_shown_without_the_evidence(self):
        picked = next_steps.select(self.CANDIDATES, [self.checks()[3]], {"resources": []})
        ids = {s["id"] for groups in picked.values() for s in groups["services"]}
        self.assertNotIn("aws-transform", ids)
        self.assertNotIn("inspector", ids)


class SoftwareTable(unittest.TestCase):
    def doc(self):
        return {"runtime_table_checked_on": "2026-12-01", "components": [
            {"kind": "ecs.service", "name": "api", "images": ["app/api:abc1234"], "base_images": ["python:3.8-slim"], "dependency_count": 5, "dependency_pinned": 4,
             "primary_runtimes": [{"name": "Python", "version": "3.8", "support": {"status": "ended", "end": "2024-10-07"}}],
             "sdks": [{"label": "AWS SDK for Python (Boto3)"}], "vulnerabilities": {"critical": 2, "high": 5, "medium": 7, "fixable": 11, "truncated": True},
             "scan": {"source": "inspector"}, "finding_ids": ["f0007", "f0009"], "platform": {}},
            {"kind": "source", "name": "billing", "images": [], "base_images": [], "dependency_count": 0,
             "primary_runtimes": [{"name": ".NET Framework", "version": "4.8", "support": {"status": "no_end_date", "legacy": ".NET 10"}}],
             "sdks": [], "vulnerabilities": None, "scan": None, "finding_ids": [], "platform": {}}]}

    def test_page_two_table_lists_runtime_image_dependencies_vulnerabilities_and_findings(self):
        by_id = {"f0007": {"status": "FAIL"}, "f0009": {"status": "PASS"}}
        html = report.software_html(self.doc(), by_id)
        for text in ("Software and images", "ECS service api", "Python 3.8", "ended 2024-10-07", "app/api:abc1234 (base python:3.8-slim)", "5 (4 pinned)",
                     "<b>2+</b> / <b>5+</b> / 7+", "11 with a fix", "Amazon Inspector", '<a href="#f0007">f0007</a>', "Source repository billing",
                     "follows the Windows lifecycle, older line", "not collected"):
            self.assertIn(text, html)
        self.assertNotIn("#f0009", html, "passed checks are not linked as open items")
        md = "\n".join(report.software_markdown(self.doc(), by_id))
        self.assertIn("| ECS service api | Python 3.8 (ended 2024-10-07) | `app/api:abc1234 (base python:3.8-slim)` | 5 (4 pinned) | 2+ / 5+ / 7+, 11 with a fix | Amazon Inspector | f0007 |", md)
        self.assertEqual(report.software_html(None, {}), "")
        self.assertEqual(report.software_markdown({"components": []}, {}), [])
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(report.load_software(Path(tmp), {}), "a run reviewed before software.json renders without the table")

    def test_new_labels_have_glossary_terms(self):
        glossary = json.loads((ROOT / "skills/aws-mcp-setup/assets/glossary.ko.json").read_text(encoding="utf-8"))
        for term in ("Software and images", "Runtime / framework", "Image or base image", "Dependencies", "Vulnerabilities", "Scan", "with a fix",
                     "not collected", "follows the Windows lifecycle", "older line", "ECR basic scanning", "Source repository"):
            self.assertIn(term, glossary["terms"])
            self.assertFalse(glossary["terms"][term].endswith("\ub2c8\ub2e4"), term)


class SpecialistBriefs(unittest.TestCase):
    def test_software_findings_go_to_their_owner_with_the_facts(self):
        doc = SoftwareTable().doc()
        doc["components"][0]["vulnerabilities"]["packages"] = [{"name": "openssl", "installed": "3.0.2", "fixed": "3.0.13", "count": 3, "worst": "CRITICAL"}]
        doc["inspector"] = {"known": True, "enabled": ["ecr"]}
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp)
            (run / "04-review").mkdir()
            (run / "04-review/software.json").write_text(json.dumps(doc))
            ctx = SimpleNamespace(run=run)
            devops, containers = advice.software_section(ctx, "devops"), advice.software_section(ctx, "containers")
            self.assertIn("openssl 3.0.2 -> 3.0.13 (3 CVE, critical)", devops)
            self.assertIn("`PACKAGE_VULNERABILITIES`", devops.split("; the")[0])
            self.assertIn("`RUNTIME_END_OF_SUPPORT`", containers.split("; the")[0])
            self.assertIn("Amazon Inspector scan types enabled: ecr", containers)
            self.assertEqual(advice.software_section(ctx, "database"), "")
        for rule, owner in (("PACKAGE_VULNERABILITIES", "devops"), ("VULNERABILITY_SCAN_COVERAGE", "devops"), ("RUNTIME_END_OF_SUPPORT", "containers"),
                            ("AWS_SDK_END_OF_SUPPORT", "containers"), ("ECS_CONTAINER_PRIVILEGE", "containers"), ("EKS_ADDON_VERSION", "containers")):
            import re
            self.assertTrue(re.search(advice.SPECIALISTS[owner]["rules"], rule), (rule, owner))


# ---- guard --------------------------------------------------------------------------------------------------------
class GuardAllowsSoftwareReads(unittest.TestCase):
    def test_new_reads_pass_and_writes_scans_exports_and_code_stay_blocked(self):
        for service, operation in (("inspector2", "list-findings"), ("inspector2", "list-coverage"), ("ecr", "describe-image-scan-findings"),
                                   ("eks", "list-insights"), ("eks", "describe-insight"), ("eks", "describe-addon-versions"),
                                   ("eks", "list-fargate-profiles"), ("eks", "describe-fargate-profile"), ("inspector2", "batch-get-account-status")):
            self.assertIsNone(hook.judge(service, operation), (service, operation))
        for service, operation in (("inspector2", "create-sbom-export"), ("inspector2", "create-findings-report"), ("inspector2", "enable"),
                                   ("inspector2", "update-configuration"), ("ecr", "start-image-scan"), ("ecr", "put-registry-scanning-configuration"),
                                   ("inspector2", "batch-get-code-snippet"), ("ecr", "get-download-url-for-layer"), ("ecr", "get-login-password"),
                                   ("eks", "get-token"), ("eks", "update-addon")):
            self.assertIsNotNone(hook.judge(service, operation), (service, operation))

    def test_plan_check_approves_a_findings_read_and_rejects_an_export(self):
        from test_guardrails import make_run, PLAN_CHECK
        with tempfile.TemporaryDirectory() as tmp:
            run = make_run(Path(tmp).resolve())
            read = ("aws inspector2 list-findings --filter-criteria '{\"resourceId\":[{\"comparison\":\"EQUALS\",\"value\":\"i-1\"}]}' "
                    "--max-items 50 --region us-east-1 --profile assessment")
            for command, expected in ((read, 0), ("aws inspector2 create-sbom-export --report-format CYCLONEDX_1_4 --region us-east-1 --profile assessment", 2)):
                (run / ".agent-commands-rounds").unlink(missing_ok=True)
                (run / "agent-commands.json").write_text(json.dumps({"commands": [{"id": "c1", "purpose": "vulnerabilities of i-1", "command": command}]}))
                result = run_python(str(PLAN_CHECK), "--run-dir", str(run), capture_output=True, text=True)
                self.assertEqual(result.returncode, expected, result.stdout)


if __name__ == "__main__":
    unittest.main()
