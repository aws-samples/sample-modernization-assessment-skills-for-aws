"""Kubernetes workload checks: read the sanitized export the run imported (evidence k0001, service `kubernetes`, written by
aws-as-is-analysis k8s_import.py) and judge the user workloads. No AWS call, no Kubernetes call. Without that evidence
nothing here runs, so older runs and runs without the `k8s` start option produce exactly what they did before.

User workloads are Deployments, StatefulSets, DaemonSets and pods without a controller outside the system namespaces
(kube-system, kube-public, kube-node-lease) and the add-on namespaces (amazon-cloudwatch, aws-observability, ...), unless
scope.json lists a namespace in kubernetes_inspection.include_namespaces. Each rule yields one check per cluster that names
the workloads it concerns; 04-review/kubernetes.json records the facts per workload and the findings that name it.

  K8S_SINGLE_REPLICA        Reliability   WARN MEDIUM: a Deployment or StatefulSet with one replica (and no HPA minimum above 1)
  K8S_DISRUPTION_BUDGET     Reliability   WARN LOW: a multi-replica Deployment or StatefulSet that no PodDisruptionBudget selects
  K8S_HEALTH_PROBES         Reliability   WARN MEDIUM: a container of a workload behind a Service without a readiness probe;
                                          WARN LOW: other containers without a readiness or liveness probe
  K8S_ZONE_SPREAD           Reliability   WARN LOW: a multi-replica workload without zone topology spread or zone anti-affinity
                                          while the nodes span several zones; NOT_APPLICABLE when they run in one zone
  K8S_RESOURCE_REQUESTS     Cost Optimization  WARN MEDIUM: containers without CPU or memory requests (limits and LimitRange
                                          defaults count, as the API server applies them)
  K8S_MEMORY_LIMITS         Performance Efficiency  WARN LOW: containers without a memory limit
  K8S_AUTOSCALING           Performance Efficiency  WARN LOW: a multi-replica Deployment or StatefulSet no HPA targets
  K8S_PRIVILEGED_CONTAINER  Security      FAIL HIGH: a privileged container or a hostPath volume in a user workload
  K8S_HOST_NAMESPACE        Security      WARN MEDIUM: hostNetwork, hostPID or hostIPC
  K8S_PRIVILEGE_ESCALATION  Security      WARN MEDIUM: allowPrivilegeEscalation set to true; WARN LOW: not set to false (the
                                          default allows it unless the container drops CAP_SYS_ADMIN and is not privileged)
  K8S_CAPABILITIES_DROP     Security      WARN LOW: containers that do not drop ALL Linux capabilities
  K8S_SECCOMP_PROFILE       Security      WARN LOW: containers without a RuntimeDefault or Localhost seccomp profile (pod or
                                          container securityContext)
  K8S_READONLY_ROOT_FS      Security      WARN LOW: containers whose root file system is writable (the restricted Pod Security
                                          Standard does not check this)
  K8S_SERVICE_ACCOUNT_TOKEN Security      WARN LOW: pods that mount a Kubernetes API token although neither the pod nor its
                                          ServiceAccount sets automountServiceAccountToken: false
  K8S_DEFAULT_SERVICE_ACCOUNT Security    WARN LOW: workloads that run as the namespace's default ServiceAccount
  K8S_POD_SECURITY_ADMISSION Security     WARN MEDIUM: application namespaces without a pod-security.kubernetes.io/enforce label
                                          of baseline or restricted
  K8S_NAMESPACE_QUOTA       Reliability   WARN LOW: application namespaces without a ResourceQuota or a LimitRange
  K8S_RUN_AS_NON_ROOT       Security      WARN MEDIUM: runAsUser 0 or runAsNonRoot false; WARN LOW: neither runAsNonRoot nor a
                                          non-zero runAsUser is set (the image's user decides, root unless it sets USER)
  K8S_IMAGE_TAG             Security      WARN LOW: images referenced by `latest` or without a tag or digest
  K8S_IMAGE_REGISTRY        Security      WARN LOW: images pulled from public registries outside Amazon ECR
  K8S_LOAD_BALANCER_SCHEME  Security      WARN MEDIUM: a Service of type LoadBalancer that is internet-facing (annotation or the
                                          matching load balancer in the inventory) or carries no internal annotation
  K8S_NETWORK_POLICY        Security      WARN LOW: a namespace with user workloads and no NetworkPolicy, or policies but none
                                          that denies ingress by default (an empty podSelector with Ingress and no ingress rule)
  K8S_REMOVED_API_VERSION   Operational Excellence  WARN MEDIUM: objects whose manifest (the apiVersion of the last
                                          `kubectl apply`) or served version is removed in the cluster's version or the next
                                          minor (assets/lifecycle-tables.json kubernetes_removed_apis); EKS upgrade insights
                                          judge API calls, this judges the manifests

A kind the export could not read (forbidden, failed) makes the rules that need it UNKNOWN rather than WARN.
"""
import importlib.util
import json
from pathlib import Path
import re

HERE = Path(__file__).resolve().parent
TABLES = json.loads((HERE.parent / "assets/lifecycle-tables.json").read_text(encoding="utf-8"))
REMOVED = TABLES.get("kubernetes_removed_apis") or {"apis": []}
OPERATION = "kubectl-get-export"
RULES = ("K8S_SINGLE_REPLICA", "K8S_DISRUPTION_BUDGET", "K8S_HEALTH_PROBES", "K8S_ZONE_SPREAD", "K8S_RESOURCE_REQUESTS", "K8S_MEMORY_LIMITS",
         "K8S_AUTOSCALING", "K8S_PRIVILEGED_CONTAINER", "K8S_HOST_NAMESPACE", "K8S_PRIVILEGE_ESCALATION", "K8S_RUN_AS_NON_ROOT",
         "K8S_IMAGE_TAG", "K8S_IMAGE_REGISTRY", "K8S_LOAD_BALANCER_SCHEME", "K8S_NETWORK_POLICY", "K8S_REMOVED_API_VERSION",
         "K8S_CAPABILITIES_DROP", "K8S_SECCOMP_PROFILE", "K8S_READONLY_ROOT_FS", "K8S_SERVICE_ACCOUNT_TOKEN", "K8S_DEFAULT_SERVICE_ACCOUNT",
         "K8S_POD_SECURITY_ADMISSION", "K8S_NAMESPACE_QUOTA")
PSA_ENFORCE = "pod-security.kubernetes.io/enforce"
ZONE_KEYS = {"topology.kubernetes.io/zone", "failure-domain.beta.kubernetes.io/zone"}
PUBLIC_REGISTRIES = {"docker.io", "registry-1.docker.io", "index.docker.io", "quay.io", "ghcr.io", "gcr.io", "registry.k8s.io", "k8s.gcr.io",
                     "mcr.microsoft.com", "registry.gitlab.com", "docker.elastic.co", "nvcr.io"}
SCHEME = "service.beta.kubernetes.io/aws-load-balancer-scheme"
INTERNAL = "service.beta.kubernetes.io/aws-load-balancer-internal"
EKS_BP = "https://docs.aws.amazon.com/eks/latest/best-practices/"
URL = {
    "application": EKS_BP + "application.html", "pod_security": EKS_BP + "pod-security.html", "network": EKS_BP + "network-security.html",
    "image": EKS_BP + "image-security.html", "cost": EKS_BP + "cost-opt-compute.html", "karpenter": EKS_BP + "karpenter.html",
    "upgrades": EKS_BP + "cluster-upgrades.html", "nlb": "https://docs.aws.amazon.com/eks/latest/userguide/network-load-balancing.html",
    "hpa": "https://docs.aws.amazon.com/eks/latest/userguide/horizontal-pod-autoscaler.html",
    "pdb": "https://kubernetes.io/docs/concepts/workloads/pods/disruptions/",
    "spread": "https://kubernetes.io/docs/concepts/scheduling-eviction/topology-spread-constraints/",
    "resources": "https://kubernetes.io/docs/concepts/configuration/manage-resources-containers/",
    "probes": "https://kubernetes.io/docs/tasks/configure-pod-container/configure-liveness-readiness-startup-probes/",
    "pss": "https://kubernetes.io/docs/concepts/security/pod-security-standards/",
    "netpol": "https://kubernetes.io/docs/concepts/services-networking/network-policies/",
    "psa": "https://kubernetes.io/docs/concepts/security/pod-security-admission/",
    "seccomp": "https://kubernetes.io/docs/tutorials/security/seccomp/",
    "sa_token": "https://kubernetes.io/docs/tasks/configure-pod-container/configure-service-account/",
    "quota": "https://kubernetes.io/docs/concepts/policy/resource-quotas/",
    "images": "https://kubernetes.io/docs/concepts/containers/images/",
    "deprecation": "https://kubernetes.io/docs/reference/using-api/deprecation-guide/",
}
_IMPORT = None


def importer():
    """aws-as-is-analysis k8s_import.py: the namespace rules and workload reading the import and the supplement use too."""
    global _IMPORT
    if _IMPORT is None:
        spec = importlib.util.spec_from_file_location("review_k8s_import", HERE.parents[1] / "aws-as-is-analysis/scripts/k8s_import.py")
        _IMPORT = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(_IMPORT)
    return _IMPORT


def plain(items, limit=5):
    items = list(dict.fromkeys(str(i) for i in items if i))
    more = len(items) - limit
    items = items[:limit] + ([f"{more} more"] if more > 0 else [])
    if len(items) < 2:
        return items[0] if items else ""
    return ", ".join(items[:-1]) + " and " + items[-1]


def image_parts(image):
    """(registry, repository path, tag, digest) of an image reference; Docker Hub when no registry is named."""
    image = str(image or "")
    digest = image.split("@", 1)[1] if "@" in image else None
    name = image.split("@", 1)[0]
    tag = None
    if ":" in name.rsplit("/", 1)[-1]:
        name, tag = name.rsplit(":", 1)
    parts = name.split("/", 1)
    if len(parts) == 2 and ("." in parts[0] or ":" in parts[0] or parts[0] == "localhost"):
        return parts[0].lower(), parts[1], tag, digest
    return "docker.io", name if "/" in name else f"library/{name}", tag, digest


def short_image(image):
    """An image as the observation names it: an ECR image without its registry host, anything else as written."""
    registry, path, tag, digest = image_parts(image)
    if ".dkr.ecr." not in registry:
        return str(image)
    return f"{path}@{digest[:19]}" if digest else f"{path}:{tag or 'latest'}"


def exports(evidence, scoped):
    """(record, sanitized document, bound eks.cluster id or None) of every Kubernetes export in the snapshot whose cluster
    is in scope (an export bound to no inventory cluster is judged with its own name)."""
    out = []
    for call in evidence.records("kubernetes", OPERATION):
        data = evidence.data(call)
        if not isinstance(data, dict):
            continue
        bound = next(iter(call.get("resource_ids") or []), None)
        if bound and scoped is not None and bound not in scoped:
            continue
        out.append((call, data, bound))
    return out


def include_namespaces(run_scope):
    return list((run_scope or {}).get("kubernetes_namespaces") or [])


# ---- facts ------------------------------------------------------------------------------------------------------
def quantity(value):
    return value not in (None, "", "0")


def limit_defaults(document, ns):
    """(defaultRequest, default) of the Container LimitRanges of a namespace; the API server applies them at admission."""
    request, limit = {}, {}
    for lr in importer().items(document, "limitranges"):
        if (lr.get("metadata") or {}).get("namespace") != ns:
            continue
        for item in (lr.get("spec") or {}).get("limits") or []:
            if item.get("type") == "Container":
                request.update(item.get("defaultRequest") or {})
                limit.update(item.get("default") or {})
    return request, limit


def selects(selector, labels):
    """Whether a label selector (matchLabels and matchExpressions) selects pods with these labels."""
    if not isinstance(selector, dict):
        return False
    if not selector:
        return True  # policy/v1: an empty selector selects every pod in the namespace
    for k, v in (selector.get("matchLabels") or {}).items():
        if labels.get(k) != v:
            return False
    for e in selector.get("matchExpressions") or []:
        key, op, values = e.get("key"), e.get("operator"), e.get("values") or []
        if (op == "In" and labels.get(key) not in values) or (op == "NotIn" and labels.get(key) in values) or \
           (op == "Exists" and key not in labels) or (op == "DoesNotExist" and key in labels):
            return False
    return True


def node_facts(document):
    k8s = importer()
    nodes = k8s.items(document, "nodes")
    zones, arch, types, capacity, managed, kubelets = {}, {}, {}, {}, {}, set()
    for n in nodes:
        labels = (n.get("metadata") or {}).get("labels") or {}
        zone = labels.get("topology.kubernetes.io/zone") or labels.get("failure-domain.beta.kubernetes.io/zone")
        if zone:
            zones[zone] = zones.get(zone, 0) + 1
        a = labels.get("kubernetes.io/arch") or ((n.get("status") or {}).get("nodeInfo") or {}).get("architecture")
        if a:
            arch[a] = arch.get(a, 0) + 1
        t = labels.get("node.kubernetes.io/instance-type") or labels.get("beta.kubernetes.io/instance-type")
        if t:
            types[t] = types.get(t, 0) + 1
        c = labels.get("eks.amazonaws.com/capacityType") or labels.get("karpenter.sh/capacity-type")
        if c:
            capacity[c.upper()] = capacity.get(c.upper(), 0) + 1
        how = ("Fargate" if labels.get("eks.amazonaws.com/compute-type") == "fargate" else
               "EKS Auto Mode" if labels.get("eks.amazonaws.com/compute-type") == "auto" else
               "Karpenter" if labels.get("karpenter.sh/nodepool") else
               f"node group {labels['eks.amazonaws.com/nodegroup']}" if labels.get("eks.amazonaws.com/nodegroup") else "self-managed or unlabelled")
        managed[how] = managed.get(how, 0) + 1
        version = ((n.get("status") or {}).get("nodeInfo") or {}).get("kubeletVersion")
        if version:
            kubelets.add(version)
    return {"count": len(nodes), "ready": sum(1 for n in nodes if (n.get("status") or {}).get("ready") == "True"), "zones": dict(sorted(zones.items())),
            "architectures": arch, "instance_types": types, "capacity_types": capacity, "managed_by": managed, "kubelet_versions": sorted(kubelets)}


def container_facts(c, pod, defaults):
    request_default, limit_default = defaults
    resources = c.get("resources") or {}
    requests, limits = resources.get("requests") or {}, resources.get("limits") or {}
    def requested(name):
        return quantity(requests.get(name)) or quantity(limits.get(name)) or quantity(request_default.get(name)) or quantity(limit_default.get(name))
    ctx, pctx = c.get("securityContext") or {}, pod.get("securityContext") or {}
    user = ctx.get("runAsUser", pctx.get("runAsUser"))
    non_root = ctx.get("runAsNonRoot", pctx.get("runAsNonRoot"))
    root = "explicit" if user == 0 or non_root is False else ("ok" if non_root is True or (isinstance(user, int) and user > 0) else "unset")
    seccomp = ((ctx.get("seccompProfile") or {}).get("type") or (pctx.get("seccompProfile") or {}).get("type"))
    drops = [str(d).upper() for d in ((ctx.get("capabilities") or {}).get("drop") or [])]
    return {"name": c.get("name"), "image": c.get("image"), "cpu_request": requested("cpu"), "memory_request": requested("memory"),
            "memory_limit": quantity(limits.get("memory")) or quantity(limit_default.get("memory")),
            "readiness": bool(c.get("readinessProbe")), "liveness": bool(c.get("livenessProbe")),
            "privileged": ctx.get("privileged") is True, "escalation": ctx.get("allowPrivilegeEscalation") is True, "root": root,
            "escalation_unset": ctx.get("allowPrivilegeEscalation") is not False and ctx.get("allowPrivilegeEscalation") is not True,
            "seccomp": seccomp in ("RuntimeDefault", "Localhost"), "drop_all": "ALL" in drops, "readonly_root": ctx.get("readOnlyRootFilesystem") is True}


def facts(call, document, cluster, run_scope, resources):
    """The Kubernetes facts of one export (one entry of 04-review/kubernetes.json)."""
    k8s = importer()
    include = include_namespaces(run_scope)
    errors = document.get("errors") or {}
    kinds = document.get("kinds") or {}

    def readable(name):
        return name in kinds and name not in errors
    services = k8s.items(document, "services")
    hpas = k8s.items(document, "horizontalpodautoscalers")
    pdbs = k8s.items(document, "poddisruptionbudgets")
    accounts = {((s.get("metadata") or {}).get("namespace"), (s.get("metadata") or {}).get("name")): (s.get("metadata") or {}).get("annotations") or {}
                for s in k8s.items(document, "serviceaccounts")}
    account_automount = {((s.get("metadata") or {}).get("namespace"), (s.get("metadata") or {}).get("name")): s.get("automountServiceAccountToken")
                         for s in k8s.items(document, "serviceaccounts")}
    nodes = node_facts(document)
    rows = []
    for w in k8s.workloads(document, include):
        ns, spec = w["namespace"], w["pod_spec"]
        defaults = limit_defaults(document, ns)
        main = [container_facts(c, spec, defaults) for c in k8s.containers(spec, init=False)]
        init = [container_facts(c, spec, defaults) for c in spec.get("initContainers") or []]
        hpa = next((h for h in hpas if (h.get("metadata") or {}).get("namespace") == ns
                    and ((h.get("spec") or {}).get("scaleTargetRef") or {}).get("kind") == w["kind"]
                    and ((h.get("spec") or {}).get("scaleTargetRef") or {}).get("name") == w["name"]), None)
        pdb = next((p for p in pdbs if (p.get("metadata") or {}).get("namespace") == ns and selects((p.get("spec") or {}).get("selector"), w["labels"])), None)
        served = [s["metadata"]["name"] for s in services if (s.get("metadata") or {}).get("namespace") == ns and (s.get("spec") or {}).get("selector")
                  and selects({"matchLabels": s["spec"]["selector"]}, w["labels"])]
        keys = {t.get("topologyKey") for t in spec.get("topologySpreadConstraints") or []} | set((spec.get("affinity") or {}).get("podAntiAffinityTopologyKeys") or [])
        account = spec.get("serviceAccountName") or "default"
        desired = w["desired"] if isinstance(w["desired"], int) else (1 if w["kind"] in ("Deployment", "StatefulSet", "Pod") else None)
        volumes = [v for v in spec.get("volumes") or [] if v.get("type") == "hostPath"]
        rows.append({
            "key": w["key"], "kind": w["kind"], "namespace": ns, "name": w["name"], "desired": desired, "ready": w["ready"],
            "images": sorted({c["image"] for c in main + init if c.get("image")}), "containers": len(main),
            "requests": "all" if all(c["cpu_request"] and c["memory_request"] for c in main) else ("none" if not any(c["cpu_request"] or c["memory_request"] for c in main) else "some"),
            "requests_missing": [c["name"] for c in main if not (c["cpu_request"] and c["memory_request"])],
            "memory_limits": "all" if all(c["memory_limit"] for c in main) else ("none" if not any(c["memory_limit"] for c in main) else "some"),
            "limits_missing": [c["name"] for c in main if not c["memory_limit"]],
            "readiness_missing": [c["name"] for c in main if not c["readiness"]], "liveness_missing": [c["name"] for c in main if not c["liveness"]],
            "served_by": served, "hpa": (hpa or {}).get("metadata", {}).get("name"), "hpa_min": ((hpa or {}).get("spec") or {}).get("minReplicas"),
            "hpa_max": ((hpa or {}).get("spec") or {}).get("maxReplicas"), "pdb": (pdb or {}).get("metadata", {}).get("name"),
            "zone_spread": bool(keys & ZONE_KEYS), "service_account": account,
            "irsa": bool(accounts.get((ns, account), {}).get("eks.amazonaws.com/role-arn")),
            "node_selector_arch": (spec.get("nodeSelector") or {}).get("kubernetes.io/arch"),
            "privileged": [c["name"] for c in main + init if c["privileged"]], "host_path": [v.get("path") or v.get("name") for v in volumes],
            "host_namespaces": [k for k in ("hostNetwork", "hostPID", "hostIPC") if spec.get(k) is True],
            "escalation": [c["name"] for c in main + init if c["escalation"]],
            "escalation_unset": [c["name"] for c in main + init if c["escalation_unset"] and not c["privileged"]],
            "capabilities_kept": [c["name"] for c in main + init if not c["drop_all"]],
            "seccomp_missing": [c["name"] for c in main + init if not c["seccomp"]],
            "writable_root": [c["name"] for c in main if not c["readonly_root"]],
            "token_mounted": spec.get("automountServiceAccountToken") is not False and account_automount.get((ns, account)) is not False,
            "root_explicit": [c["name"] for c in main if c["root"] == "explicit"], "root_unset": [c["name"] for c in main if c["root"] == "unset"],
            "applied_api_version": (w["object"].get("moda") or {}).get("applied_api_version"), "finding_ids": []})
    namespaces = []
    netpols = k8s.items(document, "networkpolicies")
    quotas, ranges = k8s.items(document, "resourcequotas"), k8s.items(document, "limitranges")
    names = sorted({(n.get("metadata") or {}).get("name") for n in k8s.items(document, "namespaces")} | {r["namespace"] for r in rows})
    for ns in [n for n in names if n]:
        count = lambda objs: sum(1 for o in objs if (o.get("metadata") or {}).get("namespace") == ns)  # noqa: E731
        ns_obj = next((n for n in k8s.items(document, "namespaces") if (n.get("metadata") or {}).get("name") == ns), {})
        labels = (ns_obj.get("metadata") or {}).get("labels") or {}
        policies = [o for o in netpols if (o.get("metadata") or {}).get("namespace") == ns]
        deny = any(not ((o.get("spec") or {}).get("podSelector") or {}).get("matchLabels") and not ((o.get("spec") or {}).get("podSelector") or {}).get("matchExpressions")
                   and "Ingress" in ((o.get("spec") or {}).get("policyTypes") or ["Ingress"]) and (o.get("spec") or {}).get("ingressRules") == 0 for o in policies)
        namespaces.append({"name": ns, "user": k8s.user_namespace(ns, include), "workloads": sum(1 for r in rows if r["namespace"] == ns),
                           "network_policies": count(netpols), "resource_quotas": count(quotas), "limit_ranges": count(ranges),
                           "default_deny": deny if all("ingressRules" in (o.get("spec") or {}) for o in policies) else None,
                           "pod_security": {k.rsplit("/", 1)[-1]: v for k, v in labels.items() if k.startswith("pod-security.kubernetes.io/")} if ns_obj else None})
    lbs = {str((r.get("attributes") or {}).get("DNSName") or "").lower(): r for r in resources if r["type"] in ("elbv2.load-balancer", "elb.load-balancer")}
    balancers = []
    for s in services:
        meta, spec = s.get("metadata") or {}, s.get("spec") or {}
        if spec.get("type") != "LoadBalancer" or not k8s.user_namespace(meta.get("namespace") or "default", include):
            continue
        notes = meta.get("annotations") or {}
        hostnames = [str(i.get("hostname") or "").lower() for i in ((s.get("status") or {}).get("loadBalancer") or {}).get("ingress") or []]
        matched = next((lbs[h] for h in hostnames if h in lbs), None)
        observed = (matched["attributes"].get("Scheme") if matched else None)
        if observed:
            scheme, basis = observed, "load balancer in the inventory"
        elif str(notes.get(SCHEME, "")).lower() in ("internal", "internet-facing"):
            scheme, basis = str(notes[SCHEME]).lower(), f"annotation {SCHEME}"
        elif str(notes.get(INTERNAL, "")).lower() in ("true", "0.0.0.0/0"):
            scheme, basis = "internal", f"annotation {INTERNAL}"
        else:
            scheme, basis = "not declared", "no internal annotation"
        balancers.append({"namespace": meta.get("namespace"), "name": meta.get("name"), "scheme": scheme, "basis": basis,
                          "load_balancer": matched["id"] if matched else None, "class": spec.get("loadBalancerClass"),
                          "source_ranges": spec.get("loadBalancerSourceRanges") or []})
    ingresses = []
    for i in k8s.items(document, "ingresses"):
        meta = i.get("metadata") or {}
        if k8s.user_namespace(meta.get("namespace") or "default", include):
            ingresses.append({"namespace": meta.get("namespace"), "name": meta.get("name"), "class": (i.get("spec") or {}).get("ingressClassName"),
                              "scheme": (meta.get("annotations") or {}).get("alb.ingress.kubernetes.io/scheme")})
    version = (document.get("kube_version") or {}).get("minor") or ((cluster or {}).get("attributes") or {}).get("version")
    label = (cluster or {}).get("name") or (document.get("cluster") or {}).get("name") or (document.get("cluster") or {}).get("server_host") or "the cluster"
    return {"evidence_id": call["id"], "source": (call.get("kubernetes") or {}).get("source") or (call.get("arguments") or ["import"])[0],
            "cluster": {"resource_id": (cluster or {}).get("id"), "label": label, "server_host": (document.get("cluster") or {}).get("server_host")},
            "kube_version": str(version) if version else None, "exported_at": document.get("exported_at"), "nodes": nodes,
            "namespaces": namespaces, "skipped_namespaces": [n["name"] for n in namespaces if not n["user"]], "workloads": rows,
            "load_balancer_services": balancers, "ingresses": ingresses,
            "unreadable": sorted(errors), "limitations": [f"{k}: {v}" for k, v in sorted(errors.items())], "readable": {k: readable(k) for k in kinds},
            "rule_workloads": {}}


# ---- rules ------------------------------------------------------------------------------------------------------
def next_minor(version):
    match = re.match(r"^(\d+)\.(\d+)", str(version or ""))
    return (int(match.group(1)), int(match.group(2)) + 1) if match else None


def removed_hits(document, include, version):
    """(object label, kind, api version, removed in, replacement, where) for objects of user namespaces whose manifest or
    served apiVersion is no longer served in the cluster's version or the next minor."""
    k8s = importer()
    limit = next_minor(version)
    table = {(a["api"], a["kind"]): a for a in REMOVED.get("apis") or []}
    hits, applied = [], 0
    if not limit:
        return hits, applied
    for name, _ in k8s.probe.KINDS:
        for obj in k8s.items(document, name):
            meta = obj.get("metadata") or {}
            ns = meta.get("namespace")
            if ns and not k8s.user_namespace(ns, include):
                continue
            for where, api in (("manifest", (obj.get("moda") or {}).get("applied_api_version")), ("served", obj.get("apiVersion"))):
                if where == "manifest" and api:
                    applied += 1
                entry = table.get((api, obj.get("kind")))
                if entry and tuple(int(x) for x in entry["removed_in"].split(".")) <= limit:
                    hits.append((f"{ns + '/' if ns else ''}{meta.get('name')}", obj.get("kind"), api, entry["removed_in"], entry["replacement"], where))
                    break
    return hits, applied


def evaluate(emit, resources, evidence, scoped, run_scope=None):
    """Judge every in-scope export; returns the facts document for 04-review/kubernetes.json, or None without exports."""
    found = exports(evidence, scoped)
    if not found:
        return None
    by_id = {r["id"]: r for r in resources}
    docs = []
    for call, document, bound in found:
        cluster = by_id.get(bound)
        doc = facts(call, document, cluster, run_scope, resources)
        judge(emit, doc, document, cluster, call, run_scope)
        docs.append(doc)
    return {"schema_version": "1.0", "removed_api_table_checked_on": REMOVED.get("checked_on"), "exports": docs}


def judge(emit, doc, document, cluster, call, run_scope):
    label = doc["cluster"]["label"]
    ev = [call["id"]]
    rows = doc["workloads"]
    readable = doc["readable"]
    total = len(rows)
    scope_text = f"{total} user workload{'s' if total != 1 else ''} in {len(sorted({r['namespace'] for r in rows}))} namespace(s)"
    replicated = [r for r in rows if r["kind"] in ("Deployment", "StatefulSet") and isinstance(r["desired"], int) and r["desired"] > 1]
    controllers = [r for r in rows if r["kind"] in ("Deployment", "StatefulSet")]
    target = f"Kubernetes workloads in {label}"

    def check(rule, pillar, status, observation, recommendation, urls, weight, severity, flagged=(), target_text=None, subject=None, related=None,
              question=None):
        doc["rule_workloads"][rule] = [r["key"] for r in flagged]
        emit(rule, pillar, cluster, status, observation, recommendation, urls, weight=weight, severity=severity, evidence=ev,
             target=target_text or target, subject=subject if status in ("FAIL", "WARN") else None, related_pillars=related, question=question)

    def unknown(rule, pillar, kind, what, target_text=None):
        question = f"Can the {kind} of {label} be exported (the account that ran the export could not read them), so {what} can be judged?"
        check(rule, pillar, "UNKNOWN", f"{label}: the export holds no {kind} ({(document.get('errors') or {}).get(kind) or 'not exported'}), so {what} is not visible.",
              question, URL["application"], 1, "LOW", target_text=target_text, question=question)

    if not rows:
        return

    # Reliability
    single = [r for r in controllers if r["desired"] == 1 and not (isinstance(r["hpa_min"], int) and r["hpa_min"] > 1)]
    scaled_down = [r for r in controllers if r["desired"] == 0]
    if controllers:
        check("K8S_SINGLE_REPLICA", "Reliability", "WARN" if single else "PASS",
              (f"{label}: {len(single)} of {len(controllers)} Deployments and StatefulSets run one replica ({plain(r['namespace'] + '/' + r['name'] for r in single)}); "
               "a node drain, an eviction or a crash of that pod stops the workload until a new pod is ready." if single else
               f"{label}: every Deployment and StatefulSet in user namespaces runs more than one replica"
               + (f" ({len(scaled_down)} scaled to zero not counted)." if scaled_down else "."))
              + (f" {len(scaled_down)} are scaled to zero and not counted." if single and scaled_down else ""),
              "Run at least two replicas of each workload that serves requests, spread over zones, so one pod or node can be lost; keep a single "
              "replica only for work that tolerates a pause (a batch consumer, a singleton controller with leader election).",
              [URL["application"], URL["pdb"]], 2, "MEDIUM", single, subject=f"{len(single)} single-replica workloads in {label}")
    if replicated:
        if readable.get("poddisruptionbudgets", False):
            missing = [r for r in replicated if not r["pdb"]]
            check("K8S_DISRUPTION_BUDGET", "Reliability", "WARN" if missing else "PASS",
                  (f"{label}: {len(missing)} of {len(replicated)} multi-replica workloads have no PodDisruptionBudget ({plain(r['namespace'] + '/' + r['name'] for r in missing)}); "
                   "a node upgrade or a Karpenter consolidation may evict all their pods at once." if missing else
                   f"{label}: every multi-replica workload is selected by a PodDisruptionBudget."),
                  "Consider a PodDisruptionBudget per workload (for example maxUnavailable: 1) so node drains during upgrades and consolidation "
                  "keep enough pods serving.", [URL["application"], URL["pdb"]], 1, "LOW", missing, subject=f"{len(missing)} workloads without a disruption budget in {label}")
        else:
            unknown("K8S_DISRUPTION_BUDGET", "Reliability", "poddisruptionbudgets", "disruption budgets")
    served_missing = [r for r in rows if r["served_by"] and r["readiness_missing"]]
    other_missing = [r for r in rows if (r["readiness_missing"] or r["liveness_missing"]) and r not in served_missing]
    missing = served_missing + other_missing
    check("K8S_HEALTH_PROBES", "Reliability", "WARN" if missing else "PASS",
          (f"{label}: {len(missing)} of {total} workloads have containers without a readiness or liveness probe"
           + (f"; behind a Service without a readiness probe: {plain(r['namespace'] + '/' + r['name'] for r in served_missing)}, so traffic can reach "
              "their pods before they answer" + (f"; also missing a probe: {plain(r['namespace'] + '/' + r['name'] for r in other_missing)}" if other_missing else "")
              if served_missing else f" ({plain(r['namespace'] + '/' + r['name'] for r in other_missing)})") + "."
           if missing else f"{label}: every container of the {scope_text} has a readiness and a liveness probe."),
          "Consider a readiness probe on every container that serves traffic (it gates the Service endpoints and rolling updates) and a liveness "
          "probe that only fails when a restart helps; a startup probe covers slow starts.", [URL["probes"], URL["application"]], 2,
          "MEDIUM" if served_missing else "LOW", missing, subject=f"{len(missing)} workloads without health probes in {label}")
    zones = doc["nodes"]["zones"]
    if replicated and len(zones) >= 2:
        unspread = [r for r in replicated if not r["zone_spread"]]
        check("K8S_ZONE_SPREAD", "Reliability", "WARN" if unspread else "PASS",
              (f"{label}: nodes run in {len(zones)} zones ({', '.join(zones)}), but {len(unspread)} of {len(replicated)} multi-replica workloads declare no zone "
               f"topology spread or zone anti-affinity ({plain(r['namespace'] + '/' + r['name'] for r in unspread)}); the scheduler's default spreading "
               "is best effort, so their replicas can land in one zone." if unspread else
               f"{label}: every multi-replica workload spreads over the {len(zones)} zones its nodes run in."),
              "Consider topologySpreadConstraints on topology.kubernetes.io/zone (maxSkew 1, ScheduleAnyway or DoNotSchedule) so a zone failure "
              "leaves replicas running; Karpenter and EKS Auto Mode provision nodes to satisfy them.", [URL["spread"], URL["application"]], 1, "LOW",
              unspread, subject=f"{len(unspread)} workloads without zone spread in {label}")
    elif replicated and len(zones) == 1:
        emit("K8S_ZONE_SPREAD", "Reliability", cluster, "NOT_APPLICABLE",
             f"{label}: every node runs in {next(iter(zones))}, so pods cannot spread over zones; the node placement itself is the single-zone dependency.",
             "Run nodes in at least two Availability Zones before spreading workloads over them.", [URL["application"]], weight=1, severity="LOW",
             evidence=ev, target=target)

    # Performance and cost
    no_requests = [r for r in rows if r["requests_missing"]]
    check("K8S_RESOURCE_REQUESTS", "Cost Optimization", "WARN" if no_requests else "PASS",
          (f"{label}: {len(no_requests)} of {total} workloads have containers without CPU or memory requests ({plain(r['namespace'] + '/' + r['name'] for r in no_requests)}); "
           "the scheduler then packs pods blind and Karpenter or EKS Auto Mode cannot size nodes for them." if no_requests else
           f"{label}: every container of the {scope_text} has CPU and memory requests (set, from limits or from a LimitRange default)."),
          "Set CPU and memory requests from observed usage (Container Insights or the metrics server) before moving the nodes to Karpenter or EKS "
          "Auto Mode, which provision capacity from the sum of requests.", [URL["resources"], URL["karpenter"], URL["cost"]], 2, "MEDIUM",
          no_requests, subject=f"{len(no_requests)} workloads without resource requests in {label}", related=["Performance Efficiency"])
    no_limits = [r for r in rows if r["limits_missing"]]
    check("K8S_MEMORY_LIMITS", "Performance Efficiency", "WARN" if no_limits else "PASS",
          (f"{label}: {len(no_limits)} of {total} workloads have containers without a memory limit ({plain(r['namespace'] + '/' + r['name'] for r in no_limits)}); "
           "one leaking container can push its node into memory pressure and evict its neighbours." if no_limits else
           f"{label}: every container of the {scope_text} has a memory limit."),
          "Consider a memory limit equal to or a little above the memory request; CPU limits are optional (throttling often costs more than it saves).",
          [URL["resources"], URL["application"]], 1, "LOW", no_limits, subject=f"{len(no_limits)} workloads without memory limits in {label}", related=["Reliability"])
    if replicated and readable.get("horizontalpodautoscalers", False):
        fixed = [r for r in replicated if not r["hpa"]]
        check("K8S_AUTOSCALING", "Performance Efficiency", "WARN" if fixed else "PASS",
              (f"{label}: {len(fixed)} of {len(replicated)} multi-replica workloads have no HorizontalPodAutoscaler ({plain(r['namespace'] + '/' + r['name'] for r in fixed)}); "
               "their replica count stays fixed whatever the load." if fixed else f"{label}: every multi-replica workload has a HorizontalPodAutoscaler."),
              "Consider a HorizontalPodAutoscaler on CPU or a request metric for workloads whose load varies, with resource requests set first; "
              "a fixed count suits steady load.", [URL["hpa"]], 1, "LOW", fixed, subject=f"{len(fixed)} workloads without autoscaling in {label}",
              related=["Cost Optimization"])
    elif replicated:
        unknown("K8S_AUTOSCALING", "Performance Efficiency", "horizontalpodautoscalers", "autoscaling")

    # Security
    privileged = [r for r in rows if r["privileged"] or r["host_path"]]
    check("K8S_PRIVILEGED_CONTAINER", "Security", "FAIL" if privileged else "PASS",
          (f"{label}: privileged containers or host paths in {plain(r['namespace'] + '/' + r['name'] + ' (' + ', '.join((['privileged ' + ', '.join(r['privileged'])] if r['privileged'] else []) + (['hostPath ' + ', '.join(str(p) for p in r['host_path'])] if r['host_path'] else [])) + ')' for r in privileged)}; "
           "a compromise of such a pod reaches the node and the other pods on it." if privileged else
           f"{label}: no user workload runs a privileged container or mounts a hostPath volume."),
          "Remove `privileged: true` and hostPath volumes from application workloads (grant only the Linux capabilities needed, use emptyDir or a "
          "persistent volume), and enforce the baseline Pod Security Standard on application namespaces.", [URL["pod_security"], URL["pss"]], 3, "HIGH",
          privileged, subject=f"{len(privileged)} privileged workloads in {label}")
    hostns = [r for r in rows if r["host_namespaces"]]
    check("K8S_HOST_NAMESPACE", "Security", "WARN" if hostns else "PASS",
          (f"{label}: workloads that share the node's network, process or IPC namespace: {plain(r['namespace'] + '/' + r['name'] + ' (' + ', '.join(r['host_namespaces']) + ')' for r in hostns)}."
           if hostns else f"{label}: no user workload uses hostNetwork, hostPID or hostIPC."),
          "Consider removing hostNetwork, hostPID and hostIPC from application pods; they see the node's interfaces and processes.",
          [URL["pod_security"], URL["pss"]], 2, "MEDIUM", hostns, subject=f"{len(hostns)} workloads in host namespaces in {label}")
    escalate = [r for r in rows if r["escalation"]]
    escalate_unset = [r for r in rows if r["escalation_unset"] and r not in escalate]
    check("K8S_PRIVILEGE_ESCALATION", "Security", "WARN" if escalate or escalate_unset else "PASS",
          (f"{label}: " + (f"allowPrivilegeEscalation is true in {plain(r['namespace'] + '/' + r['name'] for r in escalate)}, so a process can gain more privileges than its parent"
                           if escalate else "") + ("; " if escalate and escalate_unset else "")
           + (f"allowPrivilegeEscalation is not set to false in {len(escalate_unset)} workloads ({plain(r['namespace'] + '/' + r['name'] for r in escalate_unset)}), "
              "and Linux allows escalation by default" if escalate_unset else "") + "."
           if escalate or escalate_unset else f"{label}: every container sets allowPrivilegeEscalation: false."),
          "Consider `allowPrivilegeEscalation: false` with `capabilities: drop: [ALL]` in each container's securityContext (the restricted Pod "
          "Security Standard).", [URL["pod_security"], URL["pss"]], 2, "MEDIUM" if escalate else "LOW", escalate + escalate_unset,
          subject=f"{len(escalate) + len(escalate_unset)} workloads allowing privilege escalation in {label}")
    for rule, key, what, fix, url in (
            ("K8S_CAPABILITIES_DROP", "capabilities_kept", "do not drop all Linux capabilities, so the container runtime's default set stays "
             "(including NET_RAW, which lets a process craft packets)", "Consider `capabilities: drop: [ALL]` in each container's securityContext and "
             "adding back only what the process needs (for example NET_BIND_SERVICE).", URL["pss"]),
            ("K8S_SECCOMP_PROFILE", "seccomp_missing", "run without a seccomp profile, so every system call the kernel offers is open to them",
             "Consider `seccompProfile: {type: RuntimeDefault}` in the pod securityContext; the container runtime's default profile blocks the "
             "system calls container escapes rely on and rarely affects applications.", URL["seccomp"]),
            ("K8S_READONLY_ROOT_FS", "writable_root", "have a writable root file system, so a compromised process can change binaries and drop tools; "
             "the restricted Pod Security Standard does not check this", "Consider `readOnlyRootFilesystem: true` with an emptyDir volume for the "
             "paths the application writes (/tmp, caches); enforce it with a policy engine, since Pod Security Admission does not.", URL["pod_security"])):
        flagged = [r for r in rows if r[key]]
        check(rule, "Security", "WARN" if flagged else "PASS",
              (f"{label}: {len(flagged)} of {total} workloads have containers that {what} ({plain(r['namespace'] + '/' + r['name'] for r in flagged)})."
               if flagged else f"{label}: every container of the {scope_text} is set for this."),
              fix, [URL["pod_security"], url], 1, "LOW", flagged, subject=f"{len(flagged)} workloads in {label}: {rule.replace('K8S_', '').replace('_', ' ').lower()}")
    if readable.get("serviceaccounts", False):
        tokens = [r for r in rows if r["token_mounted"]]
        check("K8S_SERVICE_ACCOUNT_TOKEN", "Security", "WARN" if tokens else "PASS",
              (f"{label}: {len(tokens)} of {total} workloads mount a Kubernetes API token (neither the pod nor its ServiceAccount sets "
               f"automountServiceAccountToken: false): {plain(r['namespace'] + '/' + r['name'] for r in tokens)}. A process that breaks out of the "
               "application can use the token against the API server." if tokens else f"{label}: no user workload mounts an API token it does not ask for."),
              "Consider `automountServiceAccountToken: false` on the ServiceAccount or pod of every workload that does not call the Kubernetes API; "
              "workloads that do call it keep the token with a Role limited to what they read.", [URL["pod_security"], URL["sa_token"]], 1, "LOW", tokens,
              subject=f"{len(tokens)} workloads mounting an API token in {label}")
        defaults = [r for r in rows if r["service_account"] == "default"]
        check("K8S_DEFAULT_SERVICE_ACCOUNT", "Security", "WARN" if defaults else "PASS",
              (f"{label}: {len(defaults)} of {total} workloads run as the namespace's default ServiceAccount ({plain(r['namespace'] + '/' + r['name'] for r in defaults)}); "
               "a RoleBinding to `default` then reaches every pod of the namespace." if defaults else f"{label}: every user workload runs as its own ServiceAccount."),
              "Consider one ServiceAccount per application, so its Kubernetes RBAC and its Pod Identity or IRSA role belong to that application only.",
              [URL["pod_security"], URL["sa_token"]], 1, "LOW", defaults, subject=f"{len(defaults)} workloads on the default ServiceAccount in {label}")
    else:
        unknown("K8S_SERVICE_ACCOUNT_TOKEN", "Security", "serviceaccounts", "which pods mount an API token")
    explicit = [r for r in rows if r["root_explicit"]]
    unset = [r for r in rows if r["root_unset"] and r not in explicit]
    check("K8S_RUN_AS_NON_ROOT", "Security", "WARN" if explicit or unset else "PASS",
          (f"{label}: " + (f"running as root (runAsUser 0 or runAsNonRoot false): {plain(r['namespace'] + '/' + r['name'] for r in explicit)}" if explicit else "")
           + ("; " if explicit and unset else "") + (f"neither runAsNonRoot nor a non-zero runAsUser set: {plain(r['namespace'] + '/' + r['name'] for r in unset)}, "
                                                    "so the image's user decides, which is root unless the image sets USER" if unset else "") + "."
           if explicit or unset else f"{label}: every container runs with runAsNonRoot or a non-zero runAsUser."),
          "Consider `runAsNonRoot: true` (and a non-zero runAsUser where the image has no USER) in the pod securityContext; build images with a "
          "non-root USER.", [URL["pod_security"], URL["pss"]], 2, "MEDIUM" if explicit else "LOW", explicit + unset,
          subject=f"{len(explicit) + len(unset)} workloads that may run as root in {label}")
    images = {}
    for r in rows:
        for image in r["images"]:
            images.setdefault(image, []).append(r)
    mutable = {i: users for i, users in images.items() if (lambda p: (p[2] in (None, "latest")) and not p[3])(image_parts(i))}
    check("K8S_IMAGE_TAG", "Security", "WARN" if mutable else "PASS",
          (f"{label}: {len(mutable)} image(s) {'is' if len(mutable) == 1 else 'are'} referenced by `latest` or without a tag ({plain(short_image(i) for i in mutable)}); which build runs cannot be read from "
           "the manifest and a re-push changes what the next pod start pulls." if mutable else
           f"{label}: every image of the user workloads is referenced by a version tag or digest."),
          "Consider tagging images with the commit ID or deploying by digest, with tag immutability on the ECR repository, so each rollout names "
          "one build and a rollback returns to it.", [URL["image"], URL["images"]], 1, "LOW", sorted({w['key']: w for us in mutable.values() for w in us}.values(), key=lambda w: w["key"]),
          subject=f"{len(mutable)} mutable image references in {label}")
    public = {i: users for i, users in images.items() if image_parts(i)[0] in PUBLIC_REGISTRIES}
    check("K8S_IMAGE_REGISTRY", "Security", "WARN" if public else "PASS",
          (f"{label}: {len(public)} image(s) {'comes' if len(public) == 1 else 'come'} from public registries outside Amazon ECR ({plain(short_image(i) for i in public)}); their availability, rate limits and "
           "content are outside the account's control and Inspector does not scan them there." if public else
           f"{label}: every image of the user workloads comes from Amazon ECR (private or Public Gallery) or a non-public registry."),
          "Consider ECR pull-through cache rules for the public registries (Docker Hub, Quay, GitHub, registry.k8s.io) so images come from the "
          "account's ECR, are scanned there and keep pulling when the upstream registry limits requests.", [URL["image"]], 1, "LOW",
          sorted({w['key']: w for us in public.values() for w in us}.values(), key=lambda w: w["key"]), subject=f"{len(public)} images from public registries in {label}")
    balancers = doc["load_balancer_services"]
    if balancers:
        exposed = [b for b in balancers if b["scheme"] != "internal"]
        check("K8S_LOAD_BALANCER_SCHEME", "Security", "WARN" if exposed else "PASS",
              (f"{label}: {len(exposed)} of {len(balancers)} Services of type LoadBalancer may be internet-facing: "
               + "; ".join(f"{b['namespace']}/{b['name']} ({b['scheme']}, {b['basis']})" for b in exposed[:5])
               + ". The in-tree controller makes internet-facing load balancers by default; the AWS Load Balancer Controller and EKS Auto Mode default to internal."
               if exposed else f"{label}: the {len(balancers)} Service(s) of type LoadBalancer {'is' if len(balancers) == 1 else 'are'} internal."),
              "Set `service.beta.kubernetes.io/aws-load-balancer-scheme: internal` on Services that only serve the VPC, and for public ones restrict "
              "`loadBalancerSourceRanges` or put CloudFront or an ALB with AWS WAF in front.", [URL["nlb"], URL["network"]], 2, "MEDIUM", (),
              target_text=f"Kubernetes LoadBalancer Services in {label}", subject=f"{len(exposed)} possibly internet-facing Services in {label}")
    user_ns = [n for n in doc["namespaces"] if n["user"] and n["workloads"]]
    if user_ns and readable.get("networkpolicies", False):
        open_ns = [n for n in user_ns if not n["network_policies"]]
        allow_only = [n for n in user_ns if n["network_policies"] and n.get("default_deny") is False]
        check("K8S_NETWORK_POLICY", "Security", "WARN" if open_ns or allow_only else "PASS",
              (f"{label}: " + (f"namespaces with workloads and no NetworkPolicy: {plain(n['name'] for n in open_ns)}; every pod in the cluster can reach "
                               "their pods" if open_ns else "")
               + ("; " if open_ns and allow_only else "") + (f"namespaces with policies but no default-deny ingress policy: {plain(n['name'] for n in allow_only)}; "
                                                             "pods no policy selects stay open" if allow_only else "") + "."
               if open_ns or allow_only else f"{label}: every namespace with user workloads has a NetworkPolicy"
               + (" and a default-deny ingress policy." if all(n.get("default_deny") for n in user_ns) else ".")),
              "Consider a default-deny NetworkPolicy per application namespace with explicit allows for the paths the workload needs; on EKS the VPC "
              "CNI enforces them once network policy is turned on in the add-on.", [URL["network"], URL["netpol"]], 1, "LOW",
              [r for r in rows if r["namespace"] in {n["name"] for n in open_ns + allow_only}], target_text=f"Kubernetes namespaces in {label}",
              subject=f"{len(open_ns) + len(allow_only)} namespaces without default-deny network policy in {label}")
    elif user_ns:
        unknown("K8S_NETWORK_POLICY", "Security", "networkpolicies", "network isolation between namespaces", f"Kubernetes namespaces in {label}")
    labelled = [n for n in user_ns if n.get("pod_security") is not None]
    if labelled:
        weak = [n for n in labelled if (n["pod_security"] or {}).get("enforce") not in ("baseline", "restricted")]
        check("K8S_POD_SECURITY_ADMISSION", "Security", "WARN" if weak else "PASS",
              (f"{label}: {len(weak)} of {len(labelled)} application namespaces enforce no Pod Security Standard ({plain(n['name'] + ' (' + ((n['pod_security'] or {}).get('enforce') or 'no label') + ')' for n in weak)}); "
               "each deployment then decides its own pod security settings." if weak else
               f"{label}: every application namespace enforces the baseline or restricted Pod Security Standard."),
              "Consider `pod-security.kubernetes.io/enforce: restricted` on application namespaces: first on those whose pods already comply "
              "(running pods stay, new pods that violate it are refused), then on the others after their pod settings are fixed; "
              "`warn` and `audit` labels show the violations first.", [URL["pod_security"], URL["psa"]], 2, "MEDIUM",
              [r for r in rows if r["namespace"] in {n["name"] for n in weak}], target_text=f"Kubernetes namespaces in {label}",
              subject=f"{len(weak)} namespaces without Pod Security Admission in {label}")
    if user_ns and readable.get("resourcequotas", False) and readable.get("limitranges", False):
        unbounded = [n for n in user_ns if not n["resource_quotas"] and not n["limit_ranges"]]
        check("K8S_NAMESPACE_QUOTA", "Reliability", "WARN" if unbounded else "PASS",
              (f"{label}: {len(unbounded)} of {len(user_ns)} application namespaces have neither a ResourceQuota nor a LimitRange "
               f"({plain(n['name'] for n in unbounded)}); one namespace can take the capacity of the others." if unbounded else
               f"{label}: every application namespace has a ResourceQuota or a LimitRange."),
              "Consider a ResourceQuota per application namespace and a LimitRange with default requests and limits, so a runaway deployment "
              "is bounded by its namespace.", [URL["quota"], URL["application"]], 1, "LOW",
              [r for r in rows if r["namespace"] in {n["name"] for n in unbounded}], target_text=f"Kubernetes namespaces in {label}",
              subject=f"{len(unbounded)} namespaces without quotas in {label}", related=["Security", "Cost Optimization"])

    # Operational excellence
    hits, applied = removed_hits(document, include_namespaces(run_scope), doc["kube_version"])
    hit_rows = [r for r in rows if any(h[0] == f"{r['namespace']}/{r['name']}" and h[1] == r["kind"] for h in hits)]
    if hits or applied:
        nxt = next_minor(doc["kube_version"])
        upto = f"{nxt[0]}.{nxt[1]}" if nxt else "the next version"
        check("K8S_REMOVED_API_VERSION", "Operational Excellence", "WARN" if hits else "PASS",
              (f"{label} (Kubernetes {doc['kube_version']}): {len(hits)} object(s) {'uses' if len(hits) == 1 else 'use'} API versions that are not served in {upto} or earlier: "
               + "; ".join(f"{h[0]} {h[1]} {h[5]} {h[2]} (removed in {h[3]}, use {h[4]})" for h in hits[:5])
               + (f" and {len(hits) - 5} more" if len(hits) > 5 else "") + ". The next apply of such a manifest fails; EKS upgrade insights cover API calls, this covers the manifests."
               if hits else f"{label} (Kubernetes {doc['kube_version']}): the {applied} object(s) last applied with kubectl {'uses' if applied == 1 else 'use'} API versions served in {upto}; "
               "objects deployed by Helm or GitOps carry no apply record and are covered by EKS upgrade insights."),
              "Update the manifests, charts and pipelines to the replacement API versions before the next control plane upgrade, then check the "
              "cluster's upgrade insights.", [URL["deprecation"], URL["upgrades"]], 2, "MEDIUM", hit_rows,
              target_text=f"Kubernetes objects in {label}", subject=f"{len(hits)} objects on removed API versions in {label}")


def link_findings(doc, checks, software_doc=None):
    """Record on each workload the ids of the Kubernetes findings that name it and of the image findings of its images."""
    if not doc:
        return doc
    by_rule = {}
    for c in checks:
        if c.get("rule_id") in RULES and c.get("status") in ("FAIL", "WARN", "UNKNOWN", "PASS"):
            by_rule.setdefault(c["rule_id"], []).append(c)
    image_findings = {}
    for comp in (software_doc or {}).get("components") or []:
        if comp.get("kind") == "k8s.image":
            for image in comp.get("source_images") or []:
                image_findings.setdefault(image, []).extend(comp.get("finding_ids") or [])
    by_id = {c["id"]: c for c in checks}
    for export in doc.get("exports") or []:
        target_suffix = f" in {export['cluster']['label']}"
        for w in export["workloads"]:
            ids = []
            for rule, keys in export.get("rule_workloads", {}).items():
                if w["key"] in keys:
                    ids += [c["id"] for c in by_rule.get(rule, []) if str(c.get("target") or "").endswith(target_suffix) and c["status"] in ("FAIL", "WARN")]
            for image in w["images"]:
                ids += [i for i in image_findings.get(image, []) if (by_id.get(i) or {}).get("status") in ("FAIL", "WARN")]
            w["finding_ids"] = list(dict.fromkeys(ids))
    return doc
