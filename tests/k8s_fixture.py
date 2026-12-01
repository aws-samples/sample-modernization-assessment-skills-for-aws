"""A synthetic Kubernetes export in the k8s_export.sh format, with every case the sanitizer and the rules must handle.
No cluster is involved; the objects follow the shapes `kubectl get <kind> -A -o json` returns."""
import json

SECRET_VALUE = "hunter2-not-a-real-secret"
LONG = "x" * 300


def meta(name, ns=None, labels=None, annotations=None, owners=None, applied=None):
    m = {"name": name, "uid": "u-" + name, "resourceVersion": "1", "creationTimestamp": "2026-11-01T00:00:00Z",
         "managedFields": [{"manager": "kubectl-client-side-apply", "operation": "Update", "fieldsV1": {"f:metadata": {}}}]}
    if ns:
        m["namespace"] = ns
    if labels:
        m["labels"] = labels
    notes = dict(annotations or {})
    if applied:
        notes["kubectl.kubernetes.io/last-applied-configuration"] = json.dumps({"apiVersion": applied, "kind": "X", "metadata": {"name": name},
                                                                                 "spec": {"env": SECRET_VALUE}})
    if notes:
        m["annotations"] = notes
    if owners:
        m["ownerReferences"] = [{"apiVersion": "apps/v1", "kind": k, "name": n, "uid": "o", "controller": True} for k, n in owners]
    return m


def container(name, image, requests=True, limits=True, probes=True, security=None, env=None, served_port=8080):
    c = {"name": name, "image": image, "imagePullPolicy": "IfNotPresent", "command": ["/app", "--token=" + SECRET_VALUE],
         "ports": [{"containerPort": served_port, "protocol": "TCP"}],
         "env": env if env is not None else [{"name": "DB_PASSWORD", "value": SECRET_VALUE},
                                             {"name": "API_KEY", "valueFrom": {"secretKeyRef": {"name": "api", "key": "key"}}}],
         "resources": {}}
    if requests:
        c["resources"]["requests"] = {"cpu": "250m", "memory": "256Mi"}
    if limits:
        c["resources"]["limits"] = {"memory": "512Mi"}
    if probes:
        c["readinessProbe"] = {"httpGet": {"path": "/ready", "port": served_port, "httpHeaders": [{"name": "Authorization", "value": SECRET_VALUE}]},
                               "periodSeconds": 10}
        c["livenessProbe"] = {"exec": {"command": ["sh", "-c", "check " + SECRET_VALUE]}, "periodSeconds": 20}
    if security is not None:
        c["securityContext"] = security
    return c


def template(labels, containers, **spec):
    return {"metadata": {"labels": labels, "annotations": {"note": "ok"}}, "spec": dict({"containers": containers}, **spec)}


def deployment(name, ns, replicas, containers, labels=None, ready=None, applied="apps/v1", **spec):
    labels = labels or {"app": name}
    return {"apiVersion": "apps/v1", "kind": "Deployment", "metadata": meta(name, ns, labels, {"long-note": LONG}, applied=applied),
            "spec": {"replicas": replicas, "selector": {"matchLabels": labels}, "template": template(labels, containers, **spec),
                     "strategy": {"type": "RollingUpdate", "rollingUpdate": {"maxSurge": "25%"}}},
            "status": {"replicas": replicas, "readyReplicas": replicas if ready is None else ready, "availableReplicas": replicas}}


def export(registry, server="https://ABC123.gr7.us-east-1.eks.amazonaws.com", zones=("us-east-1a", "us-east-1b"),
           instances=("i-0aaaaaaaaaaaaaaaa", "i-0bbbbbbbbbbbbbbbb"), version="31", cluster_name="", extra_items=None):
    ecr = lambda repo, tag: f"{registry}/{repo}:{tag}"  # noqa: E731
    spread = {"topologySpreadConstraints": [{"topologyKey": "topology.kubernetes.io/zone", "maxSkew": 1, "whenUnsatisfiable": "ScheduleAnyway",
                                             "labelSelector": {"matchLabels": {"app": "storefront"}}}],
              "securityContext": {"runAsNonRoot": True, "runAsUser": 1000}}
    lists = {
        "namespaces": [{"apiVersion": "v1", "kind": "Namespace", "metadata": meta(n), "status": {"phase": "Active"}}
                       for n in ("shop", "payments", "kube-system", "amazon-cloudwatch", "default")],
        "deployments": [
            deployment("storefront", "shop", 2, [container("web", ecr("shop/storefront", "1.4.2"), security={"allowPrivilegeEscalation": False})], **spread),
            deployment("cart", "shop", 1, [container("cart", "redis:latest", requests=False, limits=False, probes=False)]),
            deployment("catalog", "shop", 3, [container("api", ecr("shop/catalog-api", "2.0.1"), security={"runAsUser": 0, "allowPrivilegeEscalation": True})],
                       applied="extensions/v1beta1"),
            deployment("billing", "payments", 2, [container("billing", ecr("payments/billing", "7.1"), requests=False, security={"runAsNonRoot": True})],
                       serviceAccountName="billing"),
            deployment("coredns", "kube-system", 1, [container("coredns", "602401143452.dkr.ecr.us-east-1.amazonaws.com/eks/coredns:v1.11.1",
                                                               requests=False, limits=False, probes=False, security={"privileged": True})]),
        ],
        "statefulsets": [],
        "daemonsets": [
            {"apiVersion": "apps/v1", "kind": "DaemonSet", "metadata": meta("log-agent", "shop", {"app": "log-agent"}),
             "spec": {"selector": {"matchLabels": {"app": "log-agent"}}, "template": template(
                 {"app": "log-agent"}, [container("agent", "public.ecr.aws/aws-observability/aws-for-fluent-bit:2.32.0", security={"privileged": True, "runAsNonRoot": True})],
                 hostNetwork=True, volumes=[{"name": "varlog", "hostPath": {"path": "/var/log"}}])},
             "status": {"desiredNumberScheduled": 2, "numberReady": 2}},
            {"apiVersion": "apps/v1", "kind": "DaemonSet", "metadata": meta("cloudwatch-agent", "amazon-cloudwatch", {"app": "cwagent"}),
             "spec": {"template": template({"app": "cwagent"}, [container("cw", "public.ecr.aws/cloudwatch-agent/cloudwatch-agent:1.3", security={"privileged": True})],
                                           volumes=[{"name": "root", "hostPath": {"path": "/"}}])}, "status": {"desiredNumberScheduled": 2, "numberReady": 2}},
        ],
        "replicasets": [{"apiVersion": "apps/v1", "kind": "ReplicaSet", "metadata": meta("storefront-7d9", "shop", {"app": "storefront"}, owners=[("Deployment", "storefront")]),
                         "spec": {"replicas": 2, "template": template({"app": "storefront"}, [container("web", ecr("shop/storefront", "1.4.2"))])}}],
        "pods": [
            {"apiVersion": "v1", "kind": "Pod", "metadata": meta(f"storefront-7d9-{i}", "shop", {"app": "storefront"}, owners=[("ReplicaSet", "storefront-7d9")]),
             "spec": {"nodeName": f"node-{i}", "containers": [container("web", ecr("shop/storefront", "1.4.2"))]},
             "status": {"phase": "Running", "qosClass": "Burstable", "containerStatuses": [
                 {"name": "web", "image": ecr("shop/storefront", "1.4.2"), "imageID": f"{registry}/shop/storefront@sha256:" + "c" * 64, "ready": True, "restartCount": 3,
                  "state": {"running": {"startedAt": "2026-11-30T00:00:00Z"}}, "lastState": {"terminated": {"reason": "OOMKilled", "exitCode": 137, "message": LONG}}}]}}
            for i in range(7)] + [
            {"apiVersion": "v1", "kind": "Pod", "metadata": meta("debug", "shop", {"run": "debug"}),
             "spec": {"containers": [container("debug", "busybox", probes=False, env=[{"name": "TOKEN", "value": SECRET_VALUE}])]},
             "status": {"phase": "Running", "containerStatuses": [{"name": "debug", "image": "busybox:latest", "ready": True, "restartCount": 0}]}}],
        "services": [
            {"apiVersion": "v1", "kind": "Service", "metadata": meta("storefront", "shop", {"app": "storefront"}),
             "spec": {"type": "ClusterIP", "selector": {"app": "storefront"}, "ports": [{"port": 80, "targetPort": 8080}]}},
            {"apiVersion": "v1", "kind": "Service", "metadata": meta("cart", "shop"), "spec": {"type": "ClusterIP", "selector": {"app": "cart"}, "ports": [{"port": 6379}]},
             "data": {"leaked": SECRET_VALUE}},
            {"apiVersion": "v1", "kind": "Service", "metadata": meta("catalog-public", "shop"),
             "spec": {"type": "LoadBalancer", "selector": {"app": "catalog"}, "ports": [{"port": 443, "targetPort": 8080}]},
             "status": {"loadBalancer": {"ingress": [{"hostname": "k8s-shop-catalogp-0123456789.elb.us-east-1.amazonaws.com"}]}}},
            {"apiVersion": "v1", "kind": "Service", "metadata": meta("billing-nlb", "payments", annotations={"service.beta.kubernetes.io/aws-load-balancer-scheme": "internal"}),
             "spec": {"type": "LoadBalancer", "selector": {"app": "billing"}, "ports": [{"port": 443}]}},
        ],
        "ingresses": [{"apiVersion": "networking.k8s.io/v1", "kind": "Ingress", "metadata": meta("storefront", "shop", annotations={"alb.ingress.kubernetes.io/scheme": "internal"}),
                       "spec": {"ingressClassName": "alb", "rules": [{"host": "shop.example.internal", "http": {"paths": [{"path": "/", "pathType": "Prefix",
                                "backend": {"service": {"name": "storefront", "port": {"number": 80}}}}]}}], "tls": [{"hosts": ["shop.example.internal"], "secretName": "tls"}]}}],
        "horizontalpodautoscalers": [{"apiVersion": "autoscaling/v2", "kind": "HorizontalPodAutoscaler", "metadata": meta("storefront", "shop"),
                                      "spec": {"scaleTargetRef": {"apiVersion": "apps/v1", "kind": "Deployment", "name": "storefront"}, "minReplicas": 2, "maxReplicas": 6,
                                               "metrics": [{"type": "Resource", "resource": {"name": "cpu", "target": {"type": "Utilization", "averageUtilization": 60}}}]},
                                      "status": {"currentReplicas": 2, "desiredReplicas": 2}}],
        "poddisruptionbudgets": [{"apiVersion": "policy/v1", "kind": "PodDisruptionBudget", "metadata": meta("storefront", "shop", applied="policy/v1beta1"),
                                  "spec": {"maxUnavailable": 1, "selector": {"matchLabels": {"app": "storefront"}}}, "status": {"currentHealthy": 2}}],
        "networkpolicies": [{"apiVersion": "networking.k8s.io/v1", "kind": "NetworkPolicy", "metadata": meta("default-deny", "payments"),
                             "spec": {"podSelector": {}, "policyTypes": ["Ingress"]}}],
        "resourcequotas": [{"apiVersion": "v1", "kind": "ResourceQuota", "metadata": meta("quota", "payments"), "spec": {"hard": {"requests.cpu": "8"}}}],
        "limitranges": [{"apiVersion": "v1", "kind": "LimitRange", "metadata": meta("defaults", "payments"),
                         "spec": {"limits": [{"type": "Container", "defaultRequest": {"cpu": "100m", "memory": "128Mi"}, "default": {"memory": "256Mi"}}]}}],
        "serviceaccounts": [{"apiVersion": "v1", "kind": "ServiceAccount", "metadata": meta("billing", "payments", annotations={"eks.amazonaws.com/role-arn": "arn:aws:iam::111111111111:role/billing"}),
                             "secrets": [{"name": "billing-token"}], "imagePullSecrets": [{"name": "regcred"}]}],
        "nodes": [{"apiVersion": "v1", "kind": "Node", "metadata": meta(f"node-{k}", labels={
            "topology.kubernetes.io/zone": zone, "kubernetes.io/arch": "amd64", "node.kubernetes.io/instance-type": "m5.2xlarge",
            "eks.amazonaws.com/nodegroup": "default", "eks.amazonaws.com/capacityType": "ON_DEMAND"}),
            "spec": {"providerID": f"aws:///{zone}/{instance}"},
            "status": {"nodeInfo": {"kubeletVersion": f"v1.{version}.4-eks-1", "osImage": "Amazon Linux 2023", "architecture": "amd64",
                                    "containerRuntimeVersion": "containerd://1.7"}, "allocatable": {"cpu": "7910m", "memory": "30Gi", "pods": "58"},
                       "conditions": [{"type": "Ready", "status": "True"}], "images": [{"names": ["x"], "sizeBytes": 1}],
                       "addresses": [{"type": "InternalIP", "address": "10.0.0.1"}]}}
            for k, (zone, instance) in enumerate(zip(zones, instances))],
    }
    for kind, items in (extra_items or {}).items():
        lists.setdefault(kind, []).extend(items)
    return {"format": "moda-kubernetes-export/1", "tool": "k8s_export.sh", "exported_at": "2026-12-01T01:02:03Z", "cluster_name": cluster_name,
            "server": server, "version": {"clientVersion": {"major": "1", "minor": version}, "serverVersion": {"major": "1", "minor": version + "+",
                                                                                                                "gitVersion": f"v1.{version}.4-eks-2d5f260"}},
            "lists": {k: {"apiVersion": "v1", "kind": "List", "items": v} for k, v in lists.items()}, "errors": {}}
