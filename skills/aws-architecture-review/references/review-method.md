# Assessment method

The starter helper checks public administrative SG ports, IMDSv2, EBS encryption/attachment, RDS public access/encryption/backups/resilience, S3 BPA, DynamoDB PITR, CloudTrail logging and log retention; `workload_rules.py` adds the workload checks (TLS listeners, IAM wildcards, alarm targets, ECR/ECS/EKS settings including the IMDS hop limit of EKS nodes, cluster-admin access entries and ECR lifecycle policies, EBS encryption by default, ElastiCache, Aurora, secrets rotation, Bedrock governance, autoscaling, backup plans, CI gates, Graviton, observability); `platform_rules.py` (2.1.5) adds account posture, lifecycle and edge rules listed in SKILL.md step 3; `software.py` adds the software checks below (vulnerable packages, scan coverage, container settings, EKS insights and add-ons, runtime and AWS SDK support). Configuration alone does not establish performance, complete cost/sustainability posture, recovery-test success or operating procedures.

| Pillar | Assess | Additional evidence |
|---|---|---|
| Operational Excellence | Ownership, observability, change management, runbooks, incident response | CI/CD, interviews, incident history |
| Security | Identity, least privilege, boundaries, encryption, detection, data protection | Policies, access paths, classification, controls |
| Reliability | AZ dependencies, isolation, backups/restores, RTO/RPO | Restore/failover/DR exercises |
| Performance Efficiency | SLOs, workload behavior, measurement, caching/async choices | Time-bounded metrics and load tests |
| Cost Optimization | Usage, idle resources, rightsizing, rates/commitments, operations | Billing, tags and staffing assumptions |
| Sustainability | Demand-relative utilization, schedules and data lifecycle | Utilization/demand and retention evidence |

Show all six pillars; unknowns remain UNKNOWN and unevaluated scores null. Tie severity to actual use and business importance. Do not assign identical risk mechanically to a disposable development database and a critical production database.

Use the [Modern DevOps](../../aws-modernization-pathway/references/modern-devops.md), [AI fit](../../aws-modernization-pathway/references/genai-ai-fit.md), [observability](../../aws-modernization-pathway/references/observability.md) and [messaging](../../aws-modernization-pathway/references/message-event-driven.md) references for evidence-backed supplemental findings. Workspace/queue/model/pipeline presence alone proves neither adoption value nor successful operation. Keep these findings within the existing six pillars.

## Findings contract

Each checks entry has id, rule_id, pillar, resource_id (null for workload/scope questions), status, severity, weight, evidence_ids, observation, recommendation, source_urls and confidence; account-level checks (2.1.6) also carry `enablement` (enabled, partial, not_enabled, not_in_plan, unknown, observed) and owner questions carry `question`. Status is PASS/FAIL/WARN/UNKNOWN/NOT_APPLICABLE. Severity is HIGH/MEDIUM/LOW/INFO, a local priority rather than official HRI/MRI. Use the [evidence levels](../../aws-as-is-analysis/references/workload-evidence.md): configuration, template_declared, source_declared, runtime_observed, measured, documented, inferred or unverified. Put the qualifier in the observation itself; a closing disclaimer is insufficient.

For manual findings, preserve automatic results and create a separate input snapshot containing additional evidence under the same checksum contract. Recalculate with `--checks FILE`. Do not invent a PASS without evidence. Each (rule_id, resource_id) pair represents one check; split different questions into different rule IDs. Use `assessment_reason` to explain a changed baseline judgment, severity, weight or pillar. Explain removals/workload exclusions in the report. Do not silently tune weights to obtain a more plausible score.

## Software checks (`software.py`)

`software.py` builds one record per in-scope component (ECS service, Lambda function, EC2 instance outside EKS, EKS
cluster, and CodeCommit repositories whose manifests no running component is linked to) from the task definitions,
Inspector and ECR scan records, EKS add-on, insight and Fargate records, the CodeCommit manifests read at a pinned commit
and the host probe's application manifests; `review.py` writes it to `04-review/software.json` (each component lists its
`finding_ids`). A repository is linked to an ECS service when an image tag is a prefix of the source commit, else when the
repository names match. Support dates come from `assets/lifecycle-tables.json` (`runtime_support`, `aws_sdk_support`, each
with a `checked_on` date and the vendor source); Java dates are Amazon Corretto's and the observation says so. Findings of
these rules carry `subject` (".NET Framework 4.8 in billing-api"), which the next steps quote, and `confidence`
`source_declared` when the version comes from a manifest.

| Rule | Pillar | Status and severity |
|---|---|---|
| `PACKAGE_VULNERABILITIES` | Security | FAIL HIGH: an active CRITICAL or HIGH Inspector finding with a fix; WARN MEDIUM: other active findings, or ECR basic findings (no fixed versions); PASS: scanned, none active. Counts by severity and the top packages installed -> fixed; a capped list is a lower bound. |
| `VULNERABILITY_SCAN_COVERAGE` | Security | PASS: Inspector covers it; WARN LOW: ECR basic scanning only (OS packages); WARN MEDIUM: scan type off, INACTIVE, not listed or no ECR result; UNKNOWN: status unreadable. Image coverage is judged only when the run collected software records. |
| `ECS_CONTAINER_PRIVILEGE` | Security | FAIL HIGH privileged; WARN MEDIUM root (user root/0, or unset with a linked Dockerfile lacking a non-root USER); UNKNOWN when unset and no Dockerfile was read; PASS. |
| `ECS_SECRETS_IN_ENVIRONMENT` | Security | FAIL HIGH: AWS_ACCESS_KEY_ID, AWS_SECRET_ACCESS_KEY or ECS_ENGINE_AUTH_DATA in `environment`; WARN MEDIUM: other secret-looking names (not `*_ARN`, `*_NAME`, `*_ID` ...) outside `secrets`; PASS. Names only; values are never collected. |
| `ECS_READONLY_ROOT_FILESYSTEM` | Security | WARN LOW when an essential Linux container lacks readonlyRootFilesystem; PASS. |
| `ECS_CONTAINER_HEALTH_CHECK` | Reliability | WARN LOW when an essential container has no health check; PASS. |
| `EKS_UPGRADE_INSIGHTS` | Reliability | FAIL MEDIUM: an upgrade-readiness insight in ERROR (deprecated APIs with replacement and stop-serving version); WARN MEDIUM: WARNING; PASS: all passing; UNKNOWN. |
| `EKS_ADDON_VERSION` | Operational Excellence | WARN LOW: an add-on older than the default version for the cluster's Kubernetes version; PASS. |
| `RUNTIME_END_OF_SUPPORT` | Security | FAIL HIGH past end of support (date shown); WARN MEDIUM within 365 days, or only a lower bound (`>=`) is declared; PASS with the date; Lambda runtimes stay with `LAMBDA_RUNTIME_DEPRECATED`. |
| `RUNTIME_UPGRADE_CANDIDATE` | Operational Excellence | WARN LOW for a supported older line with an upgrade path (.NET Framework 4.x, Java 8 and 11); never FAIL. |
| `AWS_SDK_END_OF_SUPPORT` | Security | FAIL HIGH: Java 1.x, JavaScript v2, Go v1, .NET 3.x past end of support (Boto 2 has no date); WARN MEDIUM within 365 days; PASS for a current major version. |

x86 tasks and nodes stay data (`platform.cpu_architecture`) for the containers specialist; `GRAVITON` already lists them,
so no failing finding is added. Mutable image tags stay with `IMAGE_TAG_TRACEABILITY` and `ECR_TAG_IMMUTABILITY`.

## Kubernetes checks (`k8s_rules.py`)

Only when the snapshot holds a Kubernetes export (evidence `k0001`, service `kubernetes`, imported with the start option
`k8s`; see the [data contract](../../aws-as-is-analysis/references/data-contract.md#optional-kubernetes-evidence-k8s_importpy)).
User workloads are Deployments, StatefulSets, DaemonSets and pods without a controller outside kube-system, kube-public,
kube-node-lease and the add-on namespaces (amazon-cloudwatch, aws-observability, amazon-guardduty,
amazon-network-flow-monitor, karpenter, cert-manager, gatekeeper-system, kyverno) unless scope.json lists them in
`kubernetes_inspection.include_namespaces`. Each rule yields one check per cluster (`resource_id` the bound EKS cluster,
`target` "Kubernetes workloads in <cluster>"), naming the workloads it concerns in the observation; `04-review/kubernetes.json`
lists per workload the facts and the findings that name it. A kind the export could not read makes the rules that need it
UNKNOWN. Each check cites `k0001` and an EKS best-practices or Kubernetes documentation page. The images the workloads run
are software components of kind `k8s.image` (above), so their vulnerabilities and runtimes use the software rules.

| Rule | Pillar | Status and severity |
|---|---|---|
| `K8S_SINGLE_REPLICA` | Reliability | WARN MEDIUM: a Deployment or StatefulSet with one replica and no HPA minimum above one; PASS. |
| `K8S_DISRUPTION_BUDGET` | Reliability | WARN LOW: a multi-replica Deployment or StatefulSet no PodDisruptionBudget selects; PASS; UNKNOWN when PDBs were not readable. |
| `K8S_HEALTH_PROBES` | Reliability | WARN MEDIUM: a container of a workload behind a Service has no readiness probe; WARN LOW: other containers without readiness or liveness probes; PASS. |
| `K8S_ZONE_SPREAD` | Reliability | WARN LOW: a multi-replica workload without zone topology spread or zone anti-affinity while the nodes span several zones; PASS; NOT_APPLICABLE when all nodes are in one zone. |
| `K8S_RESOURCE_REQUESTS` | Cost Optimization (related Performance Efficiency) | WARN MEDIUM: containers without CPU or memory requests, counting limits and LimitRange defaults as the API server applies them; PASS. |
| `K8S_MEMORY_LIMITS` | Performance Efficiency (related Reliability) | WARN LOW: containers without a memory limit; PASS. |
| `K8S_AUTOSCALING` | Performance Efficiency (related Cost Optimization) | WARN LOW: a multi-replica Deployment or StatefulSet no HPA targets (an input for the specialist); PASS; UNKNOWN when HPAs were not readable. |
| `K8S_PRIVILEGED_CONTAINER` | Security | FAIL HIGH: a privileged container or a hostPath volume in a user workload; PASS. |
| `K8S_HOST_NAMESPACE` | Security | WARN MEDIUM: hostNetwork, hostPID or hostIPC; PASS. |
| `K8S_PRIVILEGE_ESCALATION` | Security | WARN MEDIUM: allowPrivilegeEscalation set to true; WARN LOW: not set to false (Linux allows escalation by default); PASS. |
| `K8S_CAPABILITIES_DROP` | Security | WARN LOW: containers that do not drop ALL Linux capabilities; PASS. |
| `K8S_SECCOMP_PROFILE` | Security | WARN LOW: containers without a RuntimeDefault or Localhost seccomp profile on the pod or the container; PASS. |
| `K8S_READONLY_ROOT_FS` | Security | WARN LOW: containers with a writable root file system (the restricted Pod Security Standard does not check it); PASS. |
| `K8S_SERVICE_ACCOUNT_TOKEN` | Security | WARN LOW: pods that mount a Kubernetes API token while neither the pod nor its ServiceAccount sets automountServiceAccountToken: false; PASS; UNKNOWN when ServiceAccounts were not readable. |
| `K8S_DEFAULT_SERVICE_ACCOUNT` | Security | WARN LOW: workloads running as the namespace's default ServiceAccount; PASS. |
| `K8S_POD_SECURITY_ADMISSION` | Security | WARN MEDIUM: application namespaces without a `pod-security.kubernetes.io/enforce` label of baseline or restricted; PASS. |
| `K8S_NAMESPACE_QUOTA` | Reliability | WARN LOW: application namespaces with neither a ResourceQuota nor a LimitRange; PASS. |
| `K8S_RUN_AS_NON_ROOT` | Security | WARN MEDIUM: runAsUser 0 or runAsNonRoot false; WARN LOW: neither runAsNonRoot nor a non-zero runAsUser set; PASS. |
| `K8S_IMAGE_TAG` | Security | WARN LOW: images referenced by `latest` or without a tag or digest; PASS. |
| `K8S_IMAGE_REGISTRY` | Security | WARN LOW: images from public registries outside Amazon ECR (Docker Hub, Quay, GitHub, registry.k8s.io, ...); ECR Public and private registries pass. |
| `K8S_LOAD_BALANCER_SCHEME` | Security | WARN MEDIUM: a LoadBalancer Service that is internet-facing (scheme annotation, or the matching load balancer's Scheme in the inventory) or has no internal annotation; PASS when all are internal. |
| `K8S_NETWORK_POLICY` | Security | WARN LOW: a namespace with user workloads and no NetworkPolicy, or with policies but no default-deny ingress policy (empty podSelector, Ingress, no ingress rule); PASS; UNKNOWN when NetworkPolicies were not readable. |
| `K8S_REMOVED_API_VERSION` | Operational Excellence | WARN MEDIUM: objects whose last kubectl apply or served apiVersion is not served in the cluster's next minor version (`kubernetes_removed_apis` in `assets/lifecycle-tables.json`, from the Kubernetes deprecation guide); PASS; NOT_APPLICABLE without apply records. EKS upgrade insights (`EKS_UPGRADE_INSIGHTS`) judge the API calls; this rule judges the manifests. |

Use a host-derived snapshot for [SSH/SSM evidence](../../aws-as-is-analysis/references/host-inspection.md). Deployed package/dependency/path metadata is a clue, not proof of vulnerable versions, compatibility, database schemas or traffic. Preserve host partial coverage and remote-execution side effects.

## Local scoring

PASS=1, WARN=0.5, FAIL=0. Pillar score is 100 times the weighted judged value divided by judged weight. No judged weight yields null, not zero or 100. Evidence coverage is judged count divided by judged plus UNKNOWN count; exclude NOT_APPLICABLE from both denominators. Weight must be an integer from 1 to 5.

Checks are resource-level, so services with many resources can dominate a pillar. Show pillar scores rather than a misleading total. Neither UNKNOWN nor successful API collection is proof of architecture quality.

The helper emits `checks.baseline.json`, `scorecard.baseline.json` and
`assessment-basis.json` alongside the final scorecard. Baseline scores are the
automatic subset, not a second overall health rating. The basis records rule-set
version, check/scope fingerprint, additions, removals and modified scoring fields.
It detects structural differences, not the truth of human judgments.

Compare scores only with aligned workload scope, rules, weights and interpretation.
A matching fingerprint is necessary, not sufficient: changed manual rule semantics
also need disclosure. If scope or checks differ, explain the difference rather than
claiming improvement/deterioration. Do not leave excluded tooling in the workload
score without explicitly showing that inclusion.

## Qualitative grades

Readers see a grade per pillar before any number. The grade is a fixed reading of the judged
checks and can always be traced to the findings behind it (the report shows the driving rules in
the tile). First matching rule wins:

| Grade | Rule | Meaning for the reader |
|---|---|---|
| Fix first (`critical`) | at least one FAIL with HIGH severity | A high-severity item exists; worth settling before any modernization step |
| Needs work (`weak`) | any FAIL, or three or more WARN | Failures or several warnings; worth planning in the first wave |
| Watch | one or two WARN, or any UNKNOWN item | Minor warnings or open questions the configuration cannot answer; confirm with evidence |
| Sound | every judged check PASS (at least one judged) and no UNKNOWN item | Keep as is and re-check on change |
| Unassessed | nothing judged and nothing unknown | No judged evidence yet |

Grades are not AWS Well-Architected Tool ratings and do not replace the numeric local score,
which stays in the method appendix and feeds pathway ranking. `report_kit.grade_pillar`
implements the rubric; keep the table and the code in step.

## Interpretation cautions

Evaluate protocol, port and public IPv4/IPv6 ranges within the same SG permission; ICMP values are not TCP ports. PubliclyAccessible is a configuration signal, not a connectivity test. Aurora MultiAZ=false alone does not prove poor resilience; inspect cluster members and failover placement.

Combine account and bucket S3 BPA per flag; public policy/ACL analysis remains separate. CloudTrail presence does not establish logging health without status evidence. Unattached EBS is an optimization candidate, not authorization to delete. Enabled backups do not prove a successful restore.

An empty service list does not establish absence of external monitoring, backups,
CI/CD or manual recovery procedures. Judge the observed configuration check and
keep the broader operating capability UNKNOWN until supported. Template-defined
database engines/backups describe intended deployment. Confirm live configuration
or keep the runtime question open. Production-oriented severity for a workshop or
development baseline must be labeled as an explicit assessment assumption.

### "Not enabled" answers are judgements, not gaps

Some APIs answer with an error that is itself the finding: `InvalidAccessException` from Security Hub means the service is off, `AWSOrganizationsNotInUseException` means a standalone account, `SubscriptionRequiredException` from the support or Health API means a Basic/Developer support plan. The collector records these as `status: not_enabled`; `score()` accepts them as judged evidence. The rules never turn an account-wide service that is off into FAIL: Security Hub, GuardDuty, Config, Inspector, Access Analyzer, Compute Optimizer and Organizations membership are WARN with an `enablement` state (`enabled`, `partial`, `not_enabled`, `not_in_plan`, `unknown`, `observed`) and a recommendation phrased as a suggestion: what the service does, what enabling it would add for this workload (its own EC2/ECR/Lambda/S3 counts, whether GuardDuty already runs, the IaC share), and when leaving it off is a reasonable choice. The customer may run another tool, have no compliance obligation or have chosen not to pay for it; the report explains and proposes, it does not order. A missing support plan is an owner question (Trusted Advisor is a benefit of the plan, not a control the workload failed). Denied or failed calls stay UNKNOWN. The assessment report renders these states in its account-level table (Enabled / Partially enabled / Not enabled / Not in support plan / Could not read / Observed, plus a `Consider` tag) and adds a card per service worth considering with three parts: what it is, what enabling adds, and the workload-specific suggestion.

### Documented empty answers are judgements, not gaps

Some APIs answer "nothing is attached" with an empty body and exit code 0.
`wafv2 get-web-acl-for-resource` is the known case: an empty response means no Web
ACL is associated with the resource. The supplementary-evidence merger keeps an
allow-list of such operations (`EMPTY_MEANS_ABSENT`); for them the collector records
the payload as `{}` and the merger marks the record `empty_response_meaning`. The
`SEC_WAF` rule then judges an internet-facing application load balancer WARN (no Web
ACL), PASS (a Web ACL is present) or UNKNOWN (no WAF evidence collected or the query
was denied). Every other operation keeps the rule "never manufacture a successful
empty result from blank stdout". Field case: 2026-10-30, the empty WAF answer was
recorded as `validation_error` and the check stayed UNKNOWN; this is the fix.

`findings.json` records `as_is_snapshot` (path, resource count, inventory hash) so
the unified report reads the same snapshot the review judged. When host or
supplementary evidence has been merged into a later `03-as-is-*` directory, point
`review.py --as-is` at that directory; `assessment_report.py` follows the pointer and
fails if it is missing rather than silently reading another snapshot.

## HTML report

`review.py` renders `review.html` from findings, scorecard, inventory and manifest with the
shared `scripts/report_kit.py` (standard library only, inline SVG, no JavaScript, no external
fonts or assets). Sections: hero and KPI tiles, local pillar-score bars with evidence coverage,
judgement donut and per-pillar stacked bars, fail/warn by severity, the final AS-IS diagram or
a draft notice, inventory-by-type bars with collection coverage, findings grouped per pillar
(fail/warn/unknown first, passed checks collapsed) and scope limits. Every number comes from the
JSON artifacts; the chart kit never infers judgements. Status colours mark PASS/WARN/FAIL/UNKNOWN
and the single orange accent marks the lowest judged pillar. The English draft is the canonical
source; localize it with the output-language workflow instead of editing the helper output.
Keep `report_kit.py` identical in both skills (tests enforce this). With `--run-metadata`, the report adds a Run provenance section (LLM model, total inference time, total tokens) from the agent-declared `run-metadata.json`; see the aws-mcp-setup [run metadata](../../aws-mcp-setup/references/run-metadata.md) reference.

https://docs.aws.amazon.com/wellarchitected/latest/framework/welcome.html
