"""Published AWS CLI advisories: matched by version and platform, shown as warnings by doctor and stage 1, never a stop."""
import argparse
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from harness import completed

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "skills/aws-mcp-setup/scripts"))  # doctor.py imports setup_toolkit beside it
ASSET = ROOT / "skills/aws-cli-setup/assets/aws-cli-advisories.json"


def load(name, relative):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


advisories = load("cli_advisories_under_test", "skills/aws-cli-setup/scripts/cli_advisories.py")
access = load("access_advisories", "skills/aws-cli-setup/scripts/verify_access.py")
hook = load("hook_advisories", "skills/moda-skill/scripts/hook.py")

WINDOWS = "aws-cli/{} Python/3.13.7 Windows/11 exe/AMD64"
MACOS = "aws-cli/{} Python/3.13.7 Darwin/25.0.0 exe/arm64"
LINUX = "aws-cli/{} Python/3.13.7 Linux/6.8.0-1021-aws exe/x86_64.amzn.2023 prompt/off"


class Matching(unittest.TestCase):
    def ids(self, line):
        return [item["id"] for item in advisories.check(line)]

    def test_windows_versions_in_the_range_are_matched(self):
        for version in ("2.36.0", "2.37.4", "2.39.0"):
            with self.subTest(version=version):
                self.assertEqual(self.ids(WINDOWS.format(version)), ["CVE-2026-151629"])

    def test_versions_outside_the_range_are_not(self):
        for version in ("2.35.9", "2.39.1", "2.40.0", "2.100.0"):
            with self.subTest(version=version):
                self.assertEqual(self.ids(WINDOWS.format(version)), [])

    def test_other_platforms_are_not_matched(self):
        for line in (MACOS.format("2.37.0"), LINUX.format("2.38.2")):
            with self.subTest(line=line):
                self.assertEqual(self.ids(line), [])

    def test_a_line_without_a_version_or_platform_matches_nothing(self):
        self.assertEqual(self.ids(""), [])
        self.assertEqual(self.ids("aws: command not found"), [])
        self.assertEqual(self.ids("aws-cli/2.37.0"), [], "a platform-limited advisory needs the platform token")

    def test_the_warning_names_the_id_the_fix_and_what_it_means_for_the_run(self):
        text = advisories.warning(advisories.check(WINDOWS.format("2.39.0"))[0], "2.39.0")
        for needle in ("CVE-2026-151629", "2.39.1", "aws update", "https://"):
            self.assertIn(needle, text)


class Asset(unittest.TestCase):
    def test_every_advisory_is_complete(self):
        data = json.loads(ASSET.read_text(encoding="utf-8"))
        self.assertEqual(data["schema_version"], "1.0")
        self.assertTrue(data["advisories"])
        for item in data["advisories"]:
            with self.subTest(advisory=item.get("id")):
                self.assertRegex(item["id"], r"^(CVE-\d{4}-\d+|GHSA-[\w-]+)$")
                self.assertIn(item["severity"], {"low", "medium", "high", "critical"})
                for platform in item["platforms"]:
                    self.assertIn(platform, {"Windows", "Darwin", "Linux"})
                span = item["affected"]
                self.assertLess(advisories.version_tuple(span["from"]), advisories.version_tuple(span["before"]))
                self.assertEqual(item["fixed"], span["before"], "the fixed version is the end of the range")
                self.assertTrue(item["summary"] and item["toolkit_note"])
                self.assertTrue(all(ref.startswith("https://") for ref in item["references"]))


class Doctor(unittest.TestCase):
    def run_doctor(self, aws_line):
        doctor = load("doctor_advisories", "skills/aws-mcp-setup/scripts/doctor.py")
        probes = {name: (lambda line=line: completed(0, line + "\n")) for name, line in
                  {"aws": aws_line, "git": "git version 2.47.0", "node": "v22.11.0", "d2": "v0.7.1"}.items()}
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "doctor.json"
            with patch.object(doctor.shutil, "which", side_effect=lambda name: f"/usr/bin/{name}"), \
                    patch.dict(doctor.VERSION_PROBES, probes), patch("builtins.print"):
                doctor.main(["--targets", "kiro", "--scope", "project", "--project-root", tmp, "--output", str(out)])
            return json.loads(out.read_text(encoding="utf-8"))

    def test_an_affected_cli_is_a_warning_and_not_a_missing_prerequisite(self):
        data = self.run_doctor(WINDOWS.format("2.39.0"))
        self.assertEqual(data["binaries"]["aws"]["status"], "available")
        self.assertEqual(data["binaries"]["aws"]["advisories"], ["CVE-2026-151629"])
        self.assertEqual(len(data["warnings"]), 1)
        self.assertIn("CVE-2026-151629", data["warnings"][0])
        self.assertFalse(any("aws" in action and "CVE" in action for action in data["next_actions"]),
                         "an advisory is never a next action the agent fixes")

    def test_a_fixed_cli_gives_no_warning(self):
        data = self.run_doctor(WINDOWS.format("2.39.1"))
        self.assertEqual(data["warnings"], [])
        self.assertNotIn("advisories", data["binaries"]["aws"])


class Stage1(unittest.TestCase):
    def verify(self, aws_line):
        identity = json.dumps({"Account": "111122223333", "Arn": "arn:aws:sts::111122223333:assumed-role/ReadOnly/me"})
        calls = iter([completed(0, aws_line + "\n"), completed(0, identity)])
        args = argparse.Namespace(profile="assessment", environment=False, region="us-east-1", expected_account="111122223333")
        with patch.object(access.shutil, "which", return_value="/usr/bin/aws"), \
                patch.object(access.subprocess, "run", side_effect=lambda *a, **k: next(calls)), \
                patch.object(access, "write_capability", return_value={"principal_type": "assumed_role", "write_capability": {"status": "no"}}):
            return access.verify(args)

    def test_an_affected_cli_is_recorded_and_the_check_still_passes(self):
        result = self.verify(WINDOWS.format("2.37.0"))
        self.assertEqual(result["status"], "verified")
        self.assertEqual(result["cli_advisories"], ["CVE-2026-151629"])
        self.assertIn("2.39.1", result["cli_warnings"][0])

    def test_an_unaffected_cli_records_none(self):
        result = self.verify(MACOS.format("2.37.0"))
        self.assertEqual(result["status"], "verified")
        self.assertEqual(result["cli_advisories"], [])
        self.assertEqual(result["cli_warnings"], [])

    def test_the_skill_says_to_tell_the_person_and_continue(self):
        text = (ROOT / "skills/aws-cli-setup/SKILL.md").read_text(encoding="utf-8")
        self.assertIn("cli_warnings", text)
        self.assertRegex(text, r"never a reason to stop")
        self.assertIn("do not upgrade the AWS CLI yourself", text)


class Guard(unittest.TestCase):
    def test_aws_update_is_refused_with_or_without_options(self):
        for command in ("aws update", "aws --profile assessment update", "aws update --region us-east-1",
                        '"/c/Program Files/Amazon/AWSCLIV2/aws.exe" update'):
            with self.subTest(command=command):
                reasons = [hook.judge(*call) for tokens in hook.segments(command) for call in [hook.aws_call(tokens)] if call]
                self.assertTrue(any(r and "AWS CLI installation" in r for r in reasons), (command, reasons))

    def test_reads_and_version_stay_allowed(self):
        for command in ("aws --version", "aws ec2 describe-vpcs --region us-east-1", "aws help"):
            with self.subTest(command=command):
                reasons = [hook.judge(*call) for tokens in hook.segments(command) for call in [hook.aws_call(tokens)] if call]
                self.assertEqual([r for r in reasons if r], [])


if __name__ == "__main__":
    unittest.main()
