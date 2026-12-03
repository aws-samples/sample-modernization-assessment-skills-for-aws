#!/usr/bin/env python3
"""credential_process for a client started with `moda-skill launch`: print the static keys of one allowed profile.

The launch writes an AWS config for the project that names only the run's profile; a profile whose keys live in the
shared credentials file gets `credential_process = python3 export_credentials.py --file <credentials> --profile <name>
--allowed <project>/.moda/aws/allowed.json` instead of a copy of the keys. This script prints the AWS CLI's process
credential JSON for that profile and refuses any profile the launch did not allow.
"""
import argparse
import configparser
import json
from pathlib import Path
import sys


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--file", type=Path, required=True, help="the shared credentials file")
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
    creds = configparser.RawConfigParser()
    creds.read(args.file, encoding="utf-8")
    if not creds.has_section(args.profile):
        print(f"export_credentials: profile {args.profile} has no keys in {args.file}", file=sys.stderr)
        return 1
    section = creds[args.profile]
    out = {"Version": 1, "AccessKeyId": section.get("aws_access_key_id"), "SecretAccessKey": section.get("aws_secret_access_key")}
    if section.get("aws_session_token"):
        out["SessionToken"] = section["aws_session_token"]
    if not out["AccessKeyId"] or not out["SecretAccessKey"]:
        print(f"export_credentials: profile {args.profile} has no access key pair", file=sys.stderr)
        return 1
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
