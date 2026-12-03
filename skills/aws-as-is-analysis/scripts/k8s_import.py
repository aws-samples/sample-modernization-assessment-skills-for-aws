#!/usr/bin/env python3
"""Validate, sanitize and record a Kubernetes export for the assessment run. No AWS call, no Kubernetes call.

The assessment never reaches a cluster with its own identity. The Kubernetes objects come from one of two opt-in,
read-only paths that scope.json records as `kubernetes_inspection`:

  import  the person ran k8s_export.sh (or k8s_export.ps1) with their own access and gave the file:
            k8s_import.py --scope RUN/scope.json --as-is RUN/03-as-is --output RUN/03-kubernetes [--input FILE] [--cluster NAME]
  host    inspect_host.py --kubernetes ran the same fixed export on an SSM-managed host with that host's kubectl access:
            k8s_import.py --scope RUN/scope.json --as-is RUN/03-as-is --output RUN/03-kubernetes --from-host RUN/03-kubernetes-host/<id>

Either way the export passes the sanitizing rules of _k8s_probe.py before anything is written (environment values,
managedFields, the last-applied annotation, long annotations and messages, data fields are removed; a Secret or a
ConfigMap with data refuses the file). RUN/03-kubernetes/ then holds kubernetes-manifest.json (source, the sanitized
document's SHA-256, Kubernetes version, the API server host only, the EKS cluster it belongs to, times, counts and what
was removed) and raw/k0001.json. merge_supplementary_evidence.py --kubernetes-dir adds it to the derived snapshot as
evidence k0001 (service `kubernetes`), where the review and the specialist briefs read it.
"""
import argparse
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
from pathlib import Path
import re
import sys

HERE = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("moda_k8s_probe", HERE / "_k8s_probe.py")
probe = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(probe)

SCHEMA = "1.0"
MAX_INPUT = 200 * 1024 * 1024
OPERATION = "kubectl-get-export"
SYSTEM_NAMESPACES = ("kube-system", "kube-public", "kube-node-lease")
# Namespaces that EKS add-ons and common cluster tooling install into; judged only when scope.json names them in
# kubernetes_inspection.include_namespaces.
ADDON_NAMESPACES = ("amazon-cloudwatch", "aws-observability", "amazon-guardduty", "amazon-network-flow-monitor", "karpenter",
                    "cert-manager", "gatekeeper-system", "kyverno")
WORKLOAD_KINDS = ("Deployment", "StatefulSet", "DaemonSet")


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def canonical(document):
    return json.dumps(document, ensure_ascii=False, sort_keys=True, indent=1).encode() + b"\n"


# ---- reading the sanitized document (shared with supplement.py and the review) --------------------------------------
def user_namespace(name, include=()):
    return name in set(include or ()) or (name not in SYSTEM_NAMESPACES and name not in ADDON_NAMESPACES)


def items(doc, name):
    return [i for i in ((doc or {}).get("kinds") or {}).get(name) or [] if isinstance(i, dict)]


def workloads(doc, include=()):
    """Deployments, StatefulSets and DaemonSets in user namespaces, and pods no controller owns, with their pod spec.
    Pods owned by a ReplicaSet are counted under the Deployment that owns that ReplicaSet."""
    out = []
    for name in ("deployments", "statefulsets", "daemonsets"):
        for obj in items(doc, name):
            meta = obj.get("metadata") or {}
            ns = meta.get("namespace") or "default"
            if not user_namespace(ns, include):
                continue
            spec, status = obj.get("spec") or {}, obj.get("status") or {}
            template = spec.get("template") or {}
            if obj["kind"] == "DaemonSet":
                desired, ready = status.get("desiredNumberScheduled"), status.get("numberReady", 0)
            else:
                desired, ready = spec.get("replicas", 1), status.get("readyReplicas", 0)
            out.append({"kind": obj["kind"], "namespace": ns, "name": meta.get("name"), "key": f"{obj['kind']}/{ns}/{meta.get('name')}",
                        "label": f"{ns}/{meta.get('name')}", "desired": desired, "ready": ready or 0, "pod_spec": template.get("spec") or {},
                        "labels": (template.get("metadata") or {}).get("labels") or {}, "object": obj})
    for pod in items(doc, "pods"):
        meta = pod.get("metadata") or {}
        ns = meta.get("namespace") or "default"
        if meta.get("ownerReferences") or not user_namespace(ns, include):
            continue
        statuses = (pod.get("status") or {}).get("containerStatuses") or []
        ready = 1 if statuses and all(s.get("ready") for s in statuses) else 0
        out.append({"kind": "Pod", "namespace": ns, "name": meta.get("name"), "key": f"Pod/{ns}/{meta.get('name')}", "label": f"{ns}/{meta.get('name')}",
                    "desired": 1, "ready": ready, "pod_spec": pod.get("spec") or {}, "labels": meta.get("labels") or {}, "object": pod})
    return out


def containers(pod_spec, init=True):
    return [c for c in (pod_spec.get("containers") or []) + ((pod_spec.get("initContainers") or []) if init else []) if isinstance(c, dict)]


def user_images(doc, include=()):
    """image reference -> labels of the user workloads that run it (pod templates and controller-less pods)."""
    out = {}
    for w in workloads(doc, include):
        for c in containers(w["pod_spec"]):
            if c.get("image"):
                out.setdefault(c["image"], [])
                if w["label"] not in out[c["image"]]:
                    out[c["image"]].append(w["label"])
    return out


# ---- consent, input and binding ----------------------------------------------------------------------------------
def consent(scope, mode):
    """The scope.json record that authorises this import; raises when the person did not opt in to this mode."""
    record = scope.get("kubernetes_inspection") if isinstance(scope.get("kubernetes_inspection"), dict) else None
    if not record:
        raise ValueError("kubernetes_inspection_not_in_scope (the start option k8s was not given)")
    if record.get("confirmed") is not True:
        raise ValueError("kubernetes_inspection_not_confirmed")
    if record.get("mode") != mode:
        raise ValueError(f"kubernetes_inspection_mode_is_{record.get('mode')}")
    if mode == "host":
        host = scope.get("host_inspection") or {}
        if not host.get("enabled") or record.get("instance_id") not in (host.get("instance_ids") or []):
            raise ValueError("kubernetes_host_needs_host_inspection_on_that_instance")
    return record


def load_export(path):
    path = Path(path)
    if not path.is_file():
        raise ValueError("export_file_missing")
    if path.stat().st_size > MAX_INPUT:
        raise ValueError("export_file_too_large")
    try:
        return json.loads(path.read_bytes().decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError):
        raise ValueError("export_file_is_not_json") from None


def read_host_dir(host_dir, scope, record):
    """The sanitized document inspect_host.py --kubernetes brought back, after checking it belongs to this run."""
    host_dir = Path(host_dir)
    meta = json.loads((host_dir / "host-manifest.json").read_text(encoding="utf-8"))
    target = meta.get("verified_target") or {}
    if meta.get("probe") != "kubernetes" or meta.get("status") not in ("observed", "partial"):
        raise ValueError("host_kubernetes_export_not_successful")
    if target.get("account_id") != scope.get("account_id") or target.get("instance_id") != record.get("instance_id"):
        raise ValueError("host_kubernetes_export_target_mismatch")
    evidence = meta.get("evidence") or {}
    raw = (host_dir / str(evidence.get("raw_path") or "")).resolve()
    if not raw.is_relative_to(host_dir.resolve()) or not raw.is_file():
        raise ValueError("host_kubernetes_export_path_invalid")
    body = raw.read_bytes()
    if hashlib.sha256(body).hexdigest() != evidence.get("sha256"):
        raise ValueError("host_kubernetes_export_checksum_mismatch")
    return json.loads(body.decode("utf-8")), meta


def endpoint_host(cluster):
    return probe.server_host((cluster.get("attributes") or {}).get("endpoint"))


def bind(document, inventory, cluster_name=None):
    """(eks.cluster resource id, how) for the cluster the export came from: a name the person gave, the API server host
    against the cluster endpoint, the nodes' EC2 instance IDs against the instances' EKS cluster tag, or the cluster name
    recorded in the file. (None, "unbound") when nothing matches; the review then names no AWS resource."""
    clusters = [r for r in inventory.get("resources", []) if r.get("type") == "eks.cluster"]

    def named(name):
        return [c for c in clusters if name in {c.get("name"), c.get("native_id"), (c.get("attributes") or {}).get("name")}]
    if cluster_name:
        found = named(cluster_name)
        if len(found) != 1:
            raise ValueError("cluster_not_in_inventory")
        return found[0]["id"], "named"
    host = (document.get("cluster") or {}).get("server_host")
    if host:
        found = [c for c in clusters if endpoint_host(c) == host]
        if len(found) == 1:
            return found[0]["id"], "server_url"
    instances = set()
    for node in items(document, "nodes"):
        match = re.search(r"/(i-[0-9a-f]{8,17})$", str((node.get("spec") or {}).get("providerID") or ""))
        if match:
            instances.add(match.group(1))
    names = set()
    for r in inventory.get("resources", []):
        if r.get("type") == "ec2.instance" and r.get("native_id") in instances:
            tags = {t.get("Key"): t.get("Value") for t in (r.get("attributes") or {}).get("Tags") or [] if isinstance(t, dict)}
            names |= {v for k, v in tags.items() if k in ("aws:eks:cluster-name", "eks:cluster-name") and v}
    if len(names) == 1:
        found = named(next(iter(names)))
        if len(found) == 1:
            return found[0]["id"], "node_instances"
    recorded = (document.get("cluster") or {}).get("name")
    if recorded:
        found = named(recorded)
        if len(found) == 1:
            return found[0]["id"], "recorded_name"
    return None, "unbound"


def counts(document):
    return {name: len(value) for name, value in (document.get("kinds") or {}).items()}


def limitations(document):
    out = [f"{name}: {why}" for name, why in sorted((document.get("errors") or {}).items())]
    missing = [name for name, _ in probe.KINDS if name not in (document.get("kinds") or {})]
    if missing:
        out.append("not in the export: " + ", ".join(missing))
    return out


def write_dir(output, document, meta):
    output = Path(output)
    if output.exists():
        raise ValueError("output_exists_use_a_fresh_directory")
    (output / "raw").mkdir(parents=True, mode=0o700)
    body = canonical(document)
    raw = output / "raw/k0001.json"
    raw.write_bytes(body)
    raw.chmod(0o600)
    meta["evidence"] = {"id": "k0001", "raw_path": "raw/k0001.json", "sha256": hashlib.sha256(body).hexdigest()}
    path = output / "kubernetes-manifest.json"
    path.write_text(json.dumps(meta, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    path.chmod(0o600)
    return meta


def build(scope, inventory, document, source, cluster_name=None, host=None, removed_on_host=None):
    """kubernetes-manifest.json for a sanitized document."""
    if inventory.get("account_id") != scope.get("account_id"):
        raise ValueError("scope_and_snapshot_accounts_differ")
    resource_id, method = bind(document, inventory, cluster_name)
    by_id = {r["id"]: r for r in inventory.get("resources", [])}
    region = by_id[resource_id]["region"] if resource_id else (inventory.get("regions") or [None])[0]
    notes = limitations(document)
    removed = dict(document.get("removed") or {})
    for key, value in (removed_on_host or {}).items():
        removed[key] = removed.get(key, 0) + value
    meta = {"schema_version": SCHEMA, "source": source, "status": "partial" if notes else "observed", "account_id": inventory["account_id"],
            "region": region, "kube_version": (document.get("kube_version") or {}).get("minor"),
            "kube_git_version": (document.get("kube_version") or {}).get("git_version"), "cluster": document.get("cluster") or {},
            "binding": {"resource_id": resource_id, "method": method}, "exported_at": document.get("exported_at"), "imported_at": now(),
            "counts": counts(document), "removed": removed, "limitations": notes}
    if host:
        meta["host"] = host
    return meta


# ---- verification and merge (merge_supplementary_evidence.py --kubernetes-dir) ---------------------------------------
def verify_dir(kdir, inventory=None):
    """(manifest, sanitized document, payload bytes) of RUN/03-kubernetes after checking schema, checksum, that the
    payload is still in sanitized form, and (with an inventory) the account and the bound cluster."""
    kdir = Path(kdir)
    meta = json.loads((kdir / "kubernetes-manifest.json").read_text(encoding="utf-8"))
    if meta.get("schema_version") != SCHEMA or meta.get("source") not in ("import", "host") or meta.get("status") not in ("observed", "partial"):
        raise ValueError("kubernetes_manifest_invalid")
    evidence = meta.get("evidence") or {}
    raw = (kdir / str(evidence.get("raw_path") or "")).resolve()
    if not raw.is_relative_to(kdir.resolve()) or not raw.is_file():
        raise ValueError("kubernetes_evidence_path_invalid")
    body = raw.read_bytes()
    if hashlib.sha256(body).hexdigest() != evidence.get("sha256"):
        raise ValueError("kubernetes_evidence_checksum_mismatch")
    document = json.loads(body.decode("utf-8"))
    again = probe.sanitize_document(document)  # raises on a Secret or a ConfigMap with data
    if again["kinds"] != document.get("kinds"):
        raise ValueError("kubernetes_evidence_not_in_sanitized_form")
    if inventory is not None:
        if meta.get("account_id") != inventory.get("account_id"):
            raise ValueError("kubernetes_evidence_account_mismatch")
        bound = (meta.get("binding") or {}).get("resource_id")
        if bound and bound not in {r["id"] for r in inventory.get("resources", [])}:
            raise ValueError("kubernetes_evidence_cluster_not_in_snapshot")
    return meta, document, body


def evidence_record(kdir, inventory, known_ids):
    """(collection-manifest call record, payload bytes) for the derived snapshot; the record id is k0001 or the next free."""
    meta, document, body = verify_dir(kdir, inventory)
    number = 1
    while f"k{number:04d}" in known_ids:
        number += 1
    eid = f"k{number:04d}"
    bound = (meta.get("binding") or {}).get("resource_id")
    host = meta.get("host") or {}
    label = (meta.get("cluster") or {}).get("name") or (meta.get("cluster") or {}).get("server_host") or "cluster"
    record = {"id": eid, "service": "kubernetes", "operation": OPERATION, "region": meta.get("region") or inventory["regions"][0],
              "arguments": [meta["source"], label] + ([host["instance_id"]] if host.get("instance_id") else []),
              "status": "ok", "error_code": None, "collected_at": meta.get("exported_at") or meta["imported_at"],
              "raw_path": f"raw/kubernetes/{eid}.json", "sha256": hashlib.sha256(body).hexdigest(), "raw_format": "json",
              "evidence_kind": "configuration", "response_complete": meta["status"] == "observed", "resource_ids": [bound] if bound else [],
              "collection_method": "ssm_run_command" if meta["source"] == "host" else "local_file",
              "provenance": {"origin": f"host {host.get('instance_id')}" if meta["source"] == "host" else "import",
                             "locator": "kubectl get -o json of the fixed kinds, sanitized (no Secrets, no ConfigMap data, no environment values)",
                             "redactions": sorted(k for k, v in (meta.get("removed") or {}).items() if v)},
              "kubernetes": {k: meta.get(k) for k in ("source", "kube_version", "cluster", "binding", "exported_at", "imported_at", "counts", "limitations")}}
    if host.get("command_id"):
        record["command_id"] = host["command_id"]
    if not str(record["collected_at"]).endswith(("Z", "+00:00")) and not re.search(r"[+-]\d\d:\d\d$", str(record["collected_at"])):
        record["collected_at"] = meta["imported_at"]
    return record, body, meta


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--scope", type=Path, required=True, help="the run's scope.json (must record kubernetes_inspection)")
    parser.add_argument("--as-is", type=Path, required=True, help="03-as-is snapshot, to bind the export to its EKS cluster")
    parser.add_argument("--output", type=Path, required=True, help="fresh directory, normally RUN/03-kubernetes")
    parser.add_argument("--input", type=Path, help="import mode: the export file (default: the path scope.json records)")
    parser.add_argument("--from-host", type=Path, help="host mode: the inspect_host.py --kubernetes output directory")
    parser.add_argument("--cluster", help="EKS cluster name, when the export cannot be matched to the inventory on its own")
    args = parser.parse_args()
    try:
        scope = json.loads(args.scope.read_text(encoding="utf-8"))
        inventory = json.loads((args.as_is / "inventory.json").read_text(encoding="utf-8"))
        if args.from_host:
            record = consent(scope, "host")
            raw, host_meta = read_host_dir(args.from_host, scope, record)
            document = probe.sanitize_document(raw)
            host = {"instance_id": record["instance_id"], "command_id": host_meta.get("command_id"),
                    "probe_sha256": host_meta.get("probe_sha256")}
            meta = build(scope, inventory, document, "host", args.cluster, host=host)
        else:
            record = consent(scope, "import")
            given = (args.input or Path(str(record.get("path") or ""))).expanduser().resolve()
            if Path(str(record.get("path") or "")).expanduser().resolve() != given:
                raise ValueError("input_differs_from_the_file_named_in_scope")
            document = probe.sanitize_document(load_export(given))
            meta = build(scope, inventory, document, "import", args.cluster)
            meta["input_name"] = given.name
        meta = write_dir(args.output, document, meta)
    except probe.Refused as exc:
        print(f"Kubernetes import refused: {exc}. The export must not contain Secrets or ConfigMap data; k8s_export.sh never "
              "requests them, so export again with it.", file=sys.stderr)
        return 1
    except (ValueError, KeyError, OSError) as exc:
        print(f"Kubernetes import stopped: {exc}", file=sys.stderr)
        return 1
    print(json.dumps({"status": meta["status"], "source": meta["source"], "evidence_id": "k0001", "output": str(args.output),
                      "kube_version": meta["kube_version"], "cluster": meta["binding"], "counts": meta["counts"], "removed": meta["removed"],
                      "limitations": meta["limitations"]}, ensure_ascii=False))
    if meta["source"] == "import":
        print("The run keeps only the sanitized copy; the export file itself still holds environment values. Delete it when the "
              "assessment no longer needs it.", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
