#!/bin/sh
# Kubernetes export for the AWS modernization assessment (moda-skill). POSIX sh; needs only kubectl.
#
# Run it yourself, with your own kubectl access to the cluster; the assessment never connects to the cluster.
# It runs these read-only commands and nothing else:
#   kubectl version -o json
#   kubectl config view --minify -o jsonpath={.clusters[0].cluster.server}    (the API server URL of the context)
#   kubectl get <kind> -A -o json   for namespaces, deployments, statefulsets, daemonsets, replicasets, pods,
#                                   services, ingresses, horizontalpodautoscalers, poddisruptionbudgets,
#                                   networkpolicies, resourcequotas, limitranges, serviceaccounts
#   kubectl get nodes -o json
# It never requests Secrets or ConfigMaps. Before the file is written, the assessment's sanitizer (_k8s_probe.py next to
# this script, run with python3) removes container environment values, command lines, managedFields, the last-applied
# annotation and long annotations, so the file you hand over holds none of them. Without python3 the file keeps the
# objects as kubectl returns them; the importer sanitizes it then, and you delete the file afterwards.
#
#   sh k8s_export.sh [--context NAME] [--cluster-name EKS_CLUSTER] [--output FILE]
set -u

CONTEXT=""
CLUSTER=""
OUTPUT="moda-k8s-export.json"
KINDS="namespaces deployments statefulsets daemonsets replicasets pods services ingresses horizontalpodautoscalers poddisruptionbudgets networkpolicies resourcequotas limitranges serviceaccounts nodes"

usage() {
  echo "usage: sh k8s_export.sh [--context NAME] [--cluster-name EKS_CLUSTER] [--output FILE]"
}

while [ $# -gt 0 ]; do
  case "$1" in
    --context) [ $# -ge 2 ] || { usage >&2; exit 2; }; CONTEXT=$2; shift 2 ;;
    --cluster-name) [ $# -ge 2 ] || { usage >&2; exit 2; }; CLUSTER=$2; shift 2 ;;
    --output|-o) [ $# -ge 2 ] || { usage >&2; exit 2; }; OUTPUT=$2; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "unknown option: $1" >&2; usage >&2; exit 2 ;;
  esac
done

command -v kubectl >/dev/null 2>&1 || { echo "kubectl was not found on PATH" >&2; exit 1; }
umask 077
WORK=$(mktemp -d 2>/dev/null || mktemp -d -t moda-k8s) || { echo "cannot create a temporary directory" >&2; exit 1; }
trap 'rm -rf "$WORK"' EXIT HUP INT TERM

kube() {
  if [ -n "$CONTEXT" ]; then kubectl --context "$CONTEXT" "$@"; else kubectl "$@"; fi
}

# JSON string of $1 (backslash and double quote escaped, control characters dropped).
json_string() {
  printf '"%s"' "$(printf '%s' "$1" | tr -d '\000-\037' | sed -e 's/\\/\\\\/g' -e 's/"/\\"/g')"
}

ERRORS=""
FAILED=0
add_error() {
  if [ -n "$ERRORS" ]; then ERRORS="$ERRORS,"; fi
  ERRORS="$ERRORS\"$1\":\"$2\""
  FAILED=$((FAILED + 1))
}

if kube version -o json --request-timeout=20s >"$WORK/version.json" 2>/dev/null && [ -s "$WORK/version.json" ]; then :; else
  printf 'null' >"$WORK/version.json"; add_error version "failed"
fi
SERVER=$(kube config view --minify -o 'jsonpath={.clusters[0].cluster.server}' 2>/dev/null || true)

for kind in $KINDS; do
  case "$kind" in
    namespaces|nodes) set -- get "$kind" -o json --request-timeout=30s ;;
    *) set -- get "$kind" -A -o json --request-timeout=30s ;;
  esac
  if kube "$@" >"$WORK/$kind.json" 2>"$WORK/$kind.err" && [ -s "$WORK/$kind.json" ]; then :; else
    if grep -qi forbidden "$WORK/$kind.err" 2>/dev/null; then why=forbidden; else why=failed; fi
    printf 'null' >"$WORK/$kind.json"; add_error "$kind" "$why"
  fi
  rm -f "$WORK/$kind.err"
done

{
  printf '{"format":"moda-kubernetes-export/1","tool":"k8s_export.sh","exported_at":"%s",' "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  printf '"cluster_name":%s,"server":%s,"version":' "$(json_string "$CLUSTER")" "$(json_string "$SERVER")"
  cat "$WORK/version.json"
  printf ',"lists":{'
  sep=""
  for kind in $KINDS; do
    printf '%s"%s":' "$sep" "$kind"
    cat "$WORK/$kind.json"
    sep=","
  done
  printf '},"errors":{%s}}\n' "$ERRORS"
} >"$WORK/export.json" || { echo "could not write the export" >&2; exit 1; }

HERE=$(cd "$(dirname "$0")" 2>/dev/null && pwd)
if command -v python3 >/dev/null 2>&1 && [ -f "$HERE/_k8s_probe.py" ]; then
  if python3 -c 'import json, sys; sys.path.insert(0, sys.argv[1]); import _k8s_probe as p
doc = p.sanitize_document(json.load(open(sys.argv[2], encoding="utf-8")))
json.dump(doc, open(sys.argv[3], "w", encoding="utf-8"), ensure_ascii=False, sort_keys=True)' "$HERE" "$WORK/export.json" "$WORK/sanitized.json"; then
    mv "$WORK/sanitized.json" "$OUTPUT" || { echo "could not write $OUTPUT" >&2; exit 1; }
    echo "Wrote $OUTPUT ($FAILED of 16 reads failed), sanitized: no environment values, command lines or managedFields. Give its path to the assessment (k8s $OUTPUT)." >&2
    exit 0
  fi
  echo "the sanitizer refused the export (a Secret or a ConfigMap with data?); nothing was written" >&2
  exit 1
fi
mv "$WORK/export.json" "$OUTPUT" || { echo "could not write $OUTPUT" >&2; exit 1; }
echo "Wrote $OUTPUT ($FAILED of 16 reads failed) without python3, so it still holds environment values. Give its path to the assessment (k8s $OUTPUT); the importer keeps only a sanitized copy. Delete the file afterwards." >&2
