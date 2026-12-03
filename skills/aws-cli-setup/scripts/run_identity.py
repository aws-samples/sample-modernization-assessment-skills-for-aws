#!/usr/bin/env python3
"""Credential pinning for the stage helpers that call AWS during a run.

Stage 1 verifies one identity for the run (a named profile, or the environment credentials) and records it in
`scope.json` (`auth`, `account_id`). A helper that later calls AWS inside that run uses the same identity or none:
it refuses another profile, a profile when the run verified environment credentials, and credentials whose
`sts get-caller-identity` account is not the run's account. This holds whether or not the client runs the guard hook
(hooks are optional, and a sub-agent may run without them): a reviewer once filled a placeholder with another account's
profile from the machine's AWS config.

  run_identity.pin(Path(args.output), args.profile)   # inside a run: checks, then returns; outside a run: returns
"""
import json
import os
from pathlib import Path
import shutil
import subprocess  # nosec B404 - list-form `aws sts get-caller-identity` only

PROFILE_VARIABLES = ("AWS_PROFILE", "AWS_DEFAULT_PROFILE")


def run_of(path):
    """The run folder that holds `path`: the nearest folder (itself or a parent) with scope.json and 01-setup/."""
    path = Path(path).resolve()
    for folder in (path, *path.parents):
        if (folder / "scope.json").is_file() and (folder / "01-setup").is_dir():
            return folder
    return None


def expected(run_dir):
    """(mode, profile, account) that stage 1 verified for the run."""
    scope = json.loads((run_dir / "scope.json").read_text(encoding="utf-8"))
    auth = scope.get("auth") or {}
    access = run_dir / "01-setup/access-check.json"
    account = scope.get("account_id")
    if not account and access.is_file():
        account = json.loads(access.read_text(encoding="utf-8")).get("account_id")
    mode = auth.get("mode") or ("profile" if auth.get("profile") else "environment")
    return mode, auth.get("profile"), account


def caller_account(profile, timeout=30):
    if not shutil.which("aws"):
        raise ValueError("AWS CLI v2 missing")
    argv = ["sts", "get-caller-identity", "--output", "json", "--no-cli-pager"] + (["--profile", profile] if profile else [])
    env = dict(os.environ, AWS_PAGER="")
    response = subprocess.run(["aws", *argv], capture_output=True, text=True, env=env, timeout=timeout)  # nosec B603 B607
    if response.returncode:
        raise ValueError("could not confirm the caller identity (sts get-caller-identity failed); renew the run's credentials")
    return json.loads(response.stdout).get("Account")


def pin(path, profile, check_account=True):
    """Inside a run, refuse credentials other than the run's; outside a run, do nothing. Returns the run folder or None."""
    run_dir = run_of(path)
    if run_dir is None:
        return None
    mode, run_profile, account = expected(run_dir)
    profile = (profile or "").strip() or None
    if mode == "environment":
        if profile:
            raise ValueError(f"this run verified the environment credentials in stage 1; --profile {profile} would use another "
                             "identity. Run the command without --profile.")
        named = [v for v in PROFILE_VARIABLES if os.environ.get(v)]
        if named:
            raise ValueError(f"this run verified the environment credentials in stage 1; {named[0]} is set and could select "
                             "another identity. Unset it for the run.")
    elif profile != run_profile:
        raise ValueError(f"this run verified --profile {run_profile} in stage 1; this command uses "
                         f"{'--profile ' + profile if profile else 'no --profile'}. Use the run's profile.")
    if check_account and account:
        actual = caller_account(profile)
        if actual != account:
            raise ValueError(f"these credentials belong to account {actual}, not the run's account {account}; the run uses only "
                             "the identity stage 1 verified")
    return run_dir

