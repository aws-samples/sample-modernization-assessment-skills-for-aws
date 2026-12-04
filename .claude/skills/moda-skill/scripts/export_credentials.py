#!/usr/bin/env python3
"""credential_process for a client started with `moda-skill launch`: let the AWS CLI answer for one allowed profile.

The launch writes an AWS config for the project that names only the run's profile. A profile whose keys live in the
shared credentials file gets `credential_process = python3 export_credentials.py --config <the person's config>
--file <the person's credentials file> --profile <name> --allowed <project>/.moda/aws/allowed.json` instead of a copy
of the keys. This script refuses any profile the launch did not allow; for an allowed one it runs
`aws configure export-credentials --profile <name> --format process` against the person's own AWS files, and the AWS
CLI writes the answer straight to the caller. The script itself never reads, holds or prints a key value.
"""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess  # nosec B404 - one fixed AWS CLI command in list form, never a shell
import sys

# Variables that would make the AWS CLI answer for something else than the named profile in the person's files.
# _AWS_CLI_PROFILE_CHAIN is the calling CLI's loop detection: it names the profile of the project config being resolved,
# and the inner CLI reads the person's files, where that profile has no credential_process, so it does not apply there.
CLEARED = ("AWS_PROFILE", "AWS_DEFAULT_PROFILE", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN",
           "AWS_SECURITY_TOKEN", "AWS_CREDENTIAL_EXPIRATION", "_AWS_CLI_PROFILE_CHAIN")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--file", type=Path, required=True, help="the person's shared credentials file")
    parser.add_argument("--config", type=Path, help="the person's AWS config file")
    parser.add_argument("--profile", required=True)
    parser.add_argument("--allowed", type=Path, required=True, help=".moda/aws/allowed.json written by moda-skill launch")
    args = parser.parse_args()
    try:
        allowed = json.loads(args.allowed.read_text(encoding="utf-8")).get("profiles") or []
    except (OSError, ValueError):
        allowed = []
    if args.profile not in allowed:
        print(f"export_credentials: profile {args.profile} is not allowed for this launch", file=sys.stderr)
        return 1
    aws = shutil.which("aws")
    if not aws:
        print("export_credentials: the AWS CLI (aws) is not on PATH", file=sys.stderr)
        return 1
    env = {k: v for k, v in os.environ.items() if k not in CLEARED}
    env["AWS_SHARED_CREDENTIALS_FILE"] = str(args.file)
    if args.config:
        env["AWS_CONFIG_FILE"] = str(args.config)
    else:
        env.pop("AWS_CONFIG_FILE", None)
    command = [aws, "configure", "export-credentials", "--profile", args.profile, "--format", "process"]
    return subprocess.run(command, env=env, check=False).returncode  # nosec B603 - fixed AWS CLI command, no shell


if __name__ == "__main__":
    sys.exit(main())
