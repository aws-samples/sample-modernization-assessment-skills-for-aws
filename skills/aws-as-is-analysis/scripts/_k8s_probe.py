"""Fixed read-only Kubernetes export with the assessment's sanitizing rules. Python standard library only.

Two uses, one set of rules:
  - k8s_import.py imports this file and runs sanitize_document() on an export the person made with k8s_export.sh;
  - inspect_host.py --kubernetes sends this file through SSM Run Command (compressed, like the host probe). On the host it
    runs only `kubectl version -o json`, `kubectl config view --minify` (the server URL of the current context, nothing
    else) and `kubectl get <kind> -o json` for the kinds in KINDS, sanitizes the result there and prints one compressed
    JSON envelope, so nothing it strips ever leaves the host.

Sanitizing (before anything is stored or printed): every container `env[].value` is dropped (names and `valueFrom`
reference names stay), `metadata.managedFields`, the `kubectl.kubernetes.io/last-applied-configuration` annotation (only
its apiVersion is kept, as `moda.applied_api_version`) and annotation values longer than 256 characters are dropped,
`data`, `stringData` and `binaryData` are dropped wherever they occur, container state messages longer than 256 characters
are dropped, and container `command`/`args`, probe commands and headers are not kept. An object of kind Secret, or a
ConfigMap that carries data, makes the whole document invalid. Each kind is then reduced to the fields the review reads.
"""
import base64
from datetime import datetime, timezone
import hashlib
import json
import os
import re
import subprocess
import zlib

COLLECTOR = "moda-kubernetes-export-v1"
FORMAT = "moda-kubernetes-export/1"
# kubectl resource name -> object kind; the only kinds the export requests.
KINDS = (("namespaces", "Namespace"), ("deployments", "Deployment"), ("statefulsets", "StatefulSet"), ("daemonsets", "DaemonSet"),
         ("replicasets", "ReplicaSet"), ("pods", "Pod"), ("services", "Service"), ("ingresses", "Ingress"),
         ("horizontalpodautoscalers", "HorizontalPodAutoscaler"), ("poddisruptionbudgets", "PodDisruptionBudget"),
         ("networkpolicies", "NetworkPolicy"), ("resourcequotas", "ResourceQuota"), ("limitranges", "LimitRange"),
         ("serviceaccounts", "ServiceAccount"), ("nodes", "Node"))
KIND_OF = dict(KINDS)
LIST_OF = {kind: name for name, kind in KINDS}
CLUSTER_SCOPED = {"namespaces", "nodes"}
LAST_APPLIED = "kubectl.kubernetes.io/last-applied-configuration"
DATA_KEYS = ("data", "stringData", "binaryData")
MAX_TEXT = 256
PODS_PER_OWNER = 5
MAX_OUTPUT = 20000  # characters of the printed envelope; SSM returns at most 24,000 inline
PROBE_ENV = {"PATH": "/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin", "LANG": "C", "LC_ALL": "C"}


class Refused(ValueError):
    """The document holds something the assessment never stores (a Secret, a ConfigMap with data)."""


def short(value, limit=MAX_TEXT):
    return value if isinstance(value, str) and len(value) <= limit else None


def pick(source, keys):
    return {k: source[k] for k in keys if isinstance(source, dict) and source.get(k) is not None}


# ---- generic removal --------------------------------------------------------------------------------------------
def strip_data(value, counts):
    """Drop data/stringData/binaryData keys at any depth (ConfigMap, Secret or embedded objects)."""
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            if k in DATA_KEYS:
                counts["data_fields"] = counts.get("data_fields", 0) + 1
                continue
            out[k] = strip_data(v, counts)
        return out
    if isinstance(value, list):
        return [strip_data(v, counts) for v in value]
    return value


def check_kind(obj):
    kind = obj.get("kind") if isinstance(obj, dict) else None
    if kind == "Secret":
        raise Refused("secret_object_refused")
    if kind == "ConfigMap" and any(obj.get(k) for k in DATA_KEYS):
        raise Refused("configmap_with_data_refused")
    return kind


def metadata(meta, counts, extra=()):
    """name, namespace, labels, owner references and the annotations that survive the rules."""
    meta = meta if isinstance(meta, dict) else {}
    if "managedFields" in meta:
        counts["managed_fields"] = counts.get("managed_fields", 0) + 1
    out = pick(meta, ("name", "namespace", "creationTimestamp") + tuple(extra))
    if isinstance(meta.get("labels"), dict):
        out["labels"] = {str(k): str(v) for k, v in meta["labels"].items() if short(str(v)) is not None}
    annotations, applied = {}, None
    for k, v in (meta.get("annotations") or {}).items():
        if k == LAST_APPLIED:
            counts["last_applied"] = counts.get("last_applied", 0) + 1
            try:
                applied = (json.loads(v) or {}).get("apiVersion")
            except (TypeError, ValueError, AttributeError):
                applied = None
            continue
        if short(v) is None:
            counts["long_annotations"] = counts.get("long_annotations", 0) + 1
            continue
        annotations[str(k)] = v
    if annotations:
        out["annotations"] = annotations
    owners = [pick(o, ("kind", "name", "controller")) for o in meta.get("ownerReferences") or [] if isinstance(o, dict)]
    if owners:
        out["ownerReferences"] = owners
    return out, (applied if isinstance(applied, str) and len(applied) <= 80 else None)


# ---- per-kind reduction -----------------------------------------------------------------------------------------
def probe_facts(probe):
    if not isinstance(probe, dict):
        return None
    kind = next((k for k in ("httpGet", "tcpSocket", "grpc", "exec") if k in probe), None)
    out = {"type": kind or (probe["type"] if isinstance(probe.get("type"), str) else "other")}
    out.update(pick(probe, ("initialDelaySeconds", "periodSeconds", "timeoutSeconds", "failureThreshold", "successThreshold")))
    if kind == "httpGet":
        out.update(pick(probe["httpGet"], ("path", "port", "scheme")))
    elif kind in ("tcpSocket", "grpc"):
        out.update(pick(probe[kind], ("port",)))
    elif kind is None:
        out.update(pick(probe, ("path", "port", "scheme")))  # already reduced
    return out


def security_context(ctx, keys):
    out = pick(ctx, keys)
    if isinstance((ctx or {}).get("capabilities"), dict):
        out["capabilities"] = pick(ctx["capabilities"], ("add", "drop"))
    if isinstance((ctx or {}).get("seccompProfile"), dict):
        out["seccompProfile"] = pick(ctx["seccompProfile"], ("type",))
    return out


def container(c, counts):
    """A container as the review reads it: image, resources, probes, security context, env NAMES and references."""
    if not isinstance(c, dict):
        return None
    out = pick(c, ("name", "image", "imagePullPolicy"))
    if c.get("command") or c.get("args"):
        counts["commands"] = counts.get("commands", 0) + 1
    env = []
    for e in c.get("env") or []:
        if not isinstance(e, dict) or not e.get("name"):
            continue
        item = {"name": e["name"]}
        if "value" in e:
            counts["env_values"] = counts.get("env_values", 0) + 1
        ref = e.get("valueFrom") if isinstance(e.get("valueFrom"), dict) else None
        if ref:
            kept = {}
            for key, fields in (("secretKeyRef", ("name", "key", "optional")), ("configMapKeyRef", ("name", "key", "optional")),
                                ("fieldRef", ("fieldPath",)), ("resourceFieldRef", ("resource", "containerName"))):
                if isinstance(ref.get(key), dict):
                    kept[key] = pick(ref[key], fields)
            item["valueFrom"] = kept
        env.append(item)
    if env:
        out["env"] = env
    env_from = []
    for e in c.get("envFrom") or []:
        if isinstance(e, dict):
            env_from.append({k: pick(e[k], ("name", "optional")) for k in ("configMapRef", "secretRef") if isinstance(e.get(k), dict)})
    if env_from:
        out["envFrom"] = env_from
    resources = c.get("resources") if isinstance(c.get("resources"), dict) else {}
    out["resources"] = {k: {str(r): str(v) for r, v in (resources.get(k) or {}).items()} for k in ("requests", "limits") if resources.get(k)}
    for key in ("readinessProbe", "livenessProbe", "startupProbe"):
        facts = probe_facts(c.get(key))
        if facts:
            out[key] = facts
    ports = [pick(p, ("containerPort", "protocol", "name")) for p in c.get("ports") or [] if isinstance(p, dict)]
    if ports:
        out["ports"] = ports
    ctx = security_context(c.get("securityContext"), ("privileged", "allowPrivilegeEscalation", "runAsNonRoot", "runAsUser",
                                                       "runAsGroup", "readOnlyRootFilesystem"))
    if ctx:
        out["securityContext"] = ctx
    return out


def zone_terms(affinity):
    """topologyKeys of the pod anti-affinity terms (required and preferred)."""
    if isinstance((affinity or {}).get("podAntiAffinityTopologyKeys"), list):  # already reduced
        return [k for k in affinity["podAntiAffinityTopologyKeys"] if isinstance(k, str)]
    anti = (affinity or {}).get("podAntiAffinity") or {}
    keys = [t.get("topologyKey") for t in anti.get("requiredDuringSchedulingIgnoredDuringExecution") or [] if isinstance(t, dict)]
    keys += [(t.get("podAffinityTerm") or {}).get("topologyKey") for t in anti.get("preferredDuringSchedulingIgnoredDuringExecution") or [] if isinstance(t, dict)]
    return [k for k in keys if isinstance(k, str)]


def pod_spec(spec, counts, full=True):
    spec = spec if isinstance(spec, dict) else {}
    containers = [x for x in (container(c, counts) for c in spec.get("containers") or []) if x]
    if not full:
        return {"containers": [pick(c, ("name", "image")) for c in containers], **pick(spec, ("nodeName",))}
    out = {"containers": containers}
    init = [x for x in (container(c, counts) for c in spec.get("initContainers") or []) if x]
    if init:
        out["initContainers"] = init
    out.update(pick(spec, ("serviceAccountName", "automountServiceAccountToken", "hostNetwork", "hostPID", "hostIPC", "nodeName",
                           "priorityClassName", "runtimeClassName", "terminationGracePeriodSeconds")))
    if isinstance(spec.get("nodeSelector"), dict):
        out["nodeSelector"] = {str(k): str(v) for k, v in spec["nodeSelector"].items()}
    ctx = security_context(spec.get("securityContext"), ("runAsNonRoot", "runAsUser", "runAsGroup", "fsGroup"))
    if ctx:
        out["securityContext"] = ctx
    volumes = []
    for v in spec.get("volumes") or []:
        if not isinstance(v, dict):
            continue
        if isinstance(v.get("type"), str) and len(v) <= 3:  # already reduced
            kind = v["type"]
        else:
            kind = next((k for k in v if k != "name"), "unknown")
        item = {"name": v.get("name"), "type": kind}
        if kind == "hostPath":
            item["path"] = (v.get("hostPath") or {}).get("path") if isinstance(v.get("hostPath"), dict) else v.get("path")
        volumes.append(item)
    if volumes:
        out["volumes"] = volumes
    spread = [pick(t, ("topologyKey", "maxSkew", "whenUnsatisfiable")) for t in spec.get("topologySpreadConstraints") or [] if isinstance(t, dict)]
    if spread:
        out["topologySpreadConstraints"] = spread
    anti = zone_terms(spec.get("affinity"))
    if anti or (spec.get("affinity") or {}).get("nodeAffinity") or (spec.get("affinity") or {}).get("podAntiAffinityTopologyKeys") is not None:
        out["affinity"] = {"podAntiAffinityTopologyKeys": anti, "nodeAffinity": bool((spec.get("affinity") or {}).get("nodeAffinity"))}
    tolerations = [pick(t, ("key", "operator", "effect")) for t in spec.get("tolerations") or [] if isinstance(t, dict)]
    if tolerations:
        out["tolerations"] = tolerations
    return out


def selector(sel):
    if not isinstance(sel, dict):
        return None
    out = {}
    if isinstance(sel.get("matchLabels"), dict):
        out["matchLabels"] = {str(k): str(v) for k, v in sel["matchLabels"].items()}
    exprs = [pick(e, ("key", "operator", "values")) for e in sel.get("matchExpressions") or [] if isinstance(e, dict)]
    if exprs:
        out["matchExpressions"] = exprs
    return out


def message_status(state, counts):
    """{running|waiting|terminated: {reason, exitCode, message <= 256}} of a container status."""
    out = {}
    for key, value in (state or {}).items():
        if not isinstance(value, dict):
            continue
        item = pick(value, ("reason", "exitCode", "startedAt", "finishedAt"))
        if isinstance(value.get("message"), str):
            if len(value["message"]) <= MAX_TEXT:
                item["message"] = value["message"]
            else:
                counts["long_messages"] = counts.get("long_messages", 0) + 1
        out[key] = item
    return out


def rule_count(spec, direction):
    """Rules of a NetworkPolicy in one direction; idempotent, so a sanitized export sanitizes to itself."""
    key = direction + "Rules"
    if isinstance(spec.get(direction), list):
        return len(spec[direction])
    return spec[key] if isinstance(spec.get(key), int) and not isinstance(spec.get(key), bool) else 0


def reduce_object(obj, counts):
    """The sanitized, reduced form of one object; None for kinds the export does not keep."""
    kind = check_kind(obj)
    if kind not in LIST_OF:
        counts["dropped_kinds"] = counts.get("dropped_kinds", 0) + 1
        return None
    obj = strip_data(obj, counts)
    meta, applied = metadata(obj.get("metadata"), counts)
    spec = obj.get("spec") if isinstance(obj.get("spec"), dict) else {}
    status = obj.get("status") if isinstance(obj.get("status"), dict) else {}
    out = {"apiVersion": obj.get("apiVersion"), "kind": kind, "metadata": meta}
    moda = dict(obj.get("moda") or {}) if isinstance(obj.get("moda"), dict) else {}
    if applied:
        moda["applied_api_version"] = applied
    if moda.get("applied_api_version"):
        out["moda"] = {"applied_api_version": str(moda["applied_api_version"])[:80]}
    if kind in ("Deployment", "StatefulSet", "DaemonSet"):
        template = spec.get("template") if isinstance(spec.get("template"), dict) else {}
        tmeta, _ = metadata(template.get("metadata"), counts)
        out["spec"] = dict(pick(spec, ("replicas", "serviceName", "minReadySeconds", "podManagementPolicy")),
                           selector=selector(spec.get("selector")), template={"metadata": pick(tmeta, ("labels", "annotations")),
                                                                               "spec": pod_spec(template.get("spec"), counts)})
        for key in ("strategy", "updateStrategy"):
            if isinstance(spec.get(key), dict):
                out["spec"][key] = pick(spec[key], ("type",))
        out["status"] = pick(status, ("replicas", "readyReplicas", "availableReplicas", "updatedReplicas", "currentReplicas",
                                      "desiredNumberScheduled", "currentNumberScheduled", "numberReady", "numberAvailable"))
    elif kind == "ReplicaSet":
        out["metadata"] = pick(meta, ("name", "namespace", "ownerReferences"))  # owner mapping only
        out.pop("moda", None)
    elif kind == "Pod":
        owned = bool(meta.get("ownerReferences"))
        out["spec"] = pod_spec(spec, counts, full=not owned)
        statuses = []
        for s in status.get("containerStatuses") or []:
            if isinstance(s, dict):
                item = pick(s, ("name", "image", "imageID", "ready", "restartCount", "started"))
                for key in ("state", "lastState"):
                    if s.get(key):
                        item[key] = message_status(s[key], counts)
                statuses.append(item)
        out["status"] = dict(pick(status, ("phase", "qosClass")), containerStatuses=statuses)
    elif kind == "Service":
        out["spec"] = pick(spec, ("type", "loadBalancerClass", "externalTrafficPolicy", "internalTrafficPolicy", "loadBalancerSourceRanges",
                                  "sessionAffinity", "clusterIP"))
        if isinstance(spec.get("selector"), dict):
            out["spec"]["selector"] = {str(k): str(v) for k, v in spec["selector"].items()}
        out["spec"]["ports"] = [pick(p, ("name", "port", "targetPort", "protocol", "nodePort")) for p in spec.get("ports") or [] if isinstance(p, dict)]
        ingress = ((status.get("loadBalancer") or {}).get("ingress") or [])
        if ingress:
            out["status"] = {"loadBalancer": {"ingress": [pick(i, ("hostname", "ip")) for i in ingress if isinstance(i, dict)]}}
    elif kind == "Ingress":
        rules = []
        for r in spec.get("rules") or []:
            if isinstance(r, dict):
                paths = [{"path": p.get("path"), "pathType": p.get("pathType"),
                          "service": pick(((p.get("backend") or {}).get("service") or p.get("service") or {}), ("name",))}
                         for p in ((r.get("http") or {}).get("paths") or r.get("paths") or []) if isinstance(p, dict)]
                rules.append(dict(pick(r, ("host",)), paths=paths))
        out["spec"] = dict(pick(spec, ("ingressClassName",)), rules=rules, tls=[{"hosts": t.get("hosts") or []} for t in spec.get("tls") or [] if isinstance(t, dict)])
        ingress = ((status.get("loadBalancer") or {}).get("ingress") or [])
        if ingress:
            out["status"] = {"loadBalancer": {"ingress": [pick(i, ("hostname", "ip")) for i in ingress if isinstance(i, dict)]}}
    elif kind == "HorizontalPodAutoscaler":
        out["spec"] = dict(pick(spec, ("minReplicas", "maxReplicas", "targetCPUUtilizationPercentage")),
                           scaleTargetRef=pick(spec.get("scaleTargetRef"), ("apiVersion", "kind", "name")),
                           metrics=[dict(pick(m, ("type",)), resource=pick(m.get("resource"), ("name",))) for m in spec.get("metrics") or [] if isinstance(m, dict)])
        out["status"] = pick(status, ("currentReplicas", "desiredReplicas"))
    elif kind == "PodDisruptionBudget":
        out["spec"] = dict(pick(spec, ("minAvailable", "maxUnavailable", "unhealthyPodEvictionPolicy")), selector=selector(spec.get("selector")))
        out["status"] = pick(status, ("currentHealthy", "desiredHealthy", "disruptionsAllowed", "expectedPods"))
    elif kind == "NetworkPolicy":
        # rule counts only (the peers and ports stay out): enough to tell a default-deny policy from an allow
        out["spec"] = dict(pick(spec, ("policyTypes",)), podSelector=selector(spec.get("podSelector")) or {},
                           ingressRules=rule_count(spec, "ingress"), egressRules=rule_count(spec, "egress"))
    elif kind == "ResourceQuota":
        out["spec"] = {"hard": {str(k): str(v) for k, v in (spec.get("hard") or {}).items()}}
    elif kind == "LimitRange":
        out["spec"] = {"limits": [dict(pick(x, ("type",)), **{k: {str(r): str(v) for r, v in (x.get(k) or {}).items()}
                                                         for k in ("default", "defaultRequest", "max", "min") if x.get(k)})
                                  for x in spec.get("limits") or [] if isinstance(x, dict)]}
    elif kind == "ServiceAccount":
        out["metadata"] = pick(meta, ("name", "namespace", "annotations"))  # names and annotations only
        if isinstance(obj.get("automountServiceAccountToken"), bool):
            out["automountServiceAccountToken"] = obj["automountServiceAccountToken"]
        out.pop("moda", None)
    elif kind == "Node":
        out["metadata"] = pick(meta, ("name", "labels", "creationTimestamp"))
        out["spec"] = dict(pick(spec, ("providerID", "unschedulable")), taints=[pick(t, ("key", "effect")) for t in spec.get("taints") or [] if isinstance(t, dict)])
        ready = next((c.get("status") for c in status.get("conditions") or [] if isinstance(c, dict) and c.get("type") == "Ready"), status.get("ready"))
        out["status"] = {"nodeInfo": pick(status.get("nodeInfo"), ("kubeletVersion", "osImage", "containerRuntimeVersion", "architecture",
                                                                    "operatingSystem", "kernelVersion")),
                         "allocatable": {k: str(v) for k, v in (status.get("allocatable") or {}).items() if k in ("cpu", "memory", "pods")},
                         "ready": ready}
    elif kind == "Namespace":
        out["status"] = pick(status, ("phase",))
    return out


def items_of(value):
    """Items of a kubectl List (or a list of objects); anything else yields nothing."""
    if isinstance(value, dict):
        return [i for i in value.get("items") or [] if isinstance(i, dict)]
    if isinstance(value, list):
        return [i for i in value if isinstance(i, dict)]
    return []


def limit_pods(pods, per_owner):
    """Pods of the same controller run the same template: keep `per_owner` of each, and every pod without an owner."""
    seen, out = {}, []
    for p in pods:
        owners = (p.get("metadata") or {}).get("ownerReferences") or []
        key = (p["metadata"].get("namespace"), owners[0].get("kind"), owners[0].get("name")) if owners else None
        if key is not None:
            seen[key] = seen.get(key, 0) + 1
            if seen[key] > per_owner:
                continue
        out.append(p)
    return out


def server_host(server):
    """The host of the API server URL (https://ABC.gr7.us-east-1.eks.amazonaws.com -> ABC.gr7...); nothing else is kept."""
    match = re.match(r"^\s*https?://([A-Za-z0-9.-]{1,253})(?::\d+)?(?:/.*)?$", str(server or ""))
    return match.group(1).lower() if match else None


def kube_version(version):
    server = (version or {}).get("serverVersion") if isinstance(version, dict) else None
    if isinstance(server, dict):
        git = str(server.get("gitVersion") or "")
        minor = re.sub(r"\D", "", str(server.get("minor") or ""))
        major = re.sub(r"\D", "", str(server.get("major") or ""))
        return {"git_version": git[:60], "minor": f"{major}.{minor}" if major and minor else (re.match(r"v?(\d+\.\d+)", git) or [None, None])[1]}
    if isinstance(version, dict) and version.get("minor"):
        return {"git_version": str(version.get("git_version") or "")[:60], "minor": str(version["minor"])}
    return None


def sanitize_document(doc, per_owner=PODS_PER_OWNER):
    """The stored export: reduced lists per kind, the server host, the Kubernetes version and what was removed.
    Accepts the export format (lists by kind), a kubectl List (`kind: List`) or an already sanitized document."""
    if not isinstance(doc, dict):
        raise ValueError("export_must_be_a_json_object")
    counts = {}
    if doc.get("kind") == "List":
        buckets = {}
        for item in items_of(doc):
            buckets.setdefault(LIST_OF.get(item.get("kind"), "_other"), []).append(item)
        lists = buckets
    elif isinstance(doc.get("lists"), dict):
        lists = doc["lists"]
    elif isinstance(doc.get("kinds"), dict):
        lists = doc["kinds"]
    else:
        raise ValueError("export_format_not_recognised")
    out = {}
    for name, value in lists.items():
        if name == "secrets" and items_of(value):
            raise Refused("secret_object_refused")
        for item in items_of(value):
            if not item.get("kind") and name in KIND_OF:
                item = dict(item, kind=KIND_OF[name])
            elif not item.get("kind") and name == "configmaps":
                item = dict(item, kind="ConfigMap")
            reduced = reduce_object(item, counts)
            if reduced is None:
                continue
            out.setdefault(LIST_OF[reduced["kind"]], []).append(reduced)
    if "pods" in out:
        out["pods"] = limit_pods(out["pods"], per_owner)
    errors = {}
    for name, value in (doc.get("errors") or {}).items():
        if name in KIND_OF or name in ("version", "server"):
            errors[name] = str(value)[:60]
    for name in list(lists):
        if name in KIND_OF and lists[name] is None and name not in errors:
            errors[name] = "not exported"
    cluster = doc.get("cluster") if isinstance(doc.get("cluster"), dict) else {}
    host = server_host(doc.get("server")) or server_host(f"https://{cluster.get('server_host')}" if isinstance(cluster.get("server_host"), str) else None)
    name = cluster.get("name") if isinstance(cluster.get("name"), str) else doc.get("cluster_name")
    return {"schema_version": "1.0", "collector": COLLECTOR, "exported_at": str(doc.get("exported_at") or "")[:40] or None,
            "cluster": {"server_host": host, "name": str(name)[:100] if isinstance(name, str) and name.strip() else None},
            "kube_version": kube_version(doc.get("kube_version") or doc.get("version")),
            "kinds": {name: out.get(name, []) for name, _ in KINDS if name in out or name in lists},
            "errors": errors, "removed": counts}


# ---- host side (run through SSM Run Command) -----------------------------------------------------------------------
def kubectl(args, config, timeout=30):
    env = dict(PROBE_ENV)
    kubeconfig = config.get("kubeconfig")
    if kubeconfig:
        env["KUBECONFIG"] = kubeconfig
        home = os.path.dirname(os.path.dirname(kubeconfig)) if os.path.basename(os.path.dirname(kubeconfig)) == ".kube" else "/root"
        env["HOME"] = home
    else:
        env["HOME"] = "/root"
    argv = ["kubectl"] + (["--context", config["context"]] if config.get("context") else []) + list(args)
    try:
        result = subprocess.run(argv, capture_output=True, text=True, env=env, timeout=timeout)  # nosec B603 B607 - fixed argv
    except (OSError, subprocess.SubprocessError):
        return None, "kubectl_unavailable_or_timeout"
    if result.returncode:
        reason = "forbidden" if "forbidden" in result.stderr.lower() else "unauthorized" if "unauthorized" in result.stderr.lower() else f"exit_{result.returncode}"
        return None, reason
    return result.stdout, None


def export(config):
    """The fixed export on the host; returns the raw document in the export format (sanitized afterwards)."""
    doc = {"format": FORMAT, "tool": "_k8s_probe.py", "exported_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
           "lists": {}, "errors": {}}
    text, error = kubectl(["version", "-o", "json", "--request-timeout=20s"], config)
    try:
        doc["version"] = json.loads(text) if text else None
    except ValueError:
        doc["version"], error = None, "unparseable"
    if error:
        doc["errors"]["version"] = error
    text, error = kubectl(["config", "view", "--minify", "-o", "jsonpath={.clusters[0].cluster.server}"], config)
    doc["server"] = (text or "").strip()[:300]
    for name, _ in KINDS:
        args = ["get", name] + ([] if name in CLUSTER_SCOPED else ["-A"]) + ["-o", "json", "--request-timeout=20s"]
        text, error = kubectl(args, config)
        if error:
            doc["lists"][name], doc["errors"][name] = None, error
            continue
        try:
            doc["lists"][name] = json.loads(text)
        except ValueError:
            doc["lists"][name], doc["errors"][name] = None, "unparseable"
    return doc


def envelope(document):
    body = json.dumps(document, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode()
    return {"collector": COLLECTOR, "encoding": "zlib+base64", "sha256": hashlib.sha256(body).hexdigest(),
            "payload": base64.b64encode(zlib.compress(body, 9)).decode()}


def probe(config):
    """Export, sanitize on the host and fit the envelope into the SSM inline output (fewer pods per controller first)."""
    raw = export(config)
    if all(v is None for v in raw["lists"].values()):
        return {"collector": COLLECTOR, "status": "failed", "limitations": sorted(set(raw["errors"].values()))[:5]}
    for per_owner in (PODS_PER_OWNER, 1, 0):
        document = sanitize_document(raw, per_owner=per_owner)
        limitations = [f"{k}: {v}" for k, v in sorted(document["errors"].items())]
        if per_owner < PODS_PER_OWNER:
            limitations.append(f"output_size_limit: pods kept per controller {per_owner}")
        result = dict(envelope(document), status="partial" if limitations else "observed", limitations=limitations)
        if len(json.dumps(result)) <= MAX_OUTPUT:
            return result
    return {"collector": COLLECTOR, "status": "failed", "limitations": ["output_size_limit: export too large for SSM inline output; use the import mode"]}


if __name__ == "__main__":
    try:
        CONFIG  # noqa: B018 - defined by the lines inspect_host.kubernetes_payload() prepends to this file
    except NameError:
        CONFIG = {}
    print(json.dumps(probe(CONFIG), ensure_ascii=True))
