"""Kubernetes workload inspection (opt-in): the export script, sanitizing and refusal, the scope option, the host path
through SSM, the import and merge, the K8S_* rules, the images pods run in the Inspector/ECR planning, the two report
tables, the specialist briefs and the guard. Every cluster object is synthetic (k8s_fixture.py); no AWS call, no cluster."""
import argparse
import base64
import copy
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import stat
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zlib

from harness import completed, run_python, run_sh, run_pwsh
import k8s_fixture
from k8s_fixture import SECRET_VALUE, LONG

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "skills/aws-architecture-review/scripts"))
sys.path.insert(0, str(ROOT / "skills/aws-modernization-pathway/scripts"))
SCRIPTS = ROOT / "skills/aws-as-is-analysis/scripts"
EXPORT_SH = SCRIPTS / "k8s_export.sh"
EXPORT_PS1 = SCRIPTS / "k8s_export.ps1"
IMPORT = SCRIPTS / "k8s_import.py"
SCOPE = ROOT / "skills/aws-cli-setup/scripts/scope.py"
HOOK = ROOT / "skills/moda-skill/scripts/hook.py"
PLAN_CHECK = ROOT / "skills/moda-skill/scripts/plan_check.py"


def load(name, relative):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


probe = load("kt_probe", "skills/aws-as-is-analysis/scripts/_k8s_probe.py")
k8s_import = load("kt_import", "skills/aws-as-is-analysis/scripts/k8s_import.py")
host = load("kt_host", "skills/aws-as-is-analysis/scripts/inspect_host.py")
supplement = load("kt_supplement", "skills/aws-as-is-analysis/scripts/supplement.py")
merge = load("kt_merge", "skills/aws-as-is-analysis/scripts/merge_supplementary_evidence.py")
scope_module = load("kt_scope", "skills/aws-cli-setup/scripts/scope.py")
review = load("kt_review", "skills/aws-architecture-review/scripts/review.py")
k8s_rules = sys.modules["k8s_rules"]
software = sys.modules["software"]
report = load("kt_report", "skills/aws-modernization-pathway/scripts/assessment_report.py")
advice = load("kt_advice", "skills/aws-modernization-pathway/scripts/advice.py")
hook = load("kt_hook", "skills/moda-skill/scripts/hook.py")

ACCOUNT, REGION = "111111111111", "us-east-1"
REGISTRY = f"{ACCOUNT}.dkr.ecr.{REGION}.amazonaws.com"
SERVER = "https://ABC123.gr7.us-east-1.eks.amazonaws.com"
NODES = ("i-0aaaaaaaaaaaaaaaa", "i-0bbbbbbbbbbbbbbbb")
INSTANCE = "i-0123456789abcdef0"
COMMAND = "11111111-2222-3333-4444-555555555555"
FAKE_KUBECTL = r'''#!/usr/bin/env python3
import json, os, sys
a = sys.argv[1:]
open(os.environ["FAKE_KUBECTL_LOG"], "a").write(json.dumps(a) + "\n")
if a[:1] == ["--context"]:
    a = a[2:]
if a[:1] == ["version"]:
    print(json.dumps({"serverVersion": {"major": "1", "minor": "31+", "gitVersion": "v1.31.4-eks-1"}})); sys.exit(0)
if a[:2] == ["config", "view"]:
    sys.stdout.write("https://ABC123.gr7.us-east-1.eks.amazonaws.com"); sys.exit(0)
if a[:1] == ["get"] and a[1] == "networkpolicies":
    sys.stderr.write("Error from server (Forbidden): networkpolicies is forbidden\n"); sys.exit(1)
if a[:1] == ["get"]:
    print(json.dumps({"apiVersion": "v1", "kind": "List", "items": []})); sys.exit(0)
sys.exit(3)
'''


def rid(kind, native):
    return f"{ACCOUNT}:{REGION}:{kind}:{native}"


def res(kind, native, attributes, name=None):
    return {"id": rid(kind, native), "type": kind, "native_id": native, "name": name or native, "account_id": ACCOUNT, "region": REGION,
            "attributes": attributes, "observations": {}, "evidence_ids": ["e0001"]}


def inventory_resources():
    tags = [{"Key": "aws:eks:cluster-name", "Value": "shop"}, {"Key": "eks:nodegroup-name", "Value": "default"}]
    return [res("eks.cluster", "shop", {"name": "shop", "version": "1.31", "endpoint": SERVER, "resourcesVpcConfig": {"vpcId": "vpc-1"}}),
            res("eks.cluster", "other", {"name": "other", "version": "1.31", "endpoint": "https://OTHER.gr7.us-east-1.eks.amazonaws.com"}),
            res("ec2.instance", NODES[0], {"InstanceId": NODES[0], "Tags": tags, "State": {"Name": "running"}}),
            res("ec2.instance", NODES[1], {"InstanceId": NODES[1], "Tags": tags, "State": {"Name": "running"}}),
            res("ec2.instance", INSTANCE, {"InstanceId": INSTANCE, "Tags": [{"Key": "Name", "Value": "bastion"}], "State": {"Name": "running"}}),
            res("elbv2.load-balancer", "lb-public", {"DNSName": "k8s-shop-catalogp-0123456789.elb.us-east-1.amazonaws.com", "Scheme": "internet-facing",
                                                     "Type": "network"}, name="k8s-shop-catalogp")]


def write_base(root, resources=None):
    """A minimal 03-as-is snapshot with one evidence record and the given resources."""
    (root / "raw").mkdir(parents=True)
    body = b'{"clusters": ["shop"]}'
    (root / "raw/e0001.json").write_bytes(body)
    common = {"schema_version": "1.0", "run_id": "k8s", "account_id": ACCOUNT, "regions": [REGION], "services": ["eks", "ec2"]}
    (root / "inventory.json").write_text(json.dumps(dict(common, collection_status="complete", resources=resources or inventory_resources(), relationships=[])))
    (root / "collection-manifest.json").write_text(json.dumps(dict(common, status="complete", completed_at="2026-12-01T00:00:00+00:00", truncations=[],
                                                                    coverage={"ok": 1}, read_only=True, calls=[
        {"id": "e0001", "service": "eks", "operation": "describe-cluster", "status": "ok", "raw_path": "raw/e0001.json",
         "sha256": hashlib.sha256(body).hexdigest()}])))


def make_run(base, mode="import", export=None, instance=INSTANCE, include=None, host_inspection=None):
    """RUN_DIR with access-check.json, scope.json (kubernetes_inspection) and a 03-as-is snapshot."""
    run = base / "artifacts/shop/20261201T000000Z"
    (run / "01-setup").mkdir(parents=True)
    (run / "01-setup/access-check.json").write_text(json.dumps({"status": "verified", "account_id": ACCOUNT, "write_capability": {"status": "no"}}))
    write_base(run / "03-as-is")
    scope = {"schema_version": "1.0", "account_id": ACCOUNT, "regions": [REGION], "auth": {"mode": "profile", "profile": "assessment"},
             "workload_name": "shop", "workload": {"type": "account"},
             "host_inspection": host_inspection if host_inspection is not None else {"enabled": mode == "host", "instance_ids": [instance] if mode == "host" else []}}
    if mode == "import":
        path = run.parent / "moda-k8s-export.json"
        path.write_text(json.dumps(export if export is not None else k8s_fixture.export(REGISTRY, server=SERVER, instances=NODES)))
        scope["kubernetes_inspection"] = {"mode": "import", "path": str(path), "confirmed": True}
    elif mode == "host":
        scope["kubernetes_inspection"] = {"mode": "host", "instance_id": instance, "confirmed": True}
    if include and scope.get("kubernetes_inspection"):
        scope["kubernetes_inspection"]["include_namespaces"] = include
    (run / "scope.json").write_text(json.dumps(scope))
    return run


def import_run(test, export=None, include=None):
    tmp = tempfile.TemporaryDirectory()
    test.addCleanup(tmp.cleanup)
    run = make_run(Path(tmp.name).resolve(), export=export, include=include)
    result = run_python(str(IMPORT), "--scope", str(run / "scope.json"), "--as-is", str(run / "03-as-is"), "--output", str(run / "03-kubernetes"),
                        capture_output=True, text=True)
    return run, result


def supplement_records(root, calls):
    """A supplementary directory with records in the merge format; `calls` are (id, service, operation, arguments, data, resource_ids)."""
    root.mkdir(parents=True)
    records = []
    for eid, service, operation, arguments, data, ids in calls:
        body = json.dumps(data).encode()
        (root / f"{eid}.json").write_bytes(body)
        records.append({"id": eid, "service": service, "operation": operation, "region": REGION, "arguments": arguments, "status": "ok",
                        "collected_at": "2026-12-01T00:00:00+00:00", "evidence_kind": "configuration", "response_complete": True,
                        "resource_ids": ids, "provenance": {"origin": "workload", "redactions": []}, "collection_method": "aws_cli",
                        "return_code": 0, "raw_path": f"{eid}.json", "sha256": hashlib.sha256(body).hexdigest(), "raw_format": "json"})
    (root / "supplementary-manifest.json").write_text(json.dumps({"schema_version": "1.0", "account_id": ACCOUNT, "regions": [REGION], "records": records}))


def image_criteria(repo, tag):
    return json.dumps({"ecrImageRepositoryName": [{"comparison": "EQUALS", "value": repo}], "ecrImageTags": [{"comparison": "EQUALS", "value": tag}],
                       "findingStatus": [{"comparison": "EQUALS", "value": "ACTIVE"}]}, separators=(",", ":"))


def reviewed(test, export=None, include=None, inspector=True):
    """Import, merge (with Inspector records for the storefront image) and review; returns (checks, software facts, kubernetes facts, run)."""
    run, result = import_run(test, export=export, include=include)
    test.assertEqual(result.returncode, 0, result.stderr)
    cluster = rid("eks.cluster", "shop")
    finding = {"findingArn": "arn:f1", "type": "PACKAGE_VULNERABILITY", "severity": "CRITICAL", "status": "ACTIVE", "fixAvailable": "YES",
               "vulnerabilityId": "CVE-2026-0001", "packages": [{"name": "openssl", "version": "3.0.2", "fixedInVersion": "3.0.13"}],
               "resources": [{"image": {"repositoryName": "shop/storefront", "imageTags": ["1.4.2"]}}]}
    calls = [("s0001", "eks", "list-insights", ["--cluster-name", "shop"], {"insights": []}, [cluster])]
    if inspector:
        calls += [("s0002", "inspector2", "list-findings", ["--filter-criteria", image_criteria("shop/storefront", "1.4.2")], {"findings": [finding], "truncated": False}, [cluster]),
                  ("s0003", "inspector2", "list-coverage", ["--filter-criteria", json.dumps({"ecrRepositoryName": [{"comparison": "EQUALS", "value": "shop/storefront"}],
                                                                                             "ecrImageTags": [{"comparison": "EQUALS", "value": "1.4.2"}]})],
                   {"coveredResources": [{"resourceId": "img", "scanStatus": {"statusCode": "ACTIVE"}, "lastScannedAt": "2026-11-30T00:00:00Z"}]}, [cluster])]
    supplement_records(run / "03-supplementary", calls)
    merge.merge(run / "03-as-is", run / "03-supplementary", run / "03-as-is-enriched")
    inventory, manifest, recorded = review.verify_inputs(run / "03-as-is-enriched")
    facts, kube = {}, {}
    run_scope = review.load_run_scope(run / "scope.json", inventory)
    checks = review.evaluate(inventory, manifest, recorded, run / "03-as-is-enriched", None, run_scope, facts=facts, kubernetes_facts=kube)
    review.score(checks, recorded, {r["id"] for r in inventory["resources"]})
    software.link_findings(facts, checks)
    k8s_rules.link_findings(kube, checks, facts)
    return checks, facts, kube, run


# ---- sanitizing ----------------------------------------------------------------------------------------------------
class Sanitizing(unittest.TestCase):
    def setUp(self):
        self.raw = k8s_fixture.export(REGISTRY, server=SERVER, instances=NODES)
        self.doc = probe.sanitize_document(copy.deepcopy(self.raw))
        self.text = json.dumps(self.doc)

    def test_values_managed_fields_last_applied_and_data_are_removed(self):
        self.assertNotIn(SECRET_VALUE, self.text, "env values, commands, probe commands and headers, data fields and last-applied are all gone")
        for marker in ("managedFields", "last-applied-configuration", '"data"', "stringData", "binaryData", LONG, "httpHeaders", "billing-token", '"images"'):
            self.assertNotIn(marker, self.text, marker)
        web = self.doc["kinds"]["deployments"][0]["spec"]["template"]["spec"]["containers"][0]
        self.assertEqual(web["env"], [{"name": "DB_PASSWORD"}, {"name": "API_KEY", "valueFrom": {"secretKeyRef": {"name": "api", "key": "key"}}}])
        self.assertEqual(web["readinessProbe"], {"type": "httpGet", "periodSeconds": 10, "path": "/ready", "port": 8080})
        self.assertNotIn("command", web)
        self.assertEqual(self.doc["kinds"]["deployments"][2]["moda"], {"applied_api_version": "extensions/v1beta1"}, "only the apiVersion of the last apply stays")
        self.assertEqual(self.doc["kinds"]["deployments"][0]["metadata"].get("annotations"), None, "the 300-character annotation is dropped")
        pod = self.doc["kinds"]["pods"][0]
        self.assertEqual(pod["status"]["containerStatuses"][0]["lastState"], {"terminated": {"reason": "OOMKilled", "exitCode": 137}})
        self.assertEqual(self.doc["kinds"]["serviceaccounts"][0]["metadata"],
                         {"name": "billing", "namespace": "payments", "annotations": {"eks.amazonaws.com/role-arn": "arn:aws:iam::111111111111:role/billing"}})
        self.assertEqual(self.doc["kinds"]["replicasets"][0], {"apiVersion": "apps/v1", "kind": "ReplicaSet", "metadata": {
            "name": "storefront-7d9", "namespace": "shop", "ownerReferences": [{"kind": "Deployment", "name": "storefront", "controller": True}]}})
        self.assertEqual(len([p for p in self.doc["kinds"]["pods"] if p["metadata"].get("ownerReferences")]), probe.PODS_PER_OWNER)
        self.assertEqual(self.doc["cluster"], {"server_host": "abc123.gr7.us-east-1.eks.amazonaws.com", "name": None})
        self.assertEqual(self.doc["kube_version"]["minor"], "1.31")
        for key in ("env_values", "managed_fields", "last_applied", "long_annotations", "data_fields", "long_messages", "commands"):
            self.assertGreater(self.doc["removed"].get(key, 0), 0, key)

    def test_reduction_is_idempotent_and_accepts_a_kubectl_list(self):
        self.assertEqual(probe.sanitize_document(json.loads(self.text))["kinds"], self.doc["kinds"])
        flat = {"apiVersion": "v1", "kind": "List", "items": [i for v in self.raw["lists"].values() for i in v["items"]]}
        self.assertEqual(probe.sanitize_document(flat)["kinds"]["deployments"], self.doc["kinds"]["deployments"])
        self.assertEqual(probe.server_host("https://user:pw@evil/x"), None, "a URL with credentials keeps nothing")
        self.assertEqual(probe.server_host("https://ABC.gr7.eu-west-1.eks.amazonaws.com:443/path?q"), "abc.gr7.eu-west-1.eks.amazonaws.com")

    def test_secrets_and_configmaps_with_data_are_refused(self):
        secret = {"apiVersion": "v1", "kind": "Secret", "metadata": {"name": "db", "namespace": "shop"}, "data": {"password": "aHVudGVyMg=="}}
        configmap = {"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": "cfg", "namespace": "shop"}, "data": {"k": "v"}}
        for label, doc in (("secret in a list", k8s_fixture.export(REGISTRY, extra_items={"services": [secret]})),
                           ("secret list", dict(self.raw, lists=dict(self.raw["lists"], secrets={"kind": "List", "items": [{"metadata": {"name": "x"}}]}))),
                           ("configmap with data", k8s_fixture.export(REGISTRY, extra_items={"pods": [configmap]})),
                           ("kubectl List", {"kind": "List", "items": [secret]})):
            with self.subTest(label), self.assertRaises(probe.Refused):
                probe.sanitize_document(doc)
        empty = dict(configmap, data={})
        kept = probe.sanitize_document(k8s_fixture.export(REGISTRY, extra_items={"pods": [empty]}))
        self.assertEqual(kept["removed"].get("dropped_kinds"), 1, "a ConfigMap without data is dropped, not stored")


# ---- export scripts ------------------------------------------------------------------------------------------------
def fake_kubectl(test):
    tmp = tempfile.TemporaryDirectory()
    test.addCleanup(tmp.cleanup)
    bindir = Path(tmp.name) / "bin"
    bindir.mkdir()
    exe = bindir / "kubectl"
    exe.write_text(FAKE_KUBECTL)
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    log = Path(tmp.name) / "log"
    env = dict(os.environ, FAKE_KUBECTL_LOG=str(log), PATH=f"{bindir}{os.pathsep}{os.environ['PATH']}")
    return Path(tmp.name), env, log


class ExportScripts(unittest.TestCase):
    def check_calls(self, log):
        calls = [json.loads(line) for line in log.read_text().splitlines()]
        verbs = [c[0] for c in calls]
        self.assertEqual(set(verbs), {"version", "config", "get"})
        self.assertEqual([c for c in calls if c[0] == "config"], [["config", "view", "--minify", "-o", "jsonpath={.clusters[0].cluster.server}"]])
        kinds = [c[1] for c in calls if c[0] == "get"]
        self.assertEqual(kinds, [name for name, _ in probe.KINDS])
        self.assertTrue(all("-o" in c and "json" in c for c in calls if c[0] == "get"))
        self.assertTrue(all(("-A" in c) == (c[1] not in ("namespaces", "nodes")) for c in calls if c[0] == "get"))
        self.assertFalse([c for c in calls if any(x in ("secrets", "configmaps", "secret", "configmap", "exec", "logs") for x in c)])

    def test_sh_export_runs_only_the_fixed_reads_and_writes_valid_json(self):
        base, env, log = fake_kubectl(self)
        out = base / "export.json"
        result = run_sh(str(EXPORT_SH), "--output", str(out), "--cluster-name", 'shop"q', capture_output=True, text=True, env=env, cwd=base)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.check_calls(log)
        text = out.read_text()
        doc = json.loads(text)
        # The script sanitizes before it writes: the file the person hands over already has no environment values.
        self.assertEqual((doc["collector"], doc["cluster"]["name"]), (probe.COLLECTOR, 'shop"q'))
        self.assertEqual(doc["cluster"]["server_host"], probe.server_host(SERVER))
        self.assertEqual(doc["errors"], {"networkpolicies": "forbidden"})
        self.assertNotIn("managedFields", text)
        self.assertNotIn("last-applied-configuration", text)
        self.assertNotIn(SECRET_VALUE, text, "the environment value never reaches the file")
        for pod in doc["kinds"].get("pods", []):
            for c in pod.get("spec", {}).get("containers", []):
                self.assertTrue(all("value" not in e for e in c.get("env", [])), "no environment value in the written file")
        self.assertEqual(stat.S_IMODE(out.stat().st_mode) & 0o077, 0, "the export is readable by its owner only")
        self.assertEqual(probe.sanitize_document(doc)["kinds"], doc["kinds"], "the importer accepts the sanitized file as it is")

    @unittest.skipUnless(shutil.which("pwsh") or shutil.which("pwsh-preview"), "PowerShell 7 not available")
    def test_powershell_export_matches(self):
        base, env, log = fake_kubectl(self)
        out = base / "export.json"
        result = run_pwsh(shutil.which("pwsh") or shutil.which("pwsh-preview"), "-NoProfile", "-File", str(EXPORT_PS1), "-Output", str(out),
                          capture_output=True, text=True, env=env, cwd=base)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.check_calls(log)
        text = out.read_text()
        self.assertEqual(json.loads(text)["collector"], probe.COLLECTOR, "sanitized before it is written, as with the sh script")
        self.assertNotIn(SECRET_VALUE, text)


# ---- scope option ------------------------------------------------------------------------------------------------
class ScopeOption(unittest.TestCase):
    def write(self, tmp, *extra):
        out = Path(tmp) / f"scope-{len(list(Path(tmp).glob('scope-*')))}.json"
        result = run_python(str(SCOPE), "write", "--account", ACCOUNT, "--regions", REGION, "--workload-name", "shop", "--type", "account",
                            "--profile", "p", "--confirmed-by", "interview", *extra, "--output", str(out), capture_output=True, text=True)
        return result, (json.loads(out.read_text()) if out.is_file() else None)

    def test_import_and_host_modes_are_recorded_and_nothing_without_the_option(self):
        with tempfile.TemporaryDirectory() as tmp:
            export = Path(tmp) / "moda-k8s-export.json"
            export.write_text("{}")
            result, doc = self.write(tmp)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertNotIn("kubernetes_inspection", doc, "without k8s nothing changes")
            self.assertNotIn("kubernetes_inspection", result.stdout)
            result, doc = self.write(tmp, "--kubernetes-import", str(export), "--kubernetes-confirmed", "--kubernetes-include-namespace", "karpenter")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(doc["kubernetes_inspection"], {"mode": "import", "path": str(export.resolve()), "confirmed": True,
                                                             "include_namespaces": ["karpenter"]})
            result, doc = self.write(tmp, "--inspect-instance", INSTANCE, "--kubernetes-host", INSTANCE, "--kubernetes-confirmed")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(doc["kubernetes_inspection"], {"mode": "host", "instance_id": INSTANCE, "confirmed": True})
            self.assertEqual(scope_module.validate(doc), [])

    def test_host_mode_needs_host_inspection_on_the_same_instance_and_bad_records_are_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            result, _ = self.write(tmp, "--kubernetes-host", INSTANCE, "--kubernetes-confirmed")
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("host inspection on the same instance", result.stderr)
            result, _ = self.write(tmp, "--inspect-instance", "i-0fedcba9876543210", "--kubernetes-host", INSTANCE, "--kubernetes-confirmed")
            self.assertNotEqual(result.returncode, 0)
            result, _ = self.write(tmp, "--kubernetes-import", str(Path(tmp) / "missing.json"))
            self.assertNotEqual(result.returncode, 0)
            result, _ = self.write(tmp, "--kubernetes-include-namespace", "karpenter")
            self.assertNotEqual(result.returncode, 0)
        base = {"enabled": True, "instance_ids": [INSTANCE]}
        for record, needle in (({"mode": "cluster", "confirmed": True}, "mode"), ({"mode": "import", "confirmed": True}, "path"),
                               ({"mode": "import", "path": "x.json", "confirmed": "yes"}, "confirmed"),
                               ({"mode": "host", "instance_id": "bastion", "confirmed": True}, "instance_id"),
                               ({"mode": "host", "instance_id": INSTANCE, "path": "x", "confirmed": True}, "only for mode import"),
                               ({"mode": "import", "path": "x.json", "confirmed": True, "include_namespaces": ["Bad_NS"]}, "include_namespaces"), ("x", "object")):
            with self.subTest(record=record):
                problems = scope_module.kubernetes_problems(record, base)
                self.assertTrue(any(needle in p for p in problems), problems)


# ---- import ------------------------------------------------------------------------------------------------------
class Import(unittest.TestCase):
    def test_import_records_source_checksum_version_server_host_and_binding(self):
        run, result = import_run(self)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Delete it", result.stderr)
        meta = json.loads((run / "03-kubernetes/kubernetes-manifest.json").read_text())
        raw = (run / "03-kubernetes/raw/k0001.json").read_bytes()
        self.assertEqual(meta["evidence"]["sha256"], hashlib.sha256(raw).hexdigest(), "the checksum is of the sanitized document")
        self.assertEqual((meta["source"], meta["status"], meta["kube_version"]), ("import", "observed", "1.31"))
        self.assertEqual(meta["cluster"]["server_host"], "abc123.gr7.us-east-1.eks.amazonaws.com")
        self.assertEqual(meta["binding"], {"resource_id": rid("eks.cluster", "shop"), "method": "server_url"})
        self.assertEqual(meta["input_name"], "moda-k8s-export.json")
        self.assertTrue(meta["imported_at"] and meta["exported_at"] == "2026-12-01T01:02:03Z")
        self.assertNotIn(SECRET_VALUE, raw.decode() + json.dumps(meta))
        self.assertNotIn(str(run.parent), json.dumps(meta), "only the file's base name is recorded")

    def test_binding_falls_back_to_node_instances_or_a_named_cluster(self):
        inventory = {"resources": inventory_resources()}
        doc = probe.sanitize_document(k8s_fixture.export(REGISTRY, server="https://unknown.example", instances=NODES))
        self.assertEqual(k8s_import.bind(doc, inventory), (rid("eks.cluster", "shop"), "node_instances"))
        self.assertEqual(k8s_import.bind(doc, inventory, "other"), (rid("eks.cluster", "other"), "named"))
        with self.assertRaises(ValueError):
            k8s_import.bind(doc, inventory, "absent")
        lone = probe.sanitize_document(k8s_fixture.export(REGISTRY, server="", instances=("i-0ccccccccccccccc0", "i-0ddddddddddddddd0")))
        self.assertEqual(k8s_import.bind(lone, inventory), (None, "unbound"))

    def test_consent_path_and_refusals(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = make_run(Path(tmp).resolve(), mode=None)
            out = run / "03-kubernetes"
            result = run_python(str(IMPORT), "--scope", str(run / "scope.json"), "--as-is", str(run / "03-as-is"), "--output", str(out),
                                "--input", str(run / "x.json"), capture_output=True, text=True)
            self.assertEqual(result.returncode, 1)
            self.assertIn("kubernetes_inspection_not_in_scope", result.stderr)
            self.assertFalse(out.exists())
        with tempfile.TemporaryDirectory() as tmp:
            run = make_run(Path(tmp).resolve())
            other = run.parent / "other.json"
            other.write_text("{}")
            result = run_python(str(IMPORT), "--scope", str(run / "scope.json"), "--as-is", str(run / "03-as-is"), "--output", str(run / "03-kubernetes"),
                                "--input", str(other), capture_output=True, text=True)
            self.assertIn("input_differs_from_the_file_named_in_scope", result.stderr)
        secret = {"apiVersion": "v1", "kind": "Secret", "metadata": {"name": "db"}, "data": {"password": "aHVudGVyMg=="}}
        run, result = import_run(self, export=k8s_fixture.export(REGISTRY, extra_items={"pods": [secret]}))
        self.assertEqual(result.returncode, 1)
        self.assertIn("refused: secret_object_refused", result.stderr)
        self.assertFalse((run / "03-kubernetes").exists(), "nothing is written for a refused file")

    def test_merge_adds_k0001_and_refuses_a_tampered_payload(self):
        run, result = import_run(self)
        supplement_records(run / "03-supplementary", [("s0001", "eks", "list-insights", [], {"insights": []}, [])])
        ids = merge.merge(run / "03-as-is", run / "03-supplementary", run / "03-as-is-enriched")
        self.assertEqual(ids, ["s0001", "k0001"])
        inventory, manifest, calls = review.verify_inputs(run / "03-as-is-enriched")
        record = calls["k0001"]
        self.assertEqual((record["service"], record["operation"], record["raw_path"]), ("kubernetes", "kubectl-get-export", "raw/kubernetes/k0001.json"))
        self.assertEqual(record["resource_ids"], [rid("eks.cluster", "shop")])
        self.assertEqual((record["collection_method"], record["kubernetes"]["source"]), ("local_file", "import"))
        self.assertEqual(manifest["kubernetes_evidence_added"], 1)
        self.assertTrue(manifest["read_only"], "an import made by the person is not remote execution")
        self.assertEqual(len(inventory["resources"]), len(inventory_resources()), "Kubernetes objects are evidence, not inventory resources")
        raw = run / "03-kubernetes/raw/k0001.json"
        doc = json.loads(raw.read_text())
        doc["kinds"]["deployments"][0]["spec"]["template"]["spec"]["containers"][0]["env"][0]["value"] = SECRET_VALUE
        raw.write_text(json.dumps(doc))
        with self.assertRaises(ValueError):
            merge.merge(run / "03-as-is", run / "03-supplementary", run / "03-as-is-tampered")
        meta = json.loads((run / "03-kubernetes/kubernetes-manifest.json").read_text())
        meta["evidence"]["sha256"] = hashlib.sha256(raw.read_bytes()).hexdigest()
        (run / "03-kubernetes/kubernetes-manifest.json").write_text(json.dumps(meta))
        with self.assertRaisesRegex(ValueError, "not_in_sanitized_form"):
            merge.merge(run / "03-as-is", run / "03-supplementary", run / "03-as-is-tampered2")


# ---- host path ---------------------------------------------------------------------------------------------------
def host_args(root, **changes):
    args = argparse.Namespace(transport="ssm", host=None, user=None, port=22, known_hosts=root / "known", identity_file=None, instance_id=INSTANCE,
                              profile="assessment", environment=False, expected_account=ACCOUNT, region=REGION, app_root=[], execute=True,
                              output=root / "out", kubernetes=True, kubeconfig=None, kube_context=None)
    for k, v in changes.items():
        setattr(args, k, v)
    return args


class HostPath(unittest.TestCase):
    def test_the_kubernetes_payload_is_built_only_for_ssm_with_kubernetes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            host.validate_args(host_args(root))
            for changes, needle in (({"transport": "ssh", "host": "10.0.0.1", "user": "ec2-user"}, "requires_ssm"), ({"app_root": ["/srv"]}, "no_app_root"),
                                    ({"kubeconfig": "relative/config"}, "absolute"), ({"kubeconfig": "/x/../etc/passwd"}, "absolute"),
                                    ({"kubernetes": False, "kubeconfig": "/home/ec2-user/.kube/config"}, "need_kubernetes")):
                with self.subTest(changes=changes), self.assertRaisesRegex(ValueError, needle):
                    host.validate_args(host_args(root, **changes))
            code = host.probe_code(host_args(root, kubeconfig="/home/ec2-user/.kube/config"))
            self.assertIn(probe.COLLECTOR, code)
            self.assertIn((SCRIPTS / "_k8s_probe.py").read_text(), code)
            self.assertNotIn("moda-host-metadata-v1", code)
            self.assertIn("moda-host-metadata-v1", host.probe_code(host_args(root, kubernetes=False, app_root=["/srv/app"])))
            command = host.ssm_command(code)
            encoded = command[command.index("b64decode('") + len("b64decode('"):command.rindex("')")]
            self.assertEqual(zlib.decompress(base64.b64decode(encoded)).decode(), code)
            self.assertLess(len(command), 24000)

    def test_execution_needs_the_confirmed_host_scope(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            for label, kwargs, ok in (("confirmed", {"mode": "host"}, True), ("import mode", {"mode": "import"}, False),
                                      ("other instance", {"mode": "host", "instance": "i-0fedcba9876543210"}, False),
                                      ("no host inspection", {"mode": "host", "host_inspection": {"enabled": False, "instance_ids": []}}, False)):
                with self.subTest(label):
                    run = make_run(base / label.replace(" ", "-"), **kwargs)
                    problem = host.kubernetes_consent(host_args(run, output=run / "03-kubernetes-host" / INSTANCE))
                    self.assertEqual(problem is None, ok, problem)
            self.assertIn("needs_the_run_scope", host.kubernetes_consent(host_args(base, output=base / "nowhere/out")))

    def test_host_side_export_sanitizes_before_it_returns_and_the_importer_records_it(self):
        raw = k8s_fixture.export(REGISTRY, server=SERVER, instances=NODES)
        seen = []

        def fake_run(argv, **kwargs):
            seen.append(argv)
            self.assertEqual(argv[0], "kubectl")
            self.assertEqual(kwargs["env"].get("KUBECONFIG"), "/home/ec2-user/.kube/config")
            self.assertEqual(kwargs["env"]["HOME"], "/home/ec2-user")
            args = argv[1:]
            if args[0] == "version":
                return completed(0, json.dumps(raw["version"]))
            if args[0] == "config":
                return completed(0, SERVER)
            return completed(0, json.dumps(raw["lists"][args[1]]))
        with patch.object(probe.subprocess, "run", side_effect=fake_run):
            envelope = probe.probe({"kubeconfig": "/home/ec2-user/.kube/config", "context": None})
        self.assertEqual(envelope["status"], "observed")
        self.assertLessEqual(len(json.dumps(envelope)), probe.MAX_OUTPUT)
        self.assertEqual([a[2] for a in seen if a[1] == "get"], [n for n, _ in probe.KINDS])
        self.assertEqual({a[1] for a in seen}, {"version", "config", "get"}, "the host runs the fixed reads only")
        text = json.dumps(envelope)
        self.assertNotIn(SECRET_VALUE, zlib.decompress(base64.b64decode(envelope["payload"])).decode() + text)
        parsed = host.parse_kubernetes_probe(text)
        self.assertEqual(parsed["document"]["collector"], probe.COLLECTOR)
        with tempfile.TemporaryDirectory() as tmp:
            run = make_run(Path(tmp).resolve(), mode="host")
            out = run / "03-kubernetes-host" / INSTANCE
            out.mkdir(parents=True)

            def aws(args, env, service, operation, *extra):
                replies = {"get-caller-identity": {"Account": ACCOUNT},
                           "describe-instances": {"Reservations": [{"Instances": [{"InstanceId": INSTANCE, "State": {"Name": "running"}}]}]},
                           "describe-instance-information": {"InstanceInformationList": [{"InstanceId": INSTANCE, "PingStatus": "Online", "PlatformType": "Linux"}]},
                           "send-command": {"Command": {"CommandId": COMMAND}},
                           "get-command-invocation": {"Status": "Success", "ResponseCode": 0, "StandardOutputContent": text}}
                if operation == "send-command":
                    self.assertEqual(extra[extra.index("--document-name") + 1], "AWS-RunShellScript")
                    params = json.loads(extra[extra.index("--parameters") + 1])
                    self.assertEqual((len(params["commands"]), params["executionTimeout"]), (1, ["90"]))
                return replies[operation]
            args = host_args(run, output=out, kubeconfig="/home/ec2-user/.kube/config")
            report_doc = {"schema_version": "1.0", "status": "planned", "transport": "ssm", "instance_id": INSTANCE, "probe": "kubernetes",
                          "probe_sha256": hashlib.sha256(host.probe_code(args).encode()).hexdigest()}
            with patch.object(host, "aws_json", side_effect=aws), patch.object(host.time, "sleep"):
                result = host.execute(args, report_doc)
            report_doc.update(status=result["status"], completed_at="2026-12-01T00:00:00+00:00")
            host.write_result(out, report_doc, result)
            self.assertEqual(report_doc["command_id"], COMMAND)
            done = run_python(str(IMPORT), "--scope", str(run / "scope.json"), "--as-is", str(run / "03-as-is"), "--from-host", str(out),
                              "--output", str(run / "03-kubernetes"), capture_output=True, text=True)
            self.assertEqual(done.returncode, 0, done.stderr)
            meta = json.loads((run / "03-kubernetes/kubernetes-manifest.json").read_text())
            self.assertEqual((meta["source"], meta["host"]["instance_id"], meta["host"]["command_id"]), ("host", INSTANCE, COMMAND))
            supplement_records(run / "03-supplementary", [("s0001", "eks", "list-insights", [], {"insights": []}, [])])
            merge.merge(run / "03-as-is", run / "03-supplementary", run / "03-as-is-enriched")
            _, manifest, calls = review.verify_inputs(run / "03-as-is-enriched")
            self.assertEqual((calls["k0001"]["collection_method"], calls["k0001"]["command_id"]), ("ssm_run_command", COMMAND))
            self.assertFalse(manifest["read_only"], "remote execution through SSM is recorded")


# ---- planning ----------------------------------------------------------------------------------------------------
class ImagePlanning(unittest.TestCase):
    def test_pod_images_feed_inspector_and_ecr_planning(self):
        run, result = import_run(self)
        self.assertEqual(result.returncode, 0, result.stderr)
        inventory = json.loads((run / "03-as-is/inventory.json").read_text())
        inventory["resources"] += [res("ecr.repository", f"arn:aws:ecr:{REGION}:{ACCOUNT}:repository/{name}", {"repositoryName": name}, name=name)
                                   for name in ("shop/storefront", "shop/other")]
        for state, expected in (("ENABLED", "inspector2"), ("DISABLED", "ecr")):
            with self.subTest(ecr=state):
                inventory["resources"] = [r for r in inventory["resources"] if r["type"] != "inspector2.account-status"] + [
                    dict(res("inspector2.account-status", ACCOUNT, {"accounts": [{"resourceState": {"ecr": {"status": state}}}]}), level="account",
                         collection={"status": "ok"})]
                commands = []

                def fake(command, **kwargs):
                    commands.append(command)
                    return completed(0, json.dumps({}))
                out = run / f"sup-{state}"
                out.mkdir()
                args = argparse.Namespace(profile="p", output=out, max_calls=400, max_workers=2, max_stacks=5, max_instances=5, source_files=0, timeout=10,
                                          max_findings=50, max_scan_targets=30, kubernetes=run / "03-kubernetes", scope=run / "scope.json")
                scope = json.loads((run / "scope.json").read_text())
                with patch.object(supplement.shutil, "which", return_value="/fake/aws"), patch.object(supplement.subprocess, "run", side_effect=fake):
                    job = supplement.Supplement(args, inventory, {}, scope)
                    job.enrich([], {"resources": [{"id": r["id"]} for r in inventory["resources"]]}, {})
                if expected == "inspector2":
                    planned = [json.loads(c[c.index("--filter-criteria") + 1]) for c in commands if c[1:3] == ["inspector2", "list-findings"]]
                    images = sorted((f["ecrImageRepositoryName"][0]["value"], f["ecrImageTags"][0]["value"]) for f in planned if "ecrImageTags" in f)
                else:
                    planned = [c for c in commands if c[1:3] == ["ecr", "describe-image-scan-findings"]]
                    images = sorted((c[c.index("--repository-name") + 1], c[c.index("--image-id") + 1].split("=", 1)[1]) for c in planned)
                self.assertEqual(images, [("payments/billing", "7.1"), ("shop/catalog-api", "2.0.1"), ("shop/storefront", "1.4.2")],
                                 "ECR images of user workloads; public images and the kube-system image of another account are not read")
                records = [r for r in job.records if r["operation"] in ("list-findings", "describe-image-scan-findings")
                           and "in-use" not in r["provenance"]["locator"]]
                self.assertTrue(records and all(r["resource_ids"] == [rid("eks.cluster", "shop")] for r in records))
                in_use = [json.loads(c[c.index("--filter-criteria") + 1]) for c in commands if "ecrImageInUseCount" in " ".join(c)]
                self.assertEqual({f.get("ecrImageRepositoryName", f.get("ecrRepositoryName"))[0]["value"] for f in in_use},
                                 {"shop/other"} if state == "ENABLED" else set(), "no in-use reads for repositories the pods name")

    def test_without_the_option_nothing_is_planned(self):
        job = supplement.Supplement.__new__(supplement.Supplement)
        job.args, job.scope = argparse.Namespace(), {"account_id": ACCOUNT}
        self.assertEqual(job.kubernetes_image_plans(set()), [])


# ---- rules -------------------------------------------------------------------------------------------------------
class Rules(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.case = unittest.TestCase()
        cls.checks, cls.facts, cls.kube, cls.run_dir = reviewed(cls.case)

    @classmethod
    def tearDownClass(cls):
        cls.case.doCleanups()

    def rule(self, rule_id, checks=None):
        found = [c for c in (checks or self.checks) if c["rule_id"] == rule_id]
        self.assertEqual(len(found), 1, rule_id)
        return found[0]

    def test_each_rule_judges_the_fixture_with_evidence_and_a_source(self):
        expected = {"K8S_SINGLE_REPLICA": ("WARN", "MEDIUM", "Reliability"), "K8S_DISRUPTION_BUDGET": ("WARN", "LOW", "Reliability"),
                    "K8S_HEALTH_PROBES": ("WARN", "MEDIUM", "Reliability"), "K8S_ZONE_SPREAD": ("WARN", "LOW", "Reliability"),
                    "K8S_RESOURCE_REQUESTS": ("WARN", "MEDIUM", "Cost Optimization"), "K8S_MEMORY_LIMITS": ("WARN", "LOW", "Performance Efficiency"),
                    "K8S_AUTOSCALING": ("WARN", "LOW", "Performance Efficiency"), "K8S_PRIVILEGED_CONTAINER": ("FAIL", "HIGH", "Security"),
                    "K8S_HOST_NAMESPACE": ("WARN", "MEDIUM", "Security"), "K8S_PRIVILEGE_ESCALATION": ("WARN", "MEDIUM", "Security"),
                    "K8S_RUN_AS_NON_ROOT": ("WARN", "MEDIUM", "Security"), "K8S_IMAGE_TAG": ("WARN", "LOW", "Security"),
                    "K8S_IMAGE_REGISTRY": ("WARN", "LOW", "Security"), "K8S_LOAD_BALANCER_SCHEME": ("WARN", "MEDIUM", "Security"),
                    "K8S_NETWORK_POLICY": ("WARN", "LOW", "Security"), "K8S_REMOVED_API_VERSION": ("WARN", "MEDIUM", "Operational Excellence"),
                    "K8S_CAPABILITIES_DROP": ("WARN", "LOW", "Security"), "K8S_SECCOMP_PROFILE": ("WARN", "LOW", "Security"),
                    "K8S_READONLY_ROOT_FS": ("WARN", "LOW", "Security"), "K8S_SERVICE_ACCOUNT_TOKEN": ("WARN", "LOW", "Security"),
                    "K8S_DEFAULT_SERVICE_ACCOUNT": ("WARN", "LOW", "Security"), "K8S_POD_SECURITY_ADMISSION": ("WARN", "MEDIUM", "Security"),
                    "K8S_NAMESPACE_QUOTA": ("WARN", "LOW", "Reliability")}
        self.assertEqual(set(expected), set(k8s_rules.RULES))
        for rule_id, (status, severity, pillar) in expected.items():
            with self.subTest(rule_id):
                c = self.rule(rule_id)
                self.assertEqual((c["status"], c["severity"], c["pillar"]), (status, severity, pillar))
                self.assertIn("k0001", c["evidence_ids"])
                self.assertEqual(c["resource_id"], rid("eks.cluster", "shop"))
                self.assertTrue(c["target"].endswith(" in shop"))
                self.assertTrue(any(u.startswith(("https://docs.aws.amazon.com/eks/", "https://kubernetes.io/docs/")) for u in c["source_urls"]))
                self.assertTrue(c.get("subject"))

    def test_pod_security_rules_name_what_is_missing(self):
        text = {c["rule_id"]: c["observation"] for c in self.checks if c["rule_id"].startswith("K8S_")}
        # allowPrivilegeEscalation left unset counts too (Linux allows it by default); storefront sets it to false
        self.assertIn("not set to false in 3 workloads", text["K8S_PRIVILEGE_ESCALATION"])
        self.assertNotIn("shop/storefront", text["K8S_PRIVILEGE_ESCALATION"])
        self.assertIn("payments (no label) and shop (no label)", text["K8S_POD_SECURITY_ADMISSION"])
        self.assertIn("(shop)", text["K8S_NAMESPACE_QUOTA"], "payments has a quota and a LimitRange")
        self.assertIn("no NetworkPolicy: shop", text["K8S_NETWORK_POLICY"])
        self.assertNotIn("payments", text["K8S_NETWORK_POLICY"], "payments has a default-deny ingress policy")
        self.assertIn("5 of 6 workloads run as the namespace's default ServiceAccount", text["K8S_DEFAULT_SERVICE_ACCOUNT"])
        self.assertIn("the restricted Pod Security Standard does not check this", text["K8S_READONLY_ROOT_FS"])

    def test_a_hardened_namespace_passes_the_pod_security_rules(self):
        """One namespace whose pods follow the restricted standard, with a PSA label, a default-deny policy, its own
        ServiceAccount without a token, and a quota: every pod-security rule passes."""
        secure = {"runAsNonRoot": True, "runAsUser": 1000, "allowPrivilegeEscalation": False, "readOnlyRootFilesystem": True,
                  "capabilities": {"drop": ["ALL"]}, "seccompProfile": {"type": "RuntimeDefault"}}
        fx = k8s_fixture
        doc = fx.export(REGISTRY, server=SERVER, instances=NODES)
        items = {k: v["items"] for k, v in doc["lists"].items()}
        for kind in list(items):
            if kind != "nodes":
                items[kind] = [o for o in items[kind] if (o.get("metadata") or {}).get("namespace") in ("kube-system", None) and kind != "namespaces"]
        items["namespaces"] = [{"apiVersion": "v1", "kind": "Namespace", "metadata": fx.meta(n, labels={"pod-security.kubernetes.io/enforce": "restricted"} if n == "vault" else None),
                                "status": {"phase": "Active"}} for n in ("vault", "kube-system")]
        items["deployments"] = [d for d in items.get("deployments", [])] + [fx.deployment("api", "vault", 2, [fx.container("api", f"{REGISTRY}/vault/api:1.0", security=secure)],
                                              serviceAccountName="api", securityContext={"seccompProfile": {"type": "RuntimeDefault"}},
                                              topologySpreadConstraints=[{"topologyKey": "topology.kubernetes.io/zone", "maxSkew": 1}])]
        items["serviceaccounts"] = [{"apiVersion": "v1", "kind": "ServiceAccount", "metadata": fx.meta("api", "vault"), "automountServiceAccountToken": False}]
        items["networkpolicies"] = [{"apiVersion": "networking.k8s.io/v1", "kind": "NetworkPolicy", "metadata": fx.meta("deny", "vault"),
                                     "spec": {"podSelector": {}, "policyTypes": ["Ingress"]}},
                                    {"apiVersion": "networking.k8s.io/v1", "kind": "NetworkPolicy", "metadata": fx.meta("allow-alb", "vault"),
                                     "spec": {"podSelector": {"matchLabels": {"app": "api"}}, "policyTypes": ["Ingress"], "ingress": [{"from": []}]}}]
        items["resourcequotas"] = [{"apiVersion": "v1", "kind": "ResourceQuota", "metadata": fx.meta("q", "vault"), "spec": {"hard": {"pods": "20"}}}]
        doc["lists"] = {k: {"apiVersion": "v1", "kind": "List", "items": v} for k, v in items.items()}
        checks, _, kube, _ = reviewed(self, export=doc, inspector=False)
        for rule in ("K8S_PRIVILEGE_ESCALATION", "K8S_CAPABILITIES_DROP", "K8S_SECCOMP_PROFILE", "K8S_READONLY_ROOT_FS", "K8S_SERVICE_ACCOUNT_TOKEN",
                     "K8S_DEFAULT_SERVICE_ACCOUNT", "K8S_POD_SECURITY_ADMISSION", "K8S_NAMESPACE_QUOTA", "K8S_NETWORK_POLICY", "K8S_RUN_AS_NON_ROOT"):
            with self.subTest(rule):
                self.assertEqual(self.rule(rule, checks)["status"], "PASS", self.rule(rule, checks)["observation"])
        ns = next(n for n in kube["exports"][0]["namespaces"] if n["name"] == "vault")
        self.assertEqual((ns["default_deny"], ns["pod_security"]), (True, {"enforce": "restricted"}))

    def test_observations_name_the_workloads_and_skip_system_namespaces(self):
        text = {c["rule_id"]: c["observation"] for c in self.checks if c["rule_id"].startswith("K8S_")}
        self.assertIn("shop/cart", text["K8S_SINGLE_REPLICA"])
        self.assertIn("1 of 4", text["K8S_SINGLE_REPLICA"], "storefront, cart, catalog and billing; coredns in kube-system is skipped")
        self.assertIn("shop/catalog and payments/billing", text["K8S_DISRUPTION_BUDGET"])
        self.assertIn("behind a Service without a readiness probe: shop/cart", text["K8S_HEALTH_PROBES"])
        self.assertIn("us-east-1a, us-east-1b", text["K8S_ZONE_SPREAD"])
        self.assertIn("(shop/cart)", text["K8S_RESOURCE_REQUESTS"], "billing's requests come from its namespace's LimitRange")
        self.assertIn("shop/log-agent (privileged agent, hostPath /var/log)", text["K8S_PRIVILEGED_CONTAINER"])
        self.assertIn("hostNetwork", text["K8S_HOST_NAMESPACE"])
        self.assertIn("shop/catalog", text["K8S_PRIVILEGE_ESCALATION"])
        self.assertIn("running as root (runAsUser 0 or runAsNonRoot false): shop/catalog", text["K8S_RUN_AS_NON_ROOT"])
        self.assertIn("redis:latest and busybox", text["K8S_IMAGE_TAG"])
        self.assertIn("redis:latest and busybox", text["K8S_IMAGE_REGISTRY"])
        self.assertIn("2 image(s) are referenced", text["K8S_IMAGE_TAG"], "the verb agrees with the count")
        self.assertIn("2 image(s) come from", text["K8S_IMAGE_REGISTRY"])
        self.assertIn("2 object(s) use API versions", text["K8S_REMOVED_API_VERSION"])
        self.assertIn("shop/catalog-public (internet-facing, load balancer in the inventory)", text["K8S_LOAD_BALANCER_SCHEME"])
        self.assertNotIn("billing-nlb", text["K8S_LOAD_BALANCER_SCHEME"], "the internal annotation counts")
        self.assertIn("no NetworkPolicy: shop;", text["K8S_NETWORK_POLICY"])
        self.assertIn("shop/catalog Deployment manifest extensions/v1beta1 (removed in 1.16, use apps/v1)", text["K8S_REMOVED_API_VERSION"])
        self.assertIn("PodDisruptionBudget manifest policy/v1beta1", text["K8S_REMOVED_API_VERSION"])
        joined = " ".join(text.values())
        for skipped in ("coredns", "kube-system", "cloudwatch-agent", "amazon-cloudwatch", "eks/coredns"):
            self.assertNotIn(skipped, joined, skipped)
        export = self.kube["exports"][0]
        self.assertEqual(sorted(export["skipped_namespaces"]), ["amazon-cloudwatch", "kube-system"])
        self.assertEqual(sorted(w["key"] for w in export["workloads"]), ["DaemonSet/shop/log-agent", "Deployment/payments/billing", "Deployment/shop/cart",
                                                                        "Deployment/shop/catalog", "Deployment/shop/storefront", "Pod/shop/debug"])

    def test_an_included_add_on_namespace_is_judged(self):
        case = unittest.TestCase()
        checks, _, kube, _ = reviewed(case, include=["amazon-cloudwatch"])
        self.addCleanup(case.doCleanups)
        self.assertIn("amazon-cloudwatch/cloudwatch-agent", self.rule("K8S_PRIVILEGED_CONTAINER", checks)["observation"])
        self.assertNotIn("coredns", json.dumps(kube))

    def test_a_clean_cluster_passes_and_unreadable_kinds_are_unknown(self):
        clean = k8s_fixture.export(REGISTRY, server=SERVER, instances=NODES)
        lists = clean["lists"]
        for name in ("deployments", "daemonsets", "services", "pods"):
            lists[name]["items"] = [i for i in lists[name]["items"] if i["metadata"]["name"] in ("storefront", "storefront-7d9-0")]
        lists["poddisruptionbudgets"]["items"][0]["metadata"]["annotations"] = {}
        lists["networkpolicies"]["items"].append(dict(copy.deepcopy(lists["networkpolicies"]["items"][0]), metadata={"name": "deny", "namespace": "shop"}))
        case = unittest.TestCase()
        self.addCleanup(case.doCleanups)
        checks, _, _, _ = reviewed(case, export=clean)
        for rule_id in ("K8S_SINGLE_REPLICA", "K8S_DISRUPTION_BUDGET", "K8S_HEALTH_PROBES", "K8S_ZONE_SPREAD", "K8S_RESOURCE_REQUESTS", "K8S_MEMORY_LIMITS",
                        "K8S_AUTOSCALING", "K8S_PRIVILEGED_CONTAINER", "K8S_HOST_NAMESPACE", "K8S_PRIVILEGE_ESCALATION", "K8S_RUN_AS_NON_ROOT",
                        "K8S_IMAGE_TAG", "K8S_IMAGE_REGISTRY", "K8S_NETWORK_POLICY", "K8S_REMOVED_API_VERSION"):
            with self.subTest(rule_id):
                self.assertEqual(self.rule(rule_id, checks)["status"], "PASS", self.rule(rule_id, checks)["observation"])
        self.assertFalse([c for c in checks if c["rule_id"] == "K8S_LOAD_BALANCER_SCHEME"], "no LoadBalancer Service, no check")
        forbidden = k8s_fixture.export(REGISTRY, server=SERVER, instances=NODES)
        forbidden["lists"]["networkpolicies"], forbidden["errors"] = None, {"networkpolicies": "forbidden"}
        case2 = unittest.TestCase()
        self.addCleanup(case2.doCleanups)
        checks, _, kube, run = reviewed(case2, export=forbidden)
        policy = self.rule("K8S_NETWORK_POLICY", checks)
        self.assertEqual((policy["status"], policy["confidence"]), ("UNKNOWN", "unverified"))
        self.assertIn("could not read", policy["question"])
        manifest = json.loads((run / "03-as-is-enriched/collection-manifest.json").read_text())
        self.assertEqual(manifest["status"], "partial", "a partial export keeps the snapshot partial")

    def test_one_zone_is_not_applicable_and_older_snapshots_get_no_kubernetes_checks(self):
        one = k8s_fixture.export(REGISTRY, server=SERVER, zones=("us-east-1a", "us-east-1a"), instances=NODES)
        case = unittest.TestCase()
        self.addCleanup(case.doCleanups)
        checks, _, _, _ = reviewed(case, export=one)
        self.assertEqual(self.rule("K8S_ZONE_SPREAD", checks)["status"], "NOT_APPLICABLE")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "snap"
            write_base(root)
            inventory, manifest, calls = review.verify_inputs(root)
            kube = {}
            checks = review.evaluate(inventory, manifest, calls, root, None, None, facts={}, kubernetes_facts=kube)
            self.assertFalse([c for c in checks if c["rule_id"].startswith("K8S_")])
            self.assertEqual(kube, {})

    def test_images_become_software_components_and_workloads_link_their_findings(self):
        images = {c["name"]: c for c in self.facts["components"] if c["kind"] == "k8s.image"}
        self.assertEqual(sorted(images), ["aws-observability/aws-for-fluent-bit:2.32.0", "busybox:latest", "payments/billing:7.1", "redis:latest",
                                          "shop/catalog-api:2.0.1", "shop/storefront:1.4.2"])
        store = images["shop/storefront:1.4.2"]
        self.assertEqual((store["scan"]["source"], store["vulnerabilities"]["critical"]), ("inspector", 1))
        self.assertEqual(store["workloads"], ["shop/storefront"])
        vuln = next(c for c in self.checks if c["rule_id"] == "PACKAGE_VULNERABILITIES" and c.get("target") == "Kubernetes image shop/storefront:1.4.2")
        self.assertEqual((vuln["status"], vuln["resource_id"]), ("FAIL", None))
        self.assertIn(vuln["id"], store["finding_ids"])
        eks = next(c for c in self.facts["components"] if c["kind"] == "eks.cluster" and c["name"] == "shop")
        self.assertNotIn(vuln["id"], eks.get("finding_ids") or [], "image findings link to the image row, not the cluster row")
        rows = {w["key"]: w for w in self.kube["exports"][0]["workloads"]}
        self.assertIn(vuln["id"], rows["Deployment/shop/storefront"]["finding_ids"])
        single = self.rule("K8S_SINGLE_REPLICA")["id"]
        self.assertIn(single, rows["Deployment/shop/cart"]["finding_ids"])
        self.assertNotIn(single, rows["Deployment/shop/storefront"]["finding_ids"])
        self.assertEqual(rows["Deployment/payments/billing"]["requests"], "all", "LimitRange defaults count")
        self.assertTrue(rows["Deployment/payments/billing"]["irsa"])


# ---- report and briefs ---------------------------------------------------------------------------------------------
class ReportAndBriefs(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.case = unittest.TestCase()
        cls.checks, cls.facts, cls.kube, cls.run_dir = reviewed(cls.case)
        cls.by_id = {c["id"]: c for c in cls.checks}

    @classmethod
    def tearDownClass(cls):
        cls.case.doCleanups()

    def test_software_and_kubernetes_tables(self):
        software_html = report.software_html(self.facts, self.by_id)
        self.assertIn("Kubernetes image shop/storefront:1.4.2", software_html)
        html = report.kubernetes_html(self.kube, self.by_id)
        for text in ("Kubernetes workloads", "Namespace / workload", "Replicas", "Requests / limits", "Probes", "HPA / PDB", "Source",
                     "shop/storefront", "storefront:1.4.2", "HPA 2-6 · PDB", "readiness and liveness", "shop/cart", "redis:latest", "import",
                     "namespaces not judged: amazon-cloudwatch, kube-system", "evidence k0001"):
            self.assertIn(text, html)
        cart = html[html.index("<td>shop/cart</td>"):].split("</tr>")[0]
        single = next(c["id"] for c in self.checks if c["rule_id"] == "K8S_SINGLE_REPLICA")
        self.assertIn(f'href="#{single}"', cart)
        self.assertIn("none", cart)
        md = "\n".join(report.kubernetes_markdown(self.kube, self.by_id))
        self.assertIn("| shop/storefront | Deployment | 2/2 | storefront:1.4.2 | all / all | readiness and liveness | HPA 2-6 · PDB | import |", md)
        self.assertEqual(report.kubernetes_html(None, {}), "")
        self.assertEqual(report.kubernetes_markdown(None, {}), [])
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "04-review").mkdir()
            (Path(tmp) / "04-review/kubernetes.json").write_text("{}")
            self.assertIsNone(report.load_kubernetes(Path(tmp), {"software": "software.json"}), "older findings.json files name no Kubernetes facts")
            self.assertIsNotNone(report.load_kubernetes(Path(tmp), {"kubernetes": "kubernetes.json"}))

    def test_evidence_index_names_the_export(self):
        manifest = json.loads((self.run_dir / "03-as-is-enriched/collection-manifest.json").read_text())
        rows = report.evidence_index(manifest, [c for c in self.checks if c["rule_id"].startswith("K8S_")], [])
        row = next(r for r in rows if r["id"] == "k0001")
        self.assertEqual(row["what"], "kubectl get (Kubernetes export, import)")
        self.assertIn("k0001", report.ref_links(["k0001"], set()))
        self.assertIn('href="#ev-k0001"', report.ref_links(["k0001"], set()))

    def test_containers_brief_gets_the_facts_and_devops_a_handoff(self):
        run = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, run)
        (run / "04-review").mkdir()
        (run / "04-review/kubernetes.json").write_text(json.dumps(self.kube))
        ctx = SimpleNamespace(run=run, findings={"kubernetes": "kubernetes.json"})
        containers, devops = advice.kubernetes_section(ctx, "containers"), advice.kubernetes_section(ctx, "devops")
        self.assertIn("You own the `K8S_*` findings", containers)
        self.assertIn("| shop/cart | Deployment | 1/1 |", containers)
        self.assertIn("LoadBalancer Service shop/catalog-public: internet-facing", containers)
        self.assertIn("stay yours", devops)
        self.assertEqual(advice.kubernetes_section(ctx, "database"), "")
        self.assertEqual(advice.kubernetes_section(SimpleNamespace(run=run, findings={}), "containers"), "", "no export, no section")
        import re
        for rule_id in k8s_rules.RULES:
            self.assertTrue(re.search(advice.SPECIALISTS["containers"]["rules"], rule_id), rule_id)
            self.assertFalse(re.search(advice.SPECIALISTS["devops"]["rules"], rule_id), rule_id)
        guide = (ROOT / "skills/aws-modernization-pathway/references/specialists/containers.md").read_text()
        for needle in ("requests first", "PodDisruptionBudget", "readiness probes", "multi-architecture images", "Claim anything about the inside of a Kubernetes cluster"):
            self.assertIn(needle, guide)

    def test_new_labels_have_glossary_terms(self):
        glossary = json.loads((ROOT / "skills/aws-mcp-setup/assets/glossary.ko.json").read_text(encoding="utf-8"))["terms"]
        for term in ("Kubernetes workloads", "Namespace / workload", "Replicas", "Images", "Requests / limits", "Probes", "HPA / PDB", "requests",
                     "memory limits", "readiness and liveness", "no readiness", "no liveness", "Kubernetes image", "all", "some", "none", "partial"):
            self.assertIn(term, glossary)
            self.assertFalse(glossary[term].endswith(("\ub2c8\ub2e4", "\ub2e4.")), term)


# ---- guard -------------------------------------------------------------------------------------------------------
class Guard(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name).resolve()
        self.home, self.project = base / "home", base / "project"
        (self.home / ".kube").mkdir(parents=True)
        (self.home / ".kube/config").write_text("token: x")
        self.project.mkdir()
        self.run = make_run(self.project, mode="host")

    def tearDown(self):
        self.tmp.cleanup()

    def shell(self, command, cwd=None):
        return run_python(str(HOOK), "guard", input=json.dumps({"tool_name": "shell", "tool_input": {"command": command}}), capture_output=True,
                          text=True, cwd=cwd or self.project, env=dict(os.environ, HOME=str(self.home)))

    def test_kubectl_and_token_generation_are_blocked_during_a_run(self):
        for command in ("kubectl get pods -A -o json", "/usr/local/bin/kubectl get secrets -A", "KUBECONFIG=/tmp/k kubectl get ns",
                        "echo shop | xargs kubectl get deploy -n", "bash -c 'kubectl get nodes'", "helm list -A", "eksctl get cluster",
                        "sh skills/aws-as-is-analysis/scripts/k8s_export.sh --output x.json", "pwsh -File k8s_export.ps1",
                        "cat ~/.kube/config", f"cat {self.home}/.kube/config",
                        "python3 -c \"import subprocess; subprocess.run(['kubectl', 'get', 'pods'])\"",
                        "aws eks get-token --cluster-name shop --profile assessment --region us-east-1"):
            with self.subTest(command=command):
                result = self.shell(command)
                self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("k8s_export.sh", self.shell("kubectl get pods").stderr)

    def test_the_import_helper_and_reading_the_script_stay_allowed(self):
        for command in ("python3 skills/aws-as-is-analysis/scripts/k8s_import.py --scope scope.json --as-is 03-as-is --output 03-kubernetes",
                        "cat skills/aws-as-is-analysis/scripts/k8s_export.sh", "grep kubectl README.md",
                        "python3 skills/aws-as-is-analysis/scripts/inspect_host.py --transport ssm --kubernetes --kubeconfig /home/ec2-user/.kube/config"
                        " --instance-id i-0123456789abcdef0 --output out"):
            with self.subTest(command=command):
                result = self.shell(command)
                self.assertEqual(result.returncode, 0, result.stderr)
        outside = Path(self.tmp.name) / "elsewhere"
        outside.mkdir()
        self.assertEqual(self.shell("kubectl get pods", cwd=outside).returncode, 0, "outside an assessment project kubectl is not the guard's business")
        self.assertIsNotNone(hook.judge("eks", "get-token"), "eks get-token stays blocked everywhere")

    def test_plan_check_refuses_send_command_from_the_agent(self):
        command = ("aws ssm send-command --instance-ids i-0123456789abcdef0 --document-name AWS-RunShellScript --parameters "
                   "commands=kubectl --region us-east-1 --profile assessment")
        (self.run / "agent-commands.json").write_text(json.dumps({"commands": [{"id": "c1", "purpose": "list pods", "command": command}]}))
        result = run_python(str(PLAN_CHECK), "--run-dir", str(self.run), capture_output=True, text=True)
        self.assertEqual(result.returncode, 2, result.stdout)
        self.assertIn("only by inspect_host.py", result.stdout)


if __name__ == "__main__":
    unittest.main()
