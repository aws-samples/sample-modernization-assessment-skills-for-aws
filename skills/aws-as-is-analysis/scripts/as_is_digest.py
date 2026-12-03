#!/usr/bin/env python3
"""A capped summary of the enriched snapshot for writing the current-state report, and capped views of one resource,
evidence record or stack template.

The report is written from this digest, not from whole run files printed into the conversation: an inventory, the
supplementary records and the stack templates of one workload come to about 200,000 characters, and everything an
agent prints stays in its context for every later request. The digest gives one line per in-scope resource (type,
name, the configuration facts the diagram cards use, zone or subnet, evidence IDs), the relationships between them,
an index of the supplementary records, what the templates declare (resource types and their comments) and the
collection gaps. When one item is needed in full, a view prints it, also capped.

  as_is_digest.py --run-dir RUN_DIR                         # the digest (at most --max-chars characters)
  as_is_digest.py --run-dir RUN_DIR --resource <id|name>    # one resource: attributes, observations, relationships
  as_is_digest.py --run-dir RUN_DIR --evidence <s0043|e0012>  # one evidence record and its raw response
  as_is_digest.py --run-dir RUN_DIR --template <stack name>   # one stack template
"""
import argparse
from collections import Counter, defaultdict
import importlib.util
import json
from pathlib import Path
import re
import sys

VIEW_CHARS = 6000
TEMPLATE_CHARS = 12000
SCALAR_KEYS = ("Engine", "EngineVersion", "DBInstanceClass", "InstanceType", "CacheNodeType", "Runtime", "MemorySize", "version",
               "launchType", "desiredCount", "runningCount", "Scheme", "Type", "Protocol", "Port", "TargetType", "MultiAZ",
               "StorageEncrypted", "PubliclyAccessible", "DeletionProtection", "BackupRetentionPeriod", "State", "Status", "status")


def load(path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def snapshot(run_dir):
    """The latest snapshot of the run: the host-derived one when it exists, else the enriched one, else the base."""
    for name in ("03-as-is-host", "03-as-is-enriched", "03-as-is"):
        folder = run_dir / name
        if (folder / "inventory.json").is_file():
            return folder
    raise ValueError(f"no inventory.json under {run_dir} (03-as-is-enriched or 03-as-is)")


def diagram_detail():
    """diagram.py's resource_detail (the facts a diagram card shows) when aws-architecture-review is installed beside
    this skill, else None."""
    path = Path(__file__).resolve().parents[2] / "aws-architecture-review/scripts/diagram.py"
    if not path.is_file():
        return None
    try:
        sys.path.insert(0, str(path.parent))
        spec = importlib.util.spec_from_file_location("moda_diagram_for_digest", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module.resource_detail
    except Exception:  # the digest works without the card facts  # noqa: BLE001
        return None


def zone_of(attributes):
    """Availability Zone and subnet IDs named in the first two levels of a resource's attributes."""
    zones, subnets = set(), set()
    def visit(value, depth):
        if depth > 2:
            return
        if isinstance(value, dict):
            for key, item in value.items():
                if key in ("AvailabilityZone", "availabilityZone") and isinstance(item, str):
                    zones.add(item)
                elif key in ("SubnetId", "subnetId") and isinstance(item, str):
                    subnets.add(item)
                elif key in ("Subnets", "subnets", "SubnetIds", "subnetIds") and isinstance(item, list):
                    subnets.update(x if isinstance(x, str) else str(x.get("SubnetIdentifier") or x.get("SubnetId") or "") for x in item)
                else:
                    visit(item, depth + 1)
        elif isinstance(value, list):
            for item in value[:20]:
                visit(item, depth + 1)
    visit(attributes or {}, 0)
    subnets.discard("")
    return sorted(zones), sorted(subnets)


def scalar_facts(attributes, limit=5):
    out = []
    for key in SCALAR_KEYS:
        value = (attributes or {}).get(key)
        if isinstance(value, (str, int, float, bool)) and value != "":
            out.append(f"{key} {value}")
        if len(out) >= limit:
            break
    return " · ".join(out)


def name_tag(attributes):
    for tag in (attributes or {}).get("Tags") or []:
        if isinstance(tag, dict) and tag.get("Key") == "Name":
            return tag.get("Value")
    return None


def sg_rules(attributes, limit=4):
    """Inbound rules of a security group in short form: tcp:5432 from sg-..., tcp:443 from 10.70.0.0/16."""
    out = []
    for rule in (attributes or {}).get("IpPermissions") or []:
        proto = {"-1": "all"}.get(str(rule.get("IpProtocol")), str(rule.get("IpProtocol")))
        port = rule.get("FromPort")
        ports = f"{proto}:{port}" + (f"-{rule.get('ToPort')}" if rule.get("ToPort") not in (None, port) else "") if port is not None else proto
        sources = [x.get("CidrIp") for x in rule.get("IpRanges") or []] + [x.get("CidrIpv6") for x in rule.get("Ipv6Ranges") or []]
        sources += [x.get("GroupId") for x in rule.get("UserIdGroupPairs") or []] + [x.get("PrefixListId") for x in rule.get("PrefixListIds") or []]
        out.append(f"{ports} from {', '.join(s for s in sources if s) or '-'}")
    more = f" +{len(out) - limit}" if len(out) > limit else ""
    return ("in " + "; ".join(out[:limit]) + more) if out else "no inbound rules"


def short_arg(value):
    """An argument without its ARN prefix: loadbalancer/app/shopnow-internal/c773 rather than the whole ARN."""
    value = str(value)
    if value.startswith("arn:"):
        value = value.split(":", 5)[-1]
    return value[:60]


def detail_context(inventory):
    resources = inventory.get("resources", [])
    subnets = {r["native_id"]: r for r in resources if r["type"] == "ec2.subnet"}
    roles = {}
    for r in resources:
        if r["type"] == "rds.cluster":
            for m in (r.get("attributes") or {}).get("DBClusterMembers") or []:
                roles[m.get("DBInstanceIdentifier")] = "writer" if m.get("IsClusterWriter") else "reader"
    return {"subnets": subnets, "db_roles": roles, "prefix": None, "by_id": {r["id"]: r for r in resources},
            "by_native": {r["native_id"]: r for r in resources}, "nat_of_eip": {}}


def stack_of(entry):
    for reason in entry.get("reasons") or []:
        match = re.match(r"stack:([^/]+)/", reason)
        if match:
            return match.group(1)
    return None


def reason_group(entry):
    reasons = entry.get("reasons") or ["in scope"]
    return re.sub(r":.*$", "", reasons[0]).replace("-", " ")


def capped(lines, budget, more):
    """Lines that fit in `budget` characters, then one line saying how many were left out."""
    out, used = [], 0
    for i, line in enumerate(lines):
        if used + len(line) + 1 > budget:
            out.append(f"- ... {len(lines) - i} more; {more}")
            break
        out.append(line)
        used += len(line) + 1
    return out


def digest(run_dir, max_chars=30000):
    folder = snapshot(run_dir)
    inventory = load(folder / "inventory.json", {})
    manifest = load(folder / "collection-manifest.json", {})
    scope_doc = load(folder / "scope-resources.json") or {}
    run_scope = load(run_dir / "scope.json", {})
    resources = {r["id"]: r for r in inventory.get("resources", [])}
    entries = scope_doc.get("resources") or [{"id": rid, "reasons": ["whole account"]} for rid in resources]
    in_scope = [e for e in entries if e["id"] in resources]
    names = {rid: (name_tag(resources[rid].get("attributes")) if (resources[rid].get("name") or resources[rid]["native_id"]) == resources[rid]["native_id"] else None)
                  or resources[rid].get("name") or resources[rid]["native_id"] for rid in resources}
    detail, ctx = diagram_detail(), detail_context(inventory)
    calls = manifest.get("calls") or []
    coverage = manifest.get("coverage") or {}

    head = [f"# Current-state digest: {run_scope.get('workload_name') or scope_doc.get('workload') or run_dir.parent.name} · "
            f"account {inventory.get('account_id')} · {', '.join(inventory.get('regions') or [])} · snapshot {folder.name}",
            f"Collection: {manifest.get('status')} · calls " + ", ".join(f"{k} {v}" for k, v in coverage.items() if v) +
            f" · truncations {len(manifest.get('truncations') or [])} · supplementary records {sum(1 for c in calls if str(c.get('id', '')).startswith('s'))}",
            f"Scope: {scope_doc.get('scope_type') or (run_scope.get('workload') or {}).get('type')} · stacks {', '.join(scope_doc.get('stacks') or []) or '-'} · "
            f"VPCs {', '.join(scope_doc.get('vpcs') or []) or '-'} · {len(in_scope)} resources in scope",
            "Views: --resource <id|name> · --evidence <id> · --template <stack> (each capped). Do not print whole run files."]

    groups = defaultdict(list)
    for entry in in_scope:
        r = resources[entry["id"]]
        facts = ""
        if detail:
            try:
                facts = detail(r, ctx) or ""
            except Exception:  # noqa: BLE001  (a card fact that needs more context than the digest has)
                facts = ""
        a = r.get("attributes") or {}
        if r["type"] == "ec2.security-group":
            facts = sg_rules(a)
        elif r["type"] == "ec2.subnet":
            facts = " · ".join(str(x) for x in (a.get("CidrBlock"), "public IP on launch" if a.get("MapPublicIpOnLaunch") else "") if x)
        facts = facts or scalar_facts(a)
        zones, subnets = zone_of(r.get("attributes"))
        place = " ".join(zones[:2] + [names.get(ctx["by_native"].get(s, {}).get("id"), s) for s in subnets[:3]])
        evidence = ", ".join((r.get("evidence_ids") or [])[:3])
        line = f"- {r['type']} · {names[r['id']]}" + (f" ({r['native_id']})" if r["native_id"] != names[r["id"]] and len(r["native_id"]) < 40 else "")
        line += "".join(f" · {x}" for x in (facts, place, f"evidence {evidence}" if evidence else "") if x)
        groups[stack_of(entry) or f"not in a stack ({reason_group(entry)})"].append(line)
    body = ["", "## Resources in scope, by stack"]
    resource_lines = []
    for group in sorted(groups, key=lambda g: (g.startswith("not in"), g)):
        resource_lines.append(f"### {group} ({len(groups[group])})")
        resource_lines += sorted(groups[group])
    body += capped(resource_lines, int(max_chars * 0.42), "use --resource for one of them")

    ids = {e["id"] for e in in_scope}
    rel_lines = sorted({f"- {names[x['source']]} --{x['relation']}--> {names[x['target']]}"
                        for x in inventory.get("relationships", []) if x["source"] in ids and x["target"] in ids and x["relation"] != "contained_in"})
    contained = Counter(names[x["target"]] for x in inventory.get("relationships", []) if x["source"] in ids and x["target"] in ids and x["relation"] == "contained_in")
    body += ["", "## Relationships between resources in scope"]
    body += capped(rel_lines, int(max_chars * 0.1), "use --resource for one resource's relationships")
    if contained:
        body.append("- contained_in: " + ", ".join(f"{name} ({n})" for name, n in contained.most_common(12)))

    supp = [c for c in calls if str(c.get("id", "")).startswith(("s", "k", "h"))]
    supp_lines = []
    for c in supp:
        args = " ".join(short_arg(a) for a in c.get("arguments") or [] if not str(a).startswith("--"))[:90]
        origin = (c.get("provenance") or {}).get("origin")
        supp_lines.append(f"- {c['id']} {c.get('service')} {c.get('operation')} {args} ({c.get('evidence_kind') or c.get('status')}"
                          + (f", {origin}" if origin else "") + ")" + ("" if c.get("status") in (None, "ok") else f" status {c.get('status')}"))
    body += ["", f"## Supplementary evidence ({len(supp)} records)"]
    body += capped(supp_lines, int(max_chars * 0.25), "use --evidence for one record")

    template_lines = []
    for c in calls:
        if c.get("operation") != "get-template" or not c.get("raw_path"):
            continue
        raw = load(folder / c["raw_path"]) or {}
        text = raw.get("TemplateBody") if isinstance(raw.get("TemplateBody"), str) else json.dumps(raw.get("TemplateBody") or {})
        stack = (c.get("provenance") or {}).get("origin") or " ".join(c.get("arguments") or [])
        types = Counter(re.findall(r"(?:Type\"?\s*:\s*\"?)(AWS::[A-Za-z0-9:]+)", text))
        comments = [re.sub(r"\s+", " ", m.strip())[:140] for m in re.findall(r"(?m)^\s*#\s?(.+)$", text) if m.strip()]
        template_lines.append(f"- {stack} ({c['id']}): " + ", ".join(f"{t.replace('AWS::', '')} x{n}" for t, n in sorted(types.items())))
        template_lines += [f"  # {line}" for line in comments[:25]] + ([f"  # ... {len(comments) - 25} more comments"] if len(comments) > 25 else [])
    body += ["", "## What the stack templates declare (declared, not observed)"]
    body += capped(template_lines, int(max_chars * 0.15), "use --template for one stack")

    gap_lines = [f"- {c['id']} {c.get('service')} {c.get('operation')}: {c.get('status')} {c.get('error_code') or ''}".rstrip()
                 for c in calls if c.get("status") not in (None, "ok")]
    gap_lines += [f"- truncated: {json.dumps(t, default=str)[:140]}" for t in manifest.get("truncations") or []]
    body += ["", "## Collection gaps"]
    body += capped(gap_lines or ["- none recorded"], int(max_chars * 0.06), "see collection-manifest.json calls")
    text = "\n".join(head + body)
    return text[:max_chars] + ("\n... (digest capped)" if len(text) > max_chars else "")


def view_resource(run_dir, key):
    folder = snapshot(run_dir)
    inventory = load(folder / "inventory.json", {})
    match = [r for r in inventory.get("resources", []) if key in (r["id"], r["native_id"], r.get("name"))]
    if not match:
        match = [r for r in inventory.get("resources", []) if key in r["id"]]
    if not match:
        raise ValueError(f"no resource {key!r} in {folder.name}/inventory.json")
    out = []
    for r in match[:3]:
        rels = [x for x in inventory.get("relationships", []) if r["id"] in (x["source"], x["target"])]
        body = json.dumps({"id": r["id"], "type": r["type"], "name": r.get("name"), "evidence_ids": r.get("evidence_ids"),
                           "attributes": r.get("attributes"), "observations": r.get("observations"),
                           "relationships": [{"relation": x["relation"], "other": x["target"] if x["source"] == r["id"] else x["source"]} for x in rels]},
                          ensure_ascii=False, indent=1, default=str)
        out.append(body[:VIEW_CHARS] + (f"\n... ({len(body) - VIEW_CHARS} more characters)" if len(body) > VIEW_CHARS else ""))
    return "\n".join(out)


def view_evidence(run_dir, key):
    folder = snapshot(run_dir)
    manifest = load(folder / "collection-manifest.json", {})
    call = next((c for c in manifest.get("calls") or [] if c.get("id") == key), None)
    if not call:
        raise ValueError(f"no evidence {key!r} in {folder.name}/collection-manifest.json")
    raw = ""
    if call.get("raw_path") and (folder / call["raw_path"]).is_file():
        raw = (folder / call["raw_path"]).read_text(encoding="utf-8", errors="replace")
    head = json.dumps({k: call.get(k) for k in ("id", "service", "operation", "arguments", "status", "evidence_kind", "provenance", "error_code")},
                      ensure_ascii=False, default=str)
    return head + "\n" + raw[:VIEW_CHARS] + (f"\n... ({len(raw) - VIEW_CHARS} more characters)" if len(raw) > VIEW_CHARS else "")


def view_template(run_dir, stack):
    folder = snapshot(run_dir)
    for c in (load(folder / "collection-manifest.json", {}).get("calls") or []):
        if c.get("operation") == "get-template" and stack in ((c.get("provenance") or {}).get("origin"), *(c.get("arguments") or [])):
            raw = load(folder / c["raw_path"]) or {}
            text = raw.get("TemplateBody") if isinstance(raw.get("TemplateBody"), str) else json.dumps(raw.get("TemplateBody"), indent=1)
            return f"# {stack} ({c['id']})\n" + text[:TEMPLATE_CHARS] + (f"\n... ({len(text) - TEMPLATE_CHARS} more characters)" if len(text) > TEMPLATE_CHARS else "")
    raise ValueError(f"no template of stack {stack!r} in {folder.name}")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--run-dir", type=Path, required=True)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--resource", help="one resource by inventory id, native id or name")
    group.add_argument("--evidence", help="one evidence record by id (e0012, s0043)")
    group.add_argument("--template", help="one stack template by stack name")
    parser.add_argument("--max-chars", type=int, default=30000, help="digest: the most characters it prints")
    args = parser.parse_args()
    try:
        if args.resource:
            print(view_resource(args.run_dir, args.resource))
        elif args.evidence:
            print(view_evidence(args.run_dir, args.evidence))
        elif args.template:
            print(view_template(args.run_dir, args.template))
        else:
            print(digest(args.run_dir, args.max_chars))
        return 0
    except ValueError as exc:
        print(f"as_is_digest: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
