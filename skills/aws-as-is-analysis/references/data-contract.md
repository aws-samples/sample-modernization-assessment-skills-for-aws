# Stage 3 to 4 to 5 data contract v1.0

A run directory contains one assessment's related files. Never overwrite a collected snapshot or mix collection times by reusing it.

```text
RUN_DIR/
  01-setup/access-check.json
  02-toolkit/toolkit-check.json
  03-as-is/{collection-manifest.json,inventory.json,raw/}
  03-as-is-enriched/{collection-manifest.json,inventory.json,raw/,scope-resources.json,as-is-report.md}
  04-review/{findings.json,scorecard.json,review.md,review.html,diagrams/}
  05-modernization/{pathways.json,recommendations.md,recommendations.html,diagrams/}
```

## Collection manifest

Preserve schema_version, run_id, account_id, partition, regions, services, started_at and completed_at. Status is complete, partial or failed.

Each calls entry has id, service, operation, region, non-secret arguments, status, error_code, collected_at, raw_path and sha256. Query states are ok, access_denied, expired_token, not_found, throttled, error and skipped. Limits, truncations and coverage document actual results; the configured budget is not total AWS service coverage.

budget_unit is aws_cli_invocations. api_calls_executed and max-api-calls count logical CLI invocations, not HTTP pagination/retry requests. Calls run concurrently, at most max-workers (default 8) AWS CLI processes at once; `--max-workers 1` is sequential and yields the same resources and relationships. Half of max-api-calls is reserved in equal shares per requested service (limits.reserved_calls_per_service) and the rest is shared; a finished service releases its unused share. A service that exceeds its share while the shared half is spent records `skipped` / `api_budget_exhausted` calls and the run is `partial`, so a large service (for example many S3 buckets) cannot silently drop the services after it. api_calls_by_service shows the split. Evidence ids are allocated in call order and stay unique; their order across services is not fixed between runs.

For deployment/source enrichment, follow [workload evidence](workload-evidence.md).
`merge_supplementary_evidence.py` preserves the base manifest and adds separately
counted records with evidence_kind, provenance, response_complete and resource_ids.
The verified derived snapshot is the input for review. Successful files must be
nonblank; JSON metadata must parse as an object or array. Empty lists can establish
only API-scoped absence when the response is complete and its collection succeeded.

## Inventory

Preserve schema/run/account/region/service identity and collection_status. Each resource has id (account + region + type + native ID), type, native_id, name, account_id, region, attributes and evidence_ids. Separate observations hold status, data and evidence_id for detail queries such as S3 settings, PITR and trail logging.

Relationships contain source, target, relation, evidence_ids and certainty=observed_configuration. The scope_note records boundaries and limitations.

## Discovery, account-level records and coverage (2.1.5)

Since 2.1.9 the account services include `ce` (Cost Explorer): one `ce.cost-by-service` record whose attributes summarise `get-cost-and-usage` for the last three closed months (`months[].total_usd`, `months[].services[]` top 12 by unblended cost, `scope: account`). `DataUnavailableException` is recorded as `not_enabled`. The figures are the account's bill, not the workload's share.

- `calls[].status` gains `not_enabled`: the API answered that the account has not enabled the service or lacks the support plan (`SubscriptionRequiredException`, `InvalidAccessException`, `AWSOrganizationsNotInUseException`, `OptInRequired`). It is a definitive observation, is judged by the review like a successful call, and does not make the snapshot `partial`. `coverage.not_enabled` counts them.
- `resources[].level` is `workload` or `account`. Account-level records (`discovery.tagged-resources`, `securityhub.hub`, `guardduty.detector`, `config.recorder`, `inspector2.account-status`, `accessanalyzer.analyzer`, `computeoptimizer.enrollment`, `support.trusted-advisor`, `health.events`, `organizations.organization`, plus the older `iam.account-summary`, `s3.account-public-access-block`, `cloudtrail.trail`) carry `collection: {status, error_code}` for the call that produced them, stay out of the workload scope and the diagram, and are judged by `platform_rules.py`.
- `manifest.discovery[region].tagging` summarises the Resource Groups Tagging API scan: `services` (ARN service name → count), `resource_types`, `total`, `cloudformation_managed` (resources with `aws:cloudformation:*` tag keys). Only resources that are or were tagged appear. `manifest.discovery[region].config_resource_counts` is added when AWS Config is recording.
- `manifest.auto_enabled_services` lists optional listings that discovery switched on; `manifest.service_coverage[service]` records `discovered_resources`, the collector used and a status: `collected`, `supplement_when_in_scope`, `not_collected`, `not_enabled`, `denied`, `skipped`. The report shows this table so a service that exists but was not assessed is visible.
- Default `--max-api-calls` is 500; discovery costs one call per region and each optional listing one call per region.

## Validation

Resource and evidence IDs must be unique. Relationship endpoints and all references must exist. Validate raw SHA-256 hashes. Only a successful empty response establishes absence; interpret not_found per API. Partial collection must remain visible in reports. A configuration snapshot is not transactionally consistent across resources. Downstream artifacts reference originals instead of modifying them.

## Optional host evidence

03-host/HOST contains host-manifest.json, raw/h0001.json and host-report.md. Record transport, target, execution/verification status, probe SHA-256, timestamps, optional SSM command ID and evidence. States are planned, observed, partial, failed or unsupported. Planned means no connection was attempted; failed is not successful evidence. Preserve command ID and uncertain completion on timeout without resubmission.

merge_host_evidence.py verifies account/region/instance, raw checksum and schema, then creates a new snapshot. It adds EC2 observations.host_metadata, observed host.application roots and observed_on relationships. Keep partial-host limitations in truncations. Do not claim a deployed tree matches loaded code. Non-EC2, failed or planned-only host results are not merged by this helper.

The derived manifest has read_only=false to indicate remote execution evidence, separately from application_changes_requested=false. SSM/access history can be a side effect. api_calls_executed retains the original collector count; it does not count host transport calls. host_inspections_added counts added host evidence units.

## Optional Kubernetes evidence (k8s_import.py)

Only with the start option `k8s` (scope.json `kubernetes_inspection`, mode `import` or `host`, `confirmed: true`). The
assessment never reads a cluster with its own identity: the objects come from `k8s_export.sh`/`k8s_export.ps1`, which the
person runs with their own kubectl access, or from `inspect_host.py --kubernetes` on a host the person confirmed. Both
request the same fixed kinds with `kubectl get -o json` (namespaces, deployments, statefulsets, daemonsets, replicasets,
pods, services, ingresses, horizontalpodautoscalers, poddisruptionbudgets, networkpolicies, resourcequotas, limitranges,
serviceaccounts, nodes), plus `kubectl version` and the API server URL of the current context.

```text
RUN_DIR/03-kubernetes/{kubernetes-manifest.json,raw/k0001.json}            k8s_import.py (before supplement.py)
RUN_DIR/03-kubernetes-host/<instance>/{host-manifest.json,raw/kubernetes-export.json,host-report.md}   host mode only
03-as-is-enriched/raw/kubernetes/k0001.json + collection-manifest call k0001   merge_supplementary_evidence.py
04-review/kubernetes.json                                                    review.py (only when k0001 exists)
```

Sanitizing, before anything is stored (`_k8s_probe.py`, the same code on the host and in the importer):

| Removed | Kept |
|---|---|
| container `env[].value`; `command` and `args`; probe commands and HTTP headers | env names and `valueFrom` references (secret, config map and key names), `envFrom` names |
| `metadata.managedFields`; the `kubectl.kubernetes.io/last-applied-configuration` annotation; annotation values over 256 characters | the apiVersion of the last apply, as `moda.applied_api_version`; shorter annotations; labels |
| `data`, `stringData`, `binaryData` wherever they occur | - |
| container state messages over 256 characters | reason, exit code and shorter messages |
| everything a kind's reduced form does not list (node images and addresses, pod volumes' sources, ServiceAccount token lists ...) | per kind the fields the review reads: workload replicas, selector and pod template (images, requests and limits, probe type and timing, security context, volumes by type with hostPath paths, topology spread, anti-affinity keys, service account); pod owner, node and container statuses (image, imageID, ready, restarts); Service type, selector, ports, annotations and load balancer hostname; Ingress class, hosts and backends; HPA target and bounds; PDB selector and budget; NetworkPolicy selector and types; quotas and LimitRange defaults; ServiceAccount name and annotations; ReplicaSet owner only; node labels, providerID, kubelet and OS versions, allocatable and Ready |

A file with an object of kind Secret, or a ConfigMap that carries data, is refused whole (`secret_object_refused`,
`configmap_with_data_refused`); other unexpected kinds are dropped and counted. Pods of one controller are kept up to five.
The reduction is idempotent, and the merge re-checks that the stored payload is in reduced form.

`kubernetes-manifest.json` records `source` (import or host), `status` (observed, or partial when a kind was forbidden or
missing, listed in `limitations`), the SHA-256 of the sanitized document (`evidence.sha256`), `kube_version`, `cluster`
(`server_host`: the API server host only, never the URL path or credentials; `name` when the export names one), `binding`
(the `eks.cluster` inventory id and how it was found: `named` (`--cluster`), `server_url` (host equals the cluster
endpoint), `node_instances` (node providerIDs are inventory instances tagged with one cluster), `recorded_name`, or
`unbound`), `exported_at`, `imported_at`, `counts` per kind, `removed` (counts per rule) and, for host mode, `host`
(instance, SSM command id, probe SHA-256). For import, only the file's base name is kept.

Decision: the objects stay one evidence document, not inventory resources. `merge_supplementary_evidence.py
--kubernetes-dir RUN/03-kubernetes` (the default when that sibling exists) adds call `k0001` (`service: kubernetes`,
`operation: kubectl-get-export`, `collection_method` local_file or ssm_run_command, `resource_ids` the bound cluster,
`response_complete` false for a partial export, which also makes the snapshot partial) with the payload at
`raw/kubernetes/k0001.json`; a host-mode export sets `read_only: false` like host evidence. The inventory, the scope and the
diagram audit are unchanged. Findings cite `k0001`, name the bound EKS cluster as `resource_id` and the workloads in their
target and observation; `04-review/kubernetes.json` (written by the review) lists per workload the facts and the findings
that name it, which the report's "Kubernetes workloads" table and the containers brief read. `supplement.py` reads
`RUN/03-kubernetes` (default next to scope.json) and plans the Inspector or ECR reads for the ECR images the user
workloads run, so import the export after `collect.py` and before `supplement.py`; when it arrives later, run
`supplement.py` again into a fresh directory and merge again.

## Software evidence (supplement.py)

Follow-up records that let the review see inside the workload's software, all describe/list/get calls planned from the
collected evidence (each with `resource_ids` and a locator; none starts a scan, creates an export or returns code or credentials):

| Record | Planned when | Kept |
|---|---|---|
| `inspector2 list-findings` | the account status (`inspector2.account-status`) reports the scan type ENABLED: one call per in-scope running EC2 instance (`resourceId`), Lambda function (`lambdaFunctionName`) and ECR image a task definition or, with a Kubernetes export, a user workload runs (`ecrImageRepositoryName` plus tag or digest); for EKS, per scoped repository neither uses, the images Inspector marks as in use (`ecrImageInUseCount >= 1`) | ACTIVE findings only, most severe first, at most `--max-findings` (50) per resource, so the record is `response_complete: false` and `truncated` says more exist. Per finding: type, severity, inspectorScore, CVE id, related ids, package name, installed version and release, fixed version, package manager, fixAvailable, exploitAvailable, resource id and image details, first and last observed. Descriptions, remediation text, file paths and code snippets of `CODE_VULNERABILITY` findings are never stored. |
| `inspector2 list-coverage` | as above, ten resources per call | resource id and type, scan type and mode, scan status code and reason, last scanned, image tags and in-use count |
| `ecr describe-image-scan-findings` | Inspector does not scan ECR (or its status is unreadable): each in-scope image a task definition or an exported Kubernetes workload runs | scan status, completion time, severity counts (complete) and at most `--max-findings` findings as CVE, severity, package and version |
| `eks list-insights`, `eks describe-insight` | every scoped cluster; details for ERROR and WARNING insights (at most ten) | status, category, Kubernetes version; deprecated API usage, replacement, stop-serving version and up to five client user agents; up to 20 affected resources |
| `eks describe-addon-versions` | after each `describe-addon`, at the cluster's Kubernetes version | default and latest compatible version, up to ten compatible versions |
| `eks list-fargate-profiles`, `eks describe-fargate-profile` | every scoped cluster (at most ten profiles) | the profile as returned; its pod execution role is followed like a node role |
| `codecommit get-folder` / `get-file` | as before, dependency manifests first (package.json, requirements.txt, pyproject.toml, pom.xml, build.gradle, *.csproj, packages.config, go.mod, Cargo.toml, Dockerfile, .python-version, runtime.txt, .nvmrc), plus the manifests of up to four first-level subfolders | file content at the pinned commit (20,000 characters) |

Environment variable values are never written: ECS `environment` lists and CodeBuild `environmentVariables` keep only
the names (and CodeBuild's value type), and Lambda `Environment.Variables` keeps only the keys; the record's
`provenance.redactions` names what was removed. Task definition container facts (image, CPU and memory, runtimePlatform,
healthCheck, readonlyRootFilesystem, privileged, user, log driver, `secrets` names, environment variable names) are read
from the stored `describe-task-definition` record.

## Workload scope (scope-resources.json)

`supplement.py` writes `scope-resources.json` next to its records, and `merge_supplementary_evidence.py` copies it into the derived snapshot. It lists every in-scope inventory resource with its reasons (`stack:<stack>/<logical id>`, `tag`, `in-scope-vpc:<vpc>`, `attached-to-scoped-instance`, `placement-context:<vpc>`, `account-level-governance`), the in-scope VPCs and the stack resource summaries (logical ID, physical ID, type). The review evaluates only these resources, and the diagram audit requires every one of them, plus architectural stack resources the inventory does not list, to be drawn.
