"""Credential pinning inside a run: the helpers that call AWS use only the identity stage 1 verified, whether or not the
client runs the guard hook. All identities are synthetic."""
import json
import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import patch

from harness import run_python
from test_workflow import ROOT, load

identity = load("run_identity", "skills/aws-cli-setup/scripts/run_identity.py")
RUN_ACCOUNT, OTHER_ACCOUNT = "111111111111", "222222222222"


def make_run(root, auth):
    run = root.resolve() / "artifacts/w/20261201T000000Z"
    (run / "01-setup").mkdir(parents=True)
    (run / "01-setup/access-check.json").write_text(json.dumps({"account_id": RUN_ACCOUNT, "write_capability": {"status": "no"}}))
    (run / "scope.json").write_text(json.dumps({"account_id": RUN_ACCOUNT, "auth": auth, "regions": ["us-east-1"]}))
    (run / "05-modernization").mkdir()
    return run


def fake_aws(folder, account):
    """An `aws` on PATH that answers sts get-caller-identity with `account` and fails anything else."""
    path = folder / "aws"
    path.write_text("#!/bin/sh\nif [ \"$1\" = sts ]; then echo '{\"Account\": \"%s\"}'; exit 0; fi\necho 'unexpected call' >&2; exit 9\n" % account)
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return folder


class RunIdentity(unittest.TestCase):
    def test_environment_run_refuses_a_profile_and_a_profile_variable(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = make_run(Path(tmp), {"mode": "environment"})
            bin_dir = fake_aws(Path(tmp), RUN_ACCOUNT)
            with patch.dict(os.environ, {"PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"}):
                os.environ.pop("AWS_PROFILE", None); os.environ.pop("AWS_DEFAULT_PROFILE", None)
                self.assertEqual(identity.pin(run / "05-modernization/list-prices.json", None), run)
                self.assertEqual(identity.pin(run / "05-modernization/list-prices.json", ""), run, "an empty --profile is no profile")
                with self.assertRaisesRegex(ValueError, "--profile dev-other would use another identity"):
                    identity.pin(run / "05-modernization/list-prices.json", "dev-other")
                # A client's own AWS_PROFILE (Claude Code on Amazon Bedrock) is fine while the identity is the run's.
                with patch.dict(os.environ, {"AWS_PROFILE": "bedrock-models"}):
                    self.assertEqual(identity.pin(run / "05-modernization", None), run)
            other = Path(tmp) / "other"; other.mkdir()
            with patch.dict(os.environ, {"PATH": f"{fake_aws(other, OTHER_ACCOUNT)}{os.pathsep}{os.environ['PATH']}", "AWS_PROFILE": "dev-other"}):
                with self.assertRaisesRegex(ValueError, f"belong to account {OTHER_ACCOUNT}"):
                    identity.pin(run / "05-modernization", None)

    def test_profile_run_refuses_another_profile_and_another_account(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = make_run(Path(tmp), {"mode": "profile", "profile": "assessment"})
            with patch.dict(os.environ, {"PATH": f"{fake_aws(Path(tmp), RUN_ACCOUNT)}{os.pathsep}{os.environ['PATH']}"}):
                self.assertEqual(identity.pin(run / "03-as-is", "assessment"), run)
                with self.assertRaisesRegex(ValueError, "this command uses --profile dev-other"):
                    identity.pin(run / "03-as-is", "dev-other")
                with self.assertRaisesRegex(ValueError, "this command uses no --profile"):
                    identity.pin(run / "03-as-is", None)
            other = Path(tmp) / "other"; other.mkdir()
            with patch.dict(os.environ, {"PATH": f"{fake_aws(other, OTHER_ACCOUNT)}{os.pathsep}{os.environ['PATH']}"}):
                with self.assertRaisesRegex(ValueError, f"belong to account {OTHER_ACCOUNT}, not the run's account {RUN_ACCOUNT}"):
                    identity.pin(run / "03-as-is", "assessment")

    def test_outside_a_run_nothing_is_checked(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(identity.pin(Path(tmp) / "prices.json", "any-profile"))

    def test_the_price_helper_stops_before_calling_aws(self):
        """Field case: a reviewer in a run on environment credentials passed another account's profile to list_price.py."""
        with tempfile.TemporaryDirectory() as tmp:
            run = make_run(Path(tmp), {"mode": "environment"})
            env = dict(os.environ, PATH=f"{fake_aws(Path(tmp), RUN_ACCOUNT)}{os.pathsep}{os.environ['PATH']}")
            env.pop("AWS_PROFILE", None)
            r = run_python(str(ROOT / "skills/aws-modernization-pathway/scripts/list_price.py"), "--profile", "dev-other",
                           "--output", str(run / "05-modernization/list-prices.json"), "eks", "--support", "standard", "--label", "x",
                           capture_output=True, text=True, env=env)
            self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
            self.assertIn("would use another identity", r.stderr)
            self.assertNotIn("unexpected call", r.stderr, "no pricing call was made")
            self.assertFalse((run / "05-modernization/list-prices.json").exists())

    def test_collection_helpers_pin_the_identity_too(self):
        collect = load("collect_for_identity", "skills/aws-as-is-analysis/scripts/collect.py")
        with tempfile.TemporaryDirectory() as tmp:
            run = make_run(Path(tmp), {"mode": "environment"})
            with patch.dict(os.environ, {"PATH": f"{fake_aws(Path(tmp), RUN_ACCOUNT)}{os.pathsep}{os.environ['PATH']}"}):
                os.environ.pop("AWS_PROFILE", None)
                self.assertIsNone(collect.identity_problem(run / "03-as-is", None))
                self.assertIn("credentials_not_the_runs", collect.identity_problem(run / "scope.json", "dev-other") or "")
        supplement = (ROOT / "skills/aws-as-is-analysis/scripts/supplement.py").read_text(encoding="utf-8")
        self.assertIn("identity_problem(args.scope, args.profile)", supplement)


if __name__ == "__main__":
    unittest.main()
