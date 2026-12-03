# Kubernetes export for the AWS modernization assessment (moda-skill), for Windows PowerShell 5.1 and PowerShell 7.
# Same commands and output as k8s_export.sh: run it yourself with your own kubectl access; the assessment never
# connects to the cluster. Read-only: `kubectl version -o json`, `kubectl config view --minify` (the API server URL),
# `kubectl get <kind> -A -o json` for the fixed kinds below and `kubectl get nodes -o json`. Never Secrets or ConfigMaps.
# The file holds environment values as kubectl returns them; the assessment's importer removes them before storing
# anything. Delete the file afterwards.
#
#   powershell -ExecutionPolicy Bypass -File k8s_export.ps1 [-Context NAME] [-ClusterName EKS_CLUSTER] [-Output FILE]
param([string]$Context = "", [string]$ClusterName = "", [string]$Output = "moda-k8s-export.json")

$kinds = @("namespaces", "deployments", "statefulsets", "daemonsets", "replicasets", "pods", "services", "ingresses",
           "horizontalpodautoscalers", "poddisruptionbudgets", "networkpolicies", "resourcequotas", "limitranges",
           "serviceaccounts", "nodes")
if (-not (Get-Command kubectl -ErrorAction SilentlyContinue)) { [Console]::Error.WriteLine("kubectl was not found on PATH"); exit 1 }

function Invoke-Kube([string[]]$KubeArgs) {
    $all = @()
    if ($Context) { $all += @("--context", $Context) }
    $all += $KubeArgs
    $text = (& kubectl @all 2>$null) -join "`n"
    if ($LASTEXITCODE -ne 0 -or -not $text.Trim()) { return $null }
    return $text
}

function Quote([string]$Value) {
    $clean = ($Value -replace '[\x00-\x1f]', '') -replace '\\', '\\' -replace '"', '\"'
    return '"' + $clean + '"'
}

$errors = @()
$version = Invoke-Kube @("version", "-o", "json", "--request-timeout=20s")
if ($null -eq $version) { $version = "null"; $errors += '"version":"failed"' }
$server = Invoke-Kube @("config", "view", "--minify", "-o", "jsonpath={.clusters[0].cluster.server}")
if ($null -eq $server) { $server = "" }

$lists = @()
foreach ($kind in $kinds) {
    if ($kind -eq "namespaces" -or $kind -eq "nodes") { $kubeArgs = @("get", $kind, "-o", "json", "--request-timeout=30s") }
    else { $kubeArgs = @("get", $kind, "-A", "-o", "json", "--request-timeout=30s") }
    $text = Invoke-Kube $kubeArgs
    if ($null -eq $text) { $text = "null"; $errors += ('"' + $kind + '":"failed"') }
    $lists += ('"' + $kind + '":' + $text)
}

$stamp = [DateTime]::UtcNow.ToString("yyyy-MM-ddTHH:mm:ssZ")
$json = '{"format":"moda-kubernetes-export/1","tool":"k8s_export.ps1","exported_at":"' + $stamp + '","cluster_name":' + (Quote $ClusterName) +
        ',"server":' + (Quote $server.Trim()) + ',"version":' + $version + ',"lists":{' + ($lists -join ",") + '},"errors":{' + ($errors -join ",") + '}}'
$target = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Output)
# Sanitize before the file is written (no environment values, command lines or managedFields) with the assessment's
# sanitizer next to this script, when Python 3 is available; otherwise the importer sanitizes and the file is deleted after.
$python = @("python3", "py", "python") | Where-Object { Get-Command $_ -ErrorAction SilentlyContinue } | Select-Object -First 1
$probe = Join-Path $PSScriptRoot "_k8s_probe.py"
if ($python -and (Test-Path $probe)) {
    $raw = [System.IO.Path]::GetTempFileName()
    [System.IO.File]::WriteAllText($raw, $json, (New-Object System.Text.UTF8Encoding $false))
    $code = 'import json, sys; sys.path.insert(0, sys.argv[1]); import _k8s_probe as p; doc = p.sanitize_document(json.load(open(sys.argv[2], encoding="utf-8"))); json.dump(doc, open(sys.argv[3], "w", encoding="utf-8"), ensure_ascii=False, sort_keys=True)'
    $pyArgs = @("-c", $code, $PSScriptRoot, $raw, $target)
    if ($python -eq "py") { $pyArgs = @("-3") + $pyArgs }
    & $python @pyArgs
    $ok = $LASTEXITCODE -eq 0
    Remove-Item -Force $raw
    if (-not $ok) { [Console]::Error.WriteLine("the sanitizer refused the export (a Secret or a ConfigMap with data?); nothing was written"); exit 1 }
    [Console]::Error.WriteLine("Wrote $Output ($($errors.Count) of 16 reads failed), sanitized: no environment values, command lines or managedFields. Give its path to the assessment (k8s $Output).")
    exit 0
}
[System.IO.File]::WriteAllText($target, $json, (New-Object System.Text.UTF8Encoding $false))
[Console]::Error.WriteLine("Wrote $Output ($($errors.Count) of 16 reads failed) without Python, so it still holds environment values. Give its path to the assessment (k8s $Output); the importer keeps only a sanitized copy. Delete the file afterwards.")
