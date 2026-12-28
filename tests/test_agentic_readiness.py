"""Optional agentic readiness (ARA) stage: vendored definitions, scope record, schema check, redaction, account
account evaluation, the report page and the stage row in moda.py status (offline fixtures, no AWS)."""
import copy
import hashlib
import importlib.util
import json
from pathlib import Path
import re
import sys
import tempfile
import unittest
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
from harness import run_python  # noqa: E402

ARA = ROOT / "skills/aws-agentic-readiness/scripts/ara.py"
SYNC = ROOT / "skills/aws-agentic-readiness/scripts/sync_upstream.py"
SCOPE = ROOT / "skills/aws-cli-setup/scripts/scope.py"
REVIEW = ROOT / "skills/aws-architecture-review/scripts/review.py"
RECOMMEND = ROOT / "skills/aws-modernization-pathway/scripts/recommend.py"
REPORT = ROOT / "skills/aws-modernization-pathway/scripts/assessment_report.py"
MODA = ROOT / "skills/moda-skill/scripts/moda.py"
FETCH = ROOT / "skills/aws-agentic-readiness/scripts/fetch_sources.py"


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ara = load("ara_under_test", ARA)
sync = load("sync_under_test", SYNC)
CATEGORY = {"API": ("API Surface", "API & Tooling"), "AUTH": ("Authentication & Authorization", "Authentication & Authorization"),
            "STATE": ("State Management", "State & Memory"), "HITL": ("Human-in-the-Loop", "Human-in-the-Loop"),
            "DATA": ("Data Accessibility", "Data Access"), "DISC": ("Discovery & Documentation", "Discovery & Documentation"),
            "OBS": ("Observability", "Observability"), "ENG": ("Engineering Maturity", "Engineering Practices")}


def ara_report(name, findings_by_id, passes=()):
    """A contract-conforming ARA JSON: the questions in findings_by_id are findings with that native severity, the
    rest are evaluations (pass for `passes`, N/A otherwise)."""
    bank = ara.question_bank()
    priority, _ = ara.contract_tables()
    findings, evaluations = [], []
    for qid, title in bank.items():
        section = qid.split("-")[0]
        if qid in findings_by_id:
            native = findings_by_id[qid]
            meta = {"native_severity": native, "safety_impact": native in ("BLOCKER", "RISK-SAFETY")}
            if qid in ara.CONDITIONAL:
                meta.update(conditional_resolution="Resolved to " + native, agent_scope="write-enabled", resolution_reasoning="writes exist")
            if qid == "DATA-Q1":
                meta["data_q1_subchecks"] = {b: {"fired": b == "b2", "severity": "RISK-SAFETY" if b == "b2" else None, "reasoning": "r"} for b in ("b1", "b2", "b3")}
            findings.append({"question_id": qid, "category": CATEGORY[section][0], "category_display": CATEGORY[section][1], "category_id": section,
                             "title": title, "description": "d", "gap": "g", "recommendation": "r", "severity": ara.UNIFIED[native],
                             "priority": priority[qid], "effort": "Medium", "phase": 1 if priority[qid] in ("P0", "P1") else 2,
                             "evidence": {"file": "src/app.py", "lines": "10-12"}, "ara_metadata": meta})
        else:
            evaluations.append({"question_id": qid, "category_id": section, "title": title, "status": "pass" if qid in passes else "na", "reason": "fixture"})
    natives = [f["ara_metadata"]["native_severity"] for f in findings]
    blockers, safety = natives.count("BLOCKER"), natives.count("RISK-SAFETY")
    tier, sub = ara.tier_for(blockers, safety)
    unified = [ara.UNIFIED[n] for n in natives]
    return {"repo_name": name,
            "metadata": {"analysis_type": "ara", "analysis_date": "2026-12-27", "td_version": "agentic-readiness-analysis", "repo_type": "application",
                         "agent_scope": "write-enabled", "service_archetype": "stateful-crud"},
            "classification": {"tier": tier, "sub_qualifier": sub, "blocker_count": blockers, "risk_safety_count": safety,
                               "risk_quality_count": natives.count("RISK-QUALITY"), "info_count": natives.count("INFO"),
                               "high_count": unified.count("High"), "medium_count": unified.count("Medium"), "low_count": unified.count("Low"),
                               "rule_matched": "fixture"},
            "counts": {"total": len(findings), "high": unified.count("High"), "medium": unified.count("Medium"), "low": unified.count("Low")},
            "findings": findings, "evaluations": evaluations,
            "remediation_roadmap": {"phases": [1, 2], "items": [{"phase": 1, "phase_name": "Blockers", "findings": [f["question_id"] for f in findings[:2]], "summary": "s"}]},
            "recommended_actions": [{"action": "a", "question_ids": [], "priority": "P0", "effort": "High", "rationale": "r"}]}


def write_bundle(folder, name, doc, secret=None):
    folder.mkdir(parents=True, exist_ok=True)
    text = json.dumps(doc, indent=2)
    if secret:
        doc = copy.deepcopy(doc)
        doc["findings"][0]["description"] = f"config.properties sets db.password={secret} on line 3"
        text = json.dumps(doc, indent=2)
    (folder / f"{name}-ara-report.json").write_text(text)
    (folder / f"{name}-ara-report.md").write_text(f"# {name}\n\n" + (f"`db.password={secret}`\n" if secret else ""))
    (folder / f"{name}-ara-report.html").write_text(f"<html><body><h1>{name}</h1></body></html>")
    (folder / f"{name}-ara-report.metadata.json").write_text(json.dumps({k: doc["metadata"][k] for k in ("analysis_type", "analysis_date", "td_version")}))


def account_fixture(run):
    """03-as-is-enriched and 04-review/findings.json with the checks the account evaluation reads."""
    root = run / "03-as-is-enriched"
    (root / "raw").mkdir(parents=True)
    acl = {"WebACL": {"Name": "edge", "Rules": [{"Name": "rate", "Statement": {"RateBasedStatement": {"Limit": 1000, "AggregateKeyType": "IP"}}}]}}
    (root / "raw/e0002.json").write_text(json.dumps(acl))
    calls = [{"id": "e0001", "service": "lambda", "operation": "list-functions", "status": "ok", "raw_path": None},
             {"id": "e0002", "service": "wafv2", "operation": "get-web-acl-for-resource", "status": "ok", "raw_path": "raw/e0002.json",
              "sha256": hashlib.sha256((root / "raw/e0002.json").read_bytes()).hexdigest()},
             {"id": "e0003", "service": "cloudtrail", "operation": "describe-trails", "status": "ok", "raw_path": None},
             {"id": "e0004", "service": "cloudwatch", "operation": "describe-alarms", "status": "ok", "raw_path": None}]
    common = {"schema_version": "1.0", "run_id": "fixture", "account_id": "111111111111", "regions": ["us-east-1"], "services": ["lambda"]}
    fn = {"id": "111111111111:us-east-1:lambda.function:orders", "type": "lambda.function", "native_id": "orders", "name": "orders",
          "account_id": "111111111111", "region": "us-east-1", "attributes": {"FunctionName": "orders", "TracingConfig": {"Mode": "Active"}},
          "evidence_ids": ["e0001"], "observations": {}}
    (root / "inventory.json").write_text(json.dumps(dict(common, collection_status="complete", resources=[fn], relationships=[])))
    (root / "collection-manifest.json").write_text(json.dumps(dict(common, status="complete", calls=calls, coverage={"ok": 4})))

    def check(i, rule, status, evidence):
        return {"id": f"f{i:04d}", "rule_id": rule, "pillar": "Security", "resource_id": None, "status": status, "severity": "MEDIUM",
                "weight": 2, "evidence_ids": evidence, "observation": f"{rule} {status}", "recommendation": "r", "source_urls": []}
    checks = [check(1, "CLOUDTRAIL_LOGGING", "PASS", ["e0003"]), check(2, "SEC_WAF", "PASS", ["e0002"]),
              check(3, "ALARM_COVERAGE", "WARN", ["e0004"]), check(4, "IAC_COVERAGE", "PASS", ["e0001"]),
              check(5, "SECRET_ROTATION", "UNKNOWN", []), check(6, "EBS_ENCRYPTION", "PASS", ["e0001"])]
    (run / "04-review").mkdir(parents=True)
    (run / "04-review/findings.json").write_text(json.dumps({"run_id": "fixture", "account_id": "111111111111", "checks": checks}))


def scope_args(run, *extra):
    return [str(SCOPE), "write", "--account", "111111111111", "--regions", "us-east-1", "--workload-name", "shop", "--type", "account",
            "--profile", "assessment", "--confirmed-by", "prompt", *extra, "--output", str(run / "scope.json")]


class UpstreamTests(unittest.TestCase):
    def test_vendored_definitions_match_the_pinned_commit(self):
        result = run_python(str(SYNC), "--check", capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        lock = json.loads((ROOT / "skills/aws-agentic-readiness/assets/upstream/lock.json").read_text())
        self.assertRegex(lock["commit"], r"^[0-9a-f]{40}$")
        self.assertEqual(len(ara.question_bank()), 43)
        for entry in lock["files"]:
            data = (ROOT / "skills/aws-agentic-readiness/assets/upstream" / entry["path"]).read_bytes()
            self.assertEqual(hashlib.sha256(data).hexdigest(), entry["sha256"], entry["path"])

    def test_sync_refuses_an_unexpected_layout(self):
        paths = [p for p in sync.expected_paths() if p.startswith("definitions/")]
        contents = {p: (ROOT / "skills/aws-agentic-readiness/assets/upstream" / sync.expected_paths()[p]).read_bytes() for p in paths}
        self.assertEqual(sync.layout_problems(set(paths), contents), [])
        extra = set(paths) | {"definitions/managed/agentic-readiness-analysis/references/05-new.md"}
        self.assertIn("unexpected upstream file", " ".join(sync.layout_problems(extra, contents)))
        fewer = set(paths) - {paths[1]}
        self.assertIn("missing upstream file", " ".join(sync.layout_problems(fewer, contents)))
        renamed = dict(contents)
        key = "definitions/managed/agentic-readiness-analysis/SKILL.md"
        renamed[key] = contents[key].replace(b"name: agentic-readiness-analysis", b"name: something-else")
        self.assertIn("frontmatter", " ".join(sync.layout_problems(set(paths), renamed)))

    def test_vendored_copy_is_flagged_when_edited(self):
        target = ROOT / "skills/aws-agentic-readiness/assets/upstream/agentic-readiness-analysis/references/01-scoring-model.md"
        original = target.read_bytes()
        try:
            target.write_bytes(original + b"\nlocal edit\n")
            self.assertIn("differs from the pinned upstream copy", " ".join(sync.check()))
        finally:
            target.write_bytes(original)
        self.assertEqual(sync.check(), [])


class SchemaTests(unittest.TestCase):
    def setUp(self):
        self.doc = ara_report("orders-api", {"API-Q4": "BLOCKER", "AUTH-Q1": "BLOCKER", "AUTH-Q6": "BLOCKER", "DATA-Q1": "RISK-SAFETY",
                                             "STATE-Q5": "RISK-SAFETY", "OBS-Q1": "RISK-QUALITY", "API-Q5": "INFO"}, passes={"OBS-Q2", "ENG-Q1"})

    def test_a_conforming_report_passes(self):
        errors, warnings = ara.check_report(self.doc, {"analysis_type": "ara", "analysis_date": "2026-12-27", "td_version": "agentic-readiness-analysis"})
        self.assertEqual(errors, [])
        self.assertEqual(self.doc["classification"]["tier"], "Not Agent-Integrable")
        doc = dict(self.doc, blocker_question_ids=["API-Q4"])  # clients add top-level keys; allowed and listed
        self.assertIn("blocker_question_ids", " ".join(ara.check_report(doc)[1]))

    def test_contract_violations_name_the_question_and_field(self):
        cases = []
        doc = copy.deepcopy(self.doc); del doc["findings"][0]["recommendation"]; cases.append((doc, "missing required field(s) recommendation"))
        doc = copy.deepcopy(self.doc); doc["classification"]["tier"] = "Pilot-Ready"; cases.append((doc, "does not follow from the counts"))
        doc = copy.deepcopy(self.doc); doc["evaluations"] = doc["evaluations"][1:]; cases.append((doc, "in neither findings[] nor evaluations[]"))
        doc = copy.deepcopy(self.doc); doc["evaluations"].append(dict(doc["evaluations"][0], question_id="API-Q4")); cases.append((doc, "API-Q4 appears 2 times"))
        doc = copy.deepcopy(self.doc); del next(f for f in doc["findings"] if f["question_id"] == "AUTH-Q6")["ara_metadata"]["agent_scope"]
        cases.append((doc, "conditional finding AUTH-Q6 is missing ara_metadata.agent_scope"))
        doc = copy.deepcopy(self.doc); next(f for f in doc["findings"] if f["question_id"] == "DATA-Q1")["ara_metadata"].pop("data_q1_subchecks")
        cases.append((doc, "DATA-Q1 needs ara_metadata.data_q1_subchecks"))
        doc = copy.deepcopy(self.doc); doc["findings"][0]["severity"] = "Low"; cases.append((doc, "does not map from BLOCKER"))
        doc = copy.deepcopy(self.doc); doc["findings"][0]["evidence"] = {"file": ".", "lines": None}; cases.append((doc, "not the repository root"))
        doc = copy.deepcopy(self.doc); doc["counts"]["total"] = 99; cases.append((doc, "counts.total"))
        doc = copy.deepcopy(self.doc); doc["metadata"]["analysis_type"] = "mod"; cases.append((doc, "analysis_type must be 'ara'"))
        for broken, expected in cases:
            errors, _ = ara.check_report(broken)
            self.assertIn(expected, " ".join(errors), expected)
        errors, _ = ara.check_report(self.doc, {"analysis_type": "ara", "analysis_date": "2026-12-01", "td_version": "agentic-readiness-analysis"})
        self.assertIn("sidecar analysis_date", " ".join(errors))

    def test_html_must_be_self_contained(self):
        self.assertEqual(ara.check_html("<html><a href='https://aws.amazon.com'>x</a></html>"), [])
        self.assertTrue(ara.check_html('<script src="https://cdn.example/x.js"></script>'))
        self.assertTrue(ara.check_html('<link rel="stylesheet" href="https://cdn.example/x.css">'))

    def test_compare_lists_tier_blocker_and_question_differences(self):
        other = ara_report("orders-api", {"API-Q4": "BLOCKER", "AUTH-Q1": "BLOCKER", "AUTH-Q6": "BLOCKER", "DATA-Q1": "BLOCKER",
                                          "STATE-Q5": "RISK-SAFETY", "OBS-Q1": "RISK-QUALITY"}, passes={"OBS-Q2", "ENG-Q1", "API-Q5"})
        result = ara.compare(other, self.doc)
        self.assertTrue(result["tier"]["match"])
        self.assertEqual(result["blockers"]["only_reference"], ["DATA-Q1"])
        self.assertEqual({d["question_id"] for d in result["differences"]}, {"DATA-Q1", "API-Q5"})
        self.assertIn("| DATA-Q1 | BLOCKER | RISK-SAFETY |", ara.compare_markdown(result))


class RedactionTests(unittest.TestCase):
    def test_secret_values_are_masked_and_locations_kept(self):
        counts = ara.Counter()
        akid = "AKIA" + "ABCDEFGHIJKLMNOP"  # built at run time: a synthetic key, not a credential
        text = ("spring.datasource.password=hunter2-prod at application.properties:7; ${DB_PASSWORD:prod_password}; "
                f"key {akid}; jdbc:mysql://app:s3cr3t@db:3306/x; Authorization: Bearer abcdefghijklmnopqrstuvwxyz012345; "
                "the password field is excluded from UserDto; password=${DB_PASSWORD}")
        out = ara.redact_text(text, counts)
        for secret in ("hunter2-prod", "prod_password", akid, "s3cr3t", "abcdefghijklmnopqrstuvwxyz012345"):
            self.assertNotIn(secret, out)
        self.assertIn("application.properties:7", out)
        self.assertIn("the password field is excluded from UserDto", out)  # prose without a value stays
        self.assertIn("password=${DB_PASSWORD}", out)  # a placeholder is not a secret
        self.assertEqual(ara.leftover_secrets(out), [])
        self.assertTrue(ara.leftover_secrets(text))


class StageTests(unittest.TestCase):
    def build(self, root, repos=("orders-api", "infra"), consent=True):
        run = root / "artifacts/shop/20261227T000000Z"
        run.mkdir(parents=True)
        checkouts = []
        for name in repos:
            (root / "src" / name).mkdir(parents=True)
            checkouts += ["--ara-repo", str(root / "src" / name)]
        if repos:
            refused = run_python(*scope_args(run, *checkouts), capture_output=True, text=True)
            self.assertEqual(refused.returncode, 1)
            self.assertIn("consented must be true", refused.stderr)
        written = run_python(*scope_args(run, "--ara", *checkouts, *(["--ara-consented"] if consent else [])), capture_output=True, text=True)
        self.assertEqual(written.returncode, 0, written.stderr)
        account_fixture(run)
        return run

    def test_account_only_run_answers_what_the_account_can_and_names_the_rest(self):
        with tempfile.TemporaryDirectory() as temporary:
            run = self.build(Path(temporary), repos=(), consent=False)
            self.assertEqual(run_python(str(ARA), "plan", "--run-dir", str(run), capture_output=True, text=True).returncode, 0)
            done = run_python(str(ARA), "finish", "--run-dir", str(run), capture_output=True, text=True)
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            summary = json.loads((run / "04-agentic-readiness/agentic-readiness.json").read_text())
            rows = {r["question_id"]: r for r in summary["questions"]}
            self.assertEqual(rows["AUTH-Q6"]["outcome"], "pass")  # CloudTrail logging passes, nothing else judged
            self.assertEqual(rows["STATE-Q5"]["outcome"], "pass")  # web ACL with a rate-based rule
            self.assertIn("e0002", rows["STATE-Q5"]["account"]["evidence_ids"])
            self.assertEqual(rows["OBS-Q1"]["outcome"], "pass")  # Lambda tracing Active
            self.assertEqual(rows["OBS-Q2"]["outcome"], "finding")  # alarm coverage warns
            self.assertEqual(rows["API-Q4"]["outcome"], "needs_repository")
            w = summary["workload"]
            self.assertTrue(w["lower_bound"])
            self.assertIn("API-Q4", w["coverage"]["needs_repository"])
            self.assertEqual(w["agent_scope"], "read-only")  # no repository, no scope given: the definition's default
            report = Path(run / w["reports"]["json"])
            doc = json.loads(report.read_text())
            errors, _ = ara.check_report(doc)
            self.assertEqual(errors, [])
            f = next(x for x in doc["findings"] if x["question_id"] == "OBS-Q2")
            self.assertEqual(f["ara_metadata"]["native_severity"], "RISK-QUALITY")
            self.assertEqual(f["evidence"]["evidence_ids"], ["e0004"])
            self.assertEqual(f["ara_metadata"]["evidence_sources"][0]["evidence_level"], "configuration")
            self.assertEqual(next(e for e in doc["evaluations"] if e["question_id"] == "API-Q4")["status"], "not_evaluated_source")
            self.assertIn("repository is needed", (report.parent / f"{w['name']}-ara-report.html").read_text())
            # The extension status is only accepted in an account-mode report.
            plain = copy.deepcopy(doc); plain["metadata"]["evidence_mode"] = None
            self.assertIn("status must be one of", " ".join(ara.check_report(plain)[0]))
            fetch = run_python(str(FETCH), "--run-dir", str(run), "--profile", "assessment", capture_output=True, text=True)
            self.assertEqual(fetch.returncode, 1)
            self.assertIn("did not agree to source reading", fetch.stderr)

    def test_repositories_and_account_combine_and_feed_the_report(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            run = self.build(root)
            planned = run_python(str(ARA), "plan", "--run-dir", str(run), capture_output=True, text=True)
            self.assertEqual(planned.returncode, 0, planned.stderr)
            plan = json.loads((run / "04-agentic-readiness/plan.json").read_text())
            self.assertEqual([r["name"] for r in plan["repositories"]], ["orders-api", "infra"])
            self.assertEqual(plan["workload_report"]["name"], "shop")
            self.assertIn('context: "Repository of the AWS workload shop', plan["repositories"][0]["additional_plan_context"])
            orders = ara_report("orders-api", {"API-Q4": "BLOCKER", "AUTH-Q1": "BLOCKER", "AUTH-Q6": "BLOCKER", "STATE-Q5": "RISK-SAFETY",
                                               "OBS-Q1": "RISK-QUALITY"}, passes={"OBS-Q2", "ENG-Q1"})
            infra = ara_report("infra", {"ENG-Q2": "RISK-QUALITY", "ENG-Q5": "RISK-QUALITY"}, passes={"ENG-Q1"})
            write_bundle(Path(plan["repositories"][0]["output_dir"]), "orders-api", orders, secret="hunter2-prod")
            write_bundle(Path(plan["repositories"][1]["output_dir"]), "infra", infra)
            failed = run_python(str(ARA), "finish", "--run-dir", str(run), capture_output=True, text=True)
            self.assertEqual(failed.returncode, 1)
            self.assertIn("missing artifact shop-repositories-portfolio-ara-report.json", failed.stdout)
            portfolio = Path(plan["portfolio"]["output_dir"])
            portfolio.mkdir(parents=True)
            pdoc = {k: {} for k in ara.PORTFOLIO_TOP_LEVEL}
            pdoc.update(analysis_type="portfolio-ara", repositories=[{"repo_name": "orders-api"}, {"repo_name": "infra"}],
                        cross_cutting_findings=[{"question_id": "ENG-Q2"}], findings=[], recommended_actions=[], portfolio_level_findings=[])
            name = plan["portfolio"]["portfolio_name"]
            (portfolio / f"{name}-portfolio-ara-report.json").write_text(json.dumps(pdoc))
            (portfolio / f"{name}-portfolio-ara-report.md").write_text("# shop\n")
            (portfolio / f"{name}-portfolio-ara-report.html").write_text("<html></html>")
            (portfolio / f"{name}-portfolio-ara-report.metadata.json").write_text(json.dumps(
                {"analysis_type": "portfolio-ara", "analysis_date": "2026-12-27", "td_version": "portfolio-agentic-readiness", "portfolio_name_source": "supplied"}))
            done = run_python(str(ARA), "finish", "--run-dir", str(run), capture_output=True, text=True)
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            stage = run / "04-agentic-readiness"
            for path in stage.rglob("*-ara-report.*"):
                self.assertNotIn("hunter2-prod", path.read_text(), path.name)
            self.assertGreaterEqual(json.loads((stage / "redactions.json").read_text())["total"], 2)
            summary = json.loads((stage / "agentic-readiness.json").read_text())
            rows = {r["question_id"]: r for r in summary["questions"]}
            self.assertEqual((rows["AUTH-Q6"]["outcome"], rows["AUTH-Q6"]["native_severity"]), ("finding", "BLOCKER"))  # the code gap stands
            self.assertEqual(rows["STATE-Q5"]["outcome"], "pass")  # rate limit at the edge is enough
            self.assertTrue(rows["STATE-Q5"]["resolved_by_account"])
            self.assertEqual(rows["OBS-Q2"]["outcome"], "finding")  # declared in code, alarm coverage warns in the account
            self.assertEqual(rows["ENG-Q1"]["outcome"], "pass")
            self.assertEqual(rows["API-Q4"]["outcome"], "finding")  # source only, from the repository
            # Encryption lives in the account: a repository without that IaC reports a gap, the account shows it on.
            self.assertEqual(rows["ENG-Q5"]["outcome"], "pass")
            self.assertTrue(rows["ENG-Q5"]["resolved_by_account"])
            self.assertIn("ENG-Q5", summary["resolved_by_account"])
            w = summary["workload"]
            self.assertEqual(w["agent_scope"], "write-enabled")  # inferred from the repositories
            self.assertEqual([b["question_id"] for b in w["blockers"]], ["API-Q4", "AUTH-Q1", "AUTH-Q6"])
            self.assertEqual(w["tier"], "Not Agent-Integrable")
            doc = json.loads((run / w["reports"]["json"]).read_text())
            self.assertEqual(ara.check_report(doc)[0], [])
            auth6 = next(f for f in doc["findings"] if f["question_id"] == "AUTH-Q6")
            self.assertEqual(auth6["evidence"]["file"], "orders-api/src/app.py")
            self.assertEqual({s["source"] for s in auth6["ara_metadata"]["evidence_sources"]}, {"account", "repository:orders-api", "repository:infra"})
            self.assertEqual(json.loads((Path(plan["repositories"][0]["output_dir"]) / "orders-api-ara-report.json").read_text())["classification"]["tier"],
                             "Not Agent-Integrable", "the repository verdict is never changed")
            self.report(run)

    def report(self, run):
        """The unified report adds an agent-readiness page with the tier, coverage, BLOCKERs, evidence per question and links."""
        from test_workflow import fixture
        fixture(run / "03-as-is")
        review = run_python(str(REVIEW), "--as-is", str(run / "03-as-is"), "--output", str(run / "04-review-base"), capture_output=True, text=True)
        self.assertEqual(review.returncode, 0, review.stderr)
        base = json.loads((run / "04-review-base/findings.json").read_text())
        corr = json.loads((run / "04-review/findings.json").read_text())
        base["checks"] += [dict(c, id=f"f{9000 + i}") for i, c in enumerate(corr["checks"])]
        (run / "04-review/findings.json").write_text(json.dumps(base))
        for name in ("scorecard.json", "software.json"):
            if (run / "04-review-base" / name).is_file():
                (run / "04-review" / name).write_text((run / "04-review-base" / name).read_text())
        import shutil
        shutil.rmtree(run / "03-as-is-enriched")
        stage = run / "04-agentic-readiness/agentic-readiness.json"
        doc = json.loads(stage.read_text())
        doc["run_id"] = base["run_id"]
        stage.write_text(json.dumps(doc))
        rec = run_python(str(RECOMMEND), "--inventory", str(run / "03-as-is/inventory.json"), "--findings", str(run / "04-review/findings.json"),
                         "--workload", "shop", "--output", str(run / "05-modernization"), capture_output=True, text=True)
        self.assertEqual(rec.returncode, 0, rec.stderr)
        out = run_python(str(REPORT), "--run-dir", str(run), "--workload", "shop", capture_output=True, text=True)
        self.assertEqual(out.returncode, 0, out.stderr)
        html = (run / "06-assessment/assessment.html").read_text()
        self.assertEqual(re.findall(r'<section class="page" id="([^"]+)"', html), ["p-summary", "p-asis", "p-pillars", "p-modern", "p-agents", "p-appendix"])
        self.assertIn("5 · </span>Agent readiness", html)
        self.assertIn("Not Agent-Integrable", html)
        self.assertIn("resolved by account", html)
        self.assertIn("Evidence per question", html)
        for href in re.findall(r'href="(\.\./04-agentic-readiness/[^"]+)"', html):
            self.assertTrue((run / "06-assessment" / href).resolve().is_file(), href)
        self.assertIn('href="#ev-e0002"', html)
        ids = set(re.findall(r'\bid="([^"]+)"', html))
        self.assertEqual([h for h in re.findall(r'href="#([^"]+)"', html) if h not in ids], [], "every same-page link has a target")
        md = (run / "06-assessment/assessment.md").read_text()
        self.assertIn("## 5. Agent readiness", md)
        summary = json.loads((run / "06-assessment/assessment-summary.json").read_text())
        self.assertIn("p-agents", summary["sections"])
        self.assertEqual(summary["agentic_readiness"]["blockers"], ["API-Q4", "AUTH-Q1", "AUTH-Q6"])
        stage.unlink()
        pending = run_python(str(REPORT), "--run-dir", str(run), "--workload", "shop", "--output", str(run / "06-pending"), capture_output=True, text=True)
        self.assertEqual(pending.returncode, 0, pending.stderr)
        self.assertIn("has not finished", (run / "06-pending/assessment.html").read_text())
        self.assertEqual(json.loads((run / "06-pending/assessment-summary.json").read_text())["agentic_readiness"], "pending")

    def test_api_gateway_reads_are_planned_for_in_scope_apis(self):
        import argparse
        from unittest.mock import patch
        sup = load("supplement_for_ara", ROOT / "skills/aws-as-is-analysis/scripts/supplement.py")
        acct, region = "111111111111", "us-east-1"
        rest = {"id": f"{acct}:{region}:apigateway.rest-api:abc123", "type": "apigateway.rest-api", "native_id": "abc123", "name": "orders",
                "account_id": acct, "region": region, "attributes": {"id": "abc123"}, "observations": {}, "evidence_ids": ["e0001"]}
        http = dict(rest, id=f"{acct}:{region}:apigatewayv2.api:h1", type="apigatewayv2.api", native_id="h1", name="web")
        inventory = {"account_id": acct, "regions": [region], "run_id": "fixture", "resources": [rest, http]}
        commands = []

        def fake(command, **kwargs):
            commands.append(command)
            body = {"items": [{"id": "p1", "name": "agents", "apiStages": [{"apiId": "abc123", "stage": "prod"}], "throttle": {"rateLimit": 10},
                               "description": "dropped by the transform"}]} if "get-usage-plans" in command else {}
            return SimpleNamespace(returncode=0, stdout=json.dumps(body), stderr="")
        with tempfile.TemporaryDirectory() as temporary:
            args = argparse.Namespace(profile="p", output=Path(temporary), max_calls=50, max_workers=1, max_stacks=5, max_instances=5, source_files=0,
                                      timeout=10, max_findings=10, max_scan_targets=5, kubernetes=None, scope=Path(temporary) / "scope.json")
            with patch.object(sup.shutil, "which", return_value="/fake/aws"), patch.object(sup.subprocess, "run", side_effect=fake):
                job = sup.Supplement(args, inventory, {}, {"account_id": acct, "workload": {"type": "account"}})
                job.enrich([], {"resources": [{"id": rest["id"]}, {"id": http["id"]}]}, {})
            ops = {tuple(c[1:3]) for c in commands}
            for op in (("apigateway", "get-stages"), ("apigateway", "get-authorizers"), ("apigateway", "get-usage-plans"),
                       ("apigatewayv2", "get-stages"), ("apigatewayv2", "get-authorizers")):
                self.assertIn(op, ops)
            plan = next(r for r in job.records if r["operation"] == "get-usage-plans")
            body = json.loads((Path(temporary) / plan["raw_path"]).read_text())
            self.assertEqual(set(body["items"][0]), {"id", "name", "apiStages", "throttle", "quota"})

    def test_api_gateway_and_eks_facts_answer_edge_and_tracing_questions(self):
        with tempfile.TemporaryDirectory() as temporary:
            run = self.build(Path(temporary), repos=(), consent=False)
            root = run / "03-as-is-enriched"
            inv = json.loads((root / "inventory.json").read_text())
            man = json.loads((root / "collection-manifest.json").read_text())
            api = {"id": "111111111111:us-east-1:apigateway.rest-api:abc123", "type": "apigateway.rest-api", "native_id": "abc123", "name": "orders",
                   "account_id": "111111111111", "region": "us-east-1", "attributes": {}, "observations": {}, "evidence_ids": ["e0001"]}
            eks = dict(api, id="111111111111:us-east-1:eks.cluster:shop", type="eks.cluster", native_id="shop", name="shop")
            inv["resources"] += [api, eks]
            raws = {"s0001": ("apigateway", "get-stages", [api["id"]], {"item": [{"stageName": "prod", "tracingEnabled": True,
                                                                                 "methodSettings": {"*/*": {"throttlingRateLimit": 50.0, "throttlingBurstLimit": 100}}}]}),
                    "s0002": ("apigateway", "get-authorizers", [api["id"]], {"items": [{"id": "a1", "type": "COGNITO_USER_POOLS"}]}),
                    "s0003": ("eks", "describe-addon", [eks["id"]], {"addon": {"addonName": "adot"}})}
            for cid, (service, op, ids, body) in raws.items():
                (root / f"raw/{cid}.json").write_text(json.dumps(body))
                man["calls"].append({"id": cid, "service": service, "operation": op, "status": "ok", "raw_path": f"raw/{cid}.json", "resource_ids": ids})
            (root / "inventory.json").write_text(json.dumps(inv))
            (root / "collection-manifest.json").write_text(json.dumps(man))
            acc = ara.Account(run)
            rate = ara.signal("rate_limit_edge", acc)
            self.assertIn(("PASS", "s0001"), [(x["status"], x["evidence_ids"][0]) for x in rate])
            self.assertIn("rate 50.0/s, burst 100", " ".join(x["observation"] for x in rate))
            auth = ara.signal("edge_authentication", acc)
            self.assertIn("COGNITO_USER_POOLS", " ".join(x["observation"] for x in auth if x["status"] == "PASS"))
            tracing = [(x["status"], x["evidence_ids"][0]) for x in ara.signal("tracing", acc)]
            self.assertIn(("PASS", "s0001"), tracing)  # stage X-Ray tracing
            self.assertIn(("PASS", "s0003"), tracing)  # ADOT add-on
            plan = run_python(str(ARA), "plan", "--run-dir", str(run), capture_output=True, text=True)
            self.assertEqual(plan.returncode, 0, plan.stderr)
            done = run_python(str(ARA), "finish", "--run-dir", str(run), capture_output=True, text=True)
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            rows = {r["question_id"]: r for r in json.loads((run / "04-agentic-readiness/agentic-readiness.json").read_text())["questions"]}
            self.assertEqual(rows["AUTH-Q1"]["outcome"], "pass")  # an authorizer at the edge answers it without source
            self.assertEqual(rows["API-Q8"]["outcome"], "pass")  # stage throttling documents the limit

    def test_account_questions_cover_the_question_bank_and_name_real_rules(self):
        spec = json.loads((ROOT / "skills/aws-agentic-readiness/assets/account-questions.json").read_text())["questions"]
        self.assertEqual(set(spec), set(ara.question_bank()))
        source = "\n".join(p.read_text() for p in (ROOT / "skills/aws-architecture-review/scripts").glob("*.py"))
        for qid, s in spec.items():
            self.assertIn(s["basis"], ("account", "account+source", "source"), qid)
            for rule in s.get("rules") or []:
                self.assertRegex(source, rf'"{rule}"', f"{qid}: {rule} is not a review rule")

    def test_status_lists_the_stage_only_when_the_scope_turned_it_on(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            run = self.build(root, repos=("orders-api",))
            status = json.loads(run_python(str(MODA), "status", "--run-dir", str(run), "--json", capture_output=True, text=True).stdout)
            stages = [s["stage"] for s in status["latest"]["stages"]]
            self.assertEqual(stages[4], "4a aws-agentic-readiness")
            plain = root / "artifacts/shop/20261228T000000Z"
            plain.mkdir(parents=True)
            self.assertEqual(run_python(*scope_args(plain), capture_output=True, text=True).returncode, 0)
            status = json.loads(run_python(str(MODA), "status", "--run-dir", str(plain), "--json", capture_output=True, text=True).stdout)
            self.assertNotIn("4a aws-agentic-readiness", [s["stage"] for s in status["latest"]["stages"]])
            plan = run_python(str(ARA), "plan", "--run-dir", str(plain), capture_output=True, text=True)
            self.assertNotEqual(plan.returncode, 0)
            self.assertIn("start option `ara", plan.stderr)

    def test_preflight_needs_the_optional_skill_only_with_ara(self):
        with tempfile.TemporaryDirectory() as temporary:
            skills = Path(temporary)
            for name in ("aws-cli-setup", "aws-mcp-setup", "aws-as-is-analysis", "aws-architecture-review", "aws-modernization-pathway"):
                (skills / name).mkdir()
                (skills / name / "SKILL.md").write_text("---\nname: x\n---\n")
            with_ara = run_python(str(MODA), "preflight", "--skills-dir", str(skills), "--option", "ara", "--json", capture_output=True, text=True)
            self.assertEqual(with_ara.returncode, 4)
            self.assertEqual(json.loads(with_ara.stdout)["missing"], ["aws-agentic-readiness"])
            without = run_python(str(MODA), "preflight", "--skills-dir", str(skills), "--project-root", str(skills), "--json", capture_output=True, text=True)
            self.assertEqual(json.loads(without.stdout)["missing"], [])

    def test_scope_rejects_a_relative_path_and_duplicate_names(self):
        scope = load("scope_under_test", SCOPE)
        base = {"enabled": True, "consented": True, "repositories": [{"name": "a", "path": "relative/a"}]}
        self.assertIn("path must be absolute", " ".join(scope.agentic_readiness_problems(base)))
        dup = dict(base, repositories=[{"name": "a", "path": "/x/a"}, {"name": "a", "path": "/y/a"}])
        self.assertIn("must be unique", " ".join(scope.agentic_readiness_problems(dup)))
        typed = scope.ara_repositories(["/srv/Orders API=library", "/srv/infra"])
        self.assertEqual([(r["name"], r.get("repo_type")) for r in typed], [("orders-api", "library"), ("infra", None)])


if __name__ == "__main__":
    unittest.main()
