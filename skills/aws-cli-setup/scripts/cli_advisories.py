#!/usr/bin/env python3
"""Match the local AWS CLI version against the published advisories in assets/aws-cli-advisories.json (stdlib only).

`aws --version` prints one line such as `aws-cli/2.39.0 Python/3.13.7 Windows/11 exe/AMD64`. The version and the
operating system token (Windows, Darwin, Linux) come from that line, so a Windows CLI started from Git Bash or another
shell is still recognised as Windows. The result is advisory only: callers warn and never stop a run on it.

  python3 cli_advisories.py "aws-cli/2.39.0 Python/3.13.7 Windows/11 exe/AMD64"
"""
import json
from pathlib import Path
import re
import sys

ADVISORIES = Path(__file__).resolve().parents[1] / "assets" / "aws-cli-advisories.json"
LINE = re.compile(r"aws-cli/(\d+(?:\.\d+){1,3})\S*(?:\s+Python/\S+)?\s+([A-Za-z]+)/")


def version_tuple(text):
    return tuple(int(part) for part in str(text).split("."))


def parse(line):
    """(version, platform) from an `aws --version` line; either part is None when the line does not carry it."""
    match = LINE.search(line or "")
    if match:
        return match.group(1), match.group(2)
    version = re.search(r"aws-cli/(\d+(?:\.\d+){1,3})", line or "")
    return (version.group(1) if version else None), None


def load(path=ADVISORIES):
    return json.loads(Path(path).read_text(encoding="utf-8")).get("advisories") or []


def check(line, advisories=None):
    """The advisories that apply to this `aws --version` line, each as {id, severity, fixed, summary, reference}.
    An advisory limited to platforms applies only when the line names one of them."""
    version, platform = parse(line)
    if not version:
        return []
    current = version_tuple(version)
    found = []
    for item in load() if advisories is None else advisories:
        platforms = [p.lower() for p in item.get("platforms") or []]
        if platforms and (not platform or platform.lower() not in platforms):
            continue
        span = item.get("affected") or {}
        if "from" in span and current < version_tuple(span["from"]):
            continue
        if "before" in span and current >= version_tuple(span["before"]):
            continue
        found.append({"id": item["id"], "severity": item.get("severity"), "fixed": item.get("fixed"),
                      "summary": item.get("summary"), "toolkit_note": item.get("toolkit_note"),
                      "reference": (item.get("references") or [None])[0]})
    return found


def warning(advisory, version):
    """One plain line for a person: what applies, what to do, and what it means for the assessment."""
    parts = [f"AWS CLI {version}: {advisory['id']} ({advisory.get('severity') or 'see the advisory'}).",
             advisory.get("summary") or "",
             f"Fixed in {advisory.get('fixed') or 'a later version'}; upgrade when you can"
             + (f" ({advisory['reference']})." if advisory.get("reference") else "."),
             advisory.get("toolkit_note") or ""]
    return " ".join(part for part in parts if part)

if __name__ == "__main__":
    text = " ".join(sys.argv[1:])
    print(json.dumps({"version": parse(text)[0], "platform": parse(text)[1], "advisories": check(text)}, indent=2))
