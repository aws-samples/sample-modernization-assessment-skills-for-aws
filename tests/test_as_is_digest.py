"""The snapshot digest the current-state report is written from: capped, one line per in-scope resource, and views of
one item. All evidence is synthetic."""
import json
from pathlib import Path
import tempfile
import unittest

from harness import run_python
from test_workflow import ROOT, load

digest_mod = load("as_is_digest", "skills/aws-as-is-analysis/scripts/as_is_digest.py")
SCRIPT = str(ROOT / "skills/aws-as-is-analysis/scripts/as_is_digest.py")
ACCOUNT = "111111111111"
CLUSTER = f"{ACCOUNT}:us-east-1:rds.cluster:orders-db"
SG = f"{ACCOUNT}:us-east-1:ec2.security-group:sg-0abc"
OUTSIDE = f"{ACCOUNT}:us-east-1:s3.bucket:other-team-logs"


def build(root, extra_resources=0):
    snap = root / "03-as-is-enriched"
    (snap / "raw/supplementary").mkdir(parents=True)
    resources = [
        {"id": CLUSTER, "type": "rds.cluster", "native_id": "orders-db", "name": "orders-db", "evidence_ids": ["e0001"],
         "attributes": {"Engine": "aurora-postgresql", "EngineVersion": "16.4", "DBClusterMembers": [{"DBInstanceIdentifier": "w", "IsClusterWriter": True}],
                        "BackupRetentionPeriod": 1, "DeletionProtection": False, "AvailabilityZones": ["us-east-1b"]}},
        {"id": SG, "type": "ec2.security-group", "native_id": "sg-0abc", "name": "orders-db-sg", "evidence_ids": ["e0002"],
         "attributes": {"IpPermissions": [{"IpProtocol": "tcp", "FromPort": 5432, "ToPort": 5432, "IpRanges": [{"CidrIp": "10.0.10.0/23"}]}]}},
        {"id": OUTSIDE, "type": "s3.bucket", "native_id": "other-team-logs", "name": "other-team-logs", "attributes": {"Secret": "x" * 5000}},
    ]
    resources += [{"id": f"{ACCOUNT}:us-east-1:logs.group:/orders/g{i}", "type": "logs.group", "native_id": f"/orders/g{i}", "name": f"/orders/g{i}",
                   "attributes": {"retentionInDays": 7}} for i in range(extra_resources)]
    inventory = {"account_id": ACCOUNT, "regions": ["us-east-1"], "resources": resources,
                 "relationships": [{"source": CLUSTER, "target": SG, "relation": "attached_to", "evidence_ids": ["e0001"]}]}
    template = {"TemplateBody": "Resources:\n  # W01: single writer, no reader.\n  DbCluster:\n    Type: AWS::RDS::DBCluster\n"}
    (snap / "raw/supplementary/s0002.json").write_text(json.dumps(template))
    (snap / "raw/supplementary/s0003.json").write_text(json.dumps({"taskDefinition": {"cpu": "512", "blob": "y" * 20000}}))
    calls = [{"id": "e0001", "service": "rds", "operation": "describe-db-clusters", "status": "ok"},
             {"id": "e0009", "service": "ce", "operation": "get-cost-and-usage", "status": "access_denied", "error_code": "AccessDenied"},
             {"id": "s0002", "service": "cloudformation", "operation": "get-template", "arguments": ["--stack-name", "orders-data"], "status": "ok",
              "evidence_kind": "template_declared", "provenance": {"origin": "orders-data"}, "raw_path": "raw/supplementary/s0002.json"},
             {"id": "s0003", "service": "ecs", "operation": "describe-task-definition",
              "arguments": ["--task-definition", f"arn:aws:ecs:us-east-1:{ACCOUNT}:task-definition/orders-api:3"], "status": "ok",
              "evidence_kind": "configuration", "provenance": {"origin": "workload"}, "raw_path": "raw/supplementary/s0003.json"}]
    (snap / "inventory.json").write_text(json.dumps(inventory))
    (snap / "collection-manifest.json").write_text(json.dumps({"status": "partial", "coverage": {"ok": 3, "access_denied": 1}, "calls": calls}))
    scoped = [{"id": CLUSTER, "reasons": ["stack:orders-data/DbCluster"]}, {"id": SG, "reasons": ["in-scope-vpc:vpc-1"]}]
    scoped += [{"id": r["id"], "reasons": ["stack:orders-obs/Logs"]} for r in resources[3:]]
    (snap / "scope-resources.json").write_text(json.dumps({"scope_type": "stack", "stacks": ["orders-data"], "resources": scoped}))
    (root / "scope.json").write_text(json.dumps({"workload_name": "orders"}))
    return root


class SnapshotDigest(unittest.TestCase):
    def test_digest_lists_scoped_resources_with_facts_templates_and_gaps_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = build(Path(tmp) / "run")
            text = digest_mod.digest(run)
            self.assertIn("### orders-data (1)", text)
            self.assertIn("rds.cluster · orders-db", text)
            self.assertIn("1 writer, no reader", text, "the diagram card facts")
            self.assertIn("in tcp:5432 from 10.0.10.0/23", text)
            self.assertIn("orders-db --attached_to--> orders-db-sg", text)
            self.assertIn("# W01: single writer, no reader.", text, "template comments are declared facts")
            self.assertIn("RDS::DBCluster x1", text)
            self.assertIn("e0009 ce get-cost-and-usage: access_denied AccessDenied", text)
            self.assertIn("task-definition/orders-api:3", text, "ARNs shortened to their resource part")
            self.assertNotIn("other-team-logs", text, "resources outside the scope stay out")
            self.assertNotIn("yyyy", text, "raw responses are not printed")

    def test_digest_is_capped_and_says_what_it_left_out(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = build(Path(tmp) / "run", extra_resources=400)
            text = digest_mod.digest(run, max_chars=8000)
            self.assertLessEqual(len(text), 8000 + 40)
            self.assertRegex(text, r"\.\.\. \d+ more; use --resource")

    def test_views_print_one_item_capped(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = build(Path(tmp) / "run")
            r = run_python(SCRIPT, "--run-dir", str(run), "--evidence", "s0003", capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn('"operation": "describe-task-definition"', r.stdout)
            self.assertIn("more characters", r.stdout)
            self.assertLess(len(r.stdout), digest_mod.VIEW_CHARS + 600)
            r = run_python(SCRIPT, "--run-dir", str(run), "--resource", "orders-db", capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn('"relation": "attached_to"', r.stdout)
            r = run_python(SCRIPT, "--run-dir", str(run), "--template", "orders-data", capture_output=True, text=True)
            self.assertIn("AWS::RDS::DBCluster", r.stdout)
            r = run_python(SCRIPT, "--run-dir", str(run), "--evidence", "s9999", capture_output=True, text=True)
            self.assertEqual(r.returncode, 1)

    def test_stage_skill_writes_the_report_from_the_digest(self):
        text = (ROOT / "skills/aws-as-is-analysis/SKILL.md").read_text(encoding="utf-8")
        self.assertIn("as_is_digest.py", text)
        self.assertIn("Do not print or read whole run files", text)
        # Field case: clients wrote the report to 03-as-is/ or the run folder, which left the enriched snapshot with the
        # merge's short note only; the skill names one path.
        self.assertIn("`$RUN_DIR/03-as-is-enriched/as-is-report.md`", text)
        entry = (ROOT / "skills/moda-skill/SKILL.template.md").read_text(encoding="utf-8")
        self.assertIn("Do not print or read whole run files", entry)


if __name__ == "__main__":
    unittest.main()
