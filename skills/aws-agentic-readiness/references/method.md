# Agentic readiness: method

## Why the account is a primary input

A repository-only ARA run reads source, IaC, CI/CD and configuration. When the infrastructure was created in the
console, or the IaC drifted, or a control lives only in the account (a CloudTrail trail, a web ACL, an alarm), it
cannot judge it, and a workload whose repository holds no IaC is hard to assess at all. This toolkit already reads
the account read-only, so the account answers the questions it can, and the repositories answer the questions only
source can answer. The questions, severities, priorities and tier rules stay those of the vendored definition, so the
result keeps the ARA vocabulary and contract.

## Evidence per question

`assets/account-questions.json` gives every one of the 43 questions a basis:

| Basis | Questions | Account evidence |
|---|---|---|
| account | AUTH-Q2, OBS-Q2, ENG-Q1, ENG-Q3, ENG-Q5 | IAM wildcard and PassRole checks; alarm coverage and alarm targets; IaC coverage, stack drift, Config recorder; ECS deployment circuit breaker; RDS, EBS, S3 and ElastiCache encryption at rest |
| account+source | API-Q2, API-Q6, API-Q7, API-Q8, AUTH-Q1, AUTH-Q5, AUTH-Q6, AUTH-Q7, STATE-Q5, DISC-Q3, OBS-Q1, OBS-Q3, ENG-Q2 | API Gateway APIs; queues, state machines, topics, EventBridge rules; WAF rate-based rules, API Gateway stage throttling and usage plans; API Gateway authorizers, load balancer authenticate actions and Cognito; usage plans that bind API keys; Secrets Manager rotation and secrets in task definitions; CloudTrail, access logs, log retention; Glue Data Catalog; X-Ray on Lambda functions and API Gateway stages, tracing sidecars in ECS task definitions, ADOT or CloudWatch observability add-ons on EKS; custom metric namespaces; pipeline test stage |
| source | the other 25 | none: idempotency, compensation, concurrency, error bodies, field-level data scoping, residency statements, schema versioning and API tests are in code and documentation |

The account result of a question is `gap` when a judged check fails or warns or a fact shows the control missing,
`pass` when every judged item passes, and `unknown` when nothing was judged. For `pass_only` facts (an API Gateway
API, a Glue catalog, an event bus) their presence can pass a question, and their absence is not a gap.

## Combining

| Account | Repositories | Result |
|---|---|---|
| gap | any | finding, at the definition's severity for the resolved agent scope (the higher of both sides) |
| any | a finding | finding (the repository's text, effort and phase; the account observations added) |
| pass | pass or none | pass |
| none (source-only question) | pass | pass |
| none (source-only question) | none | `not_evaluated_source`: a repository is needed |

For AUTH-Q1 and STATE-Q5 (identity and rate limits at the entry point), a control on either side is enough: an
authenticate action or a web ACL with a rate-based rule passes the question even when the repository analysis
reported the gap (`resolved_by_account`), and a load balancer without them, with no repository analysed, is
`not_evaluated_source`, because the application may authenticate in code.

`not_evaluated_source` is an extension of the contract's evaluation statuses, accepted only in a report whose
`metadata.evidence_mode` is `account`. The report also carries `metadata.coverage` (`judged`, `needs_repository`,
the repositories analysed, the repositories that need a local checkout) and `classification.lower_bound`. Since a
question without evidence never produces a finding, the tier of a report with `needs_repository` questions is a lower
bound: analysing the repositories can only add findings.

Each finding's `evidence` is `{file, lines, evidence_ids, resources}`: `file` is `<repository>/<path>` for a
repository finding, or the first resource ARN for an account finding; `evidence_ids` and `resources` name the
collected calls and the ARNs. `ara_metadata.evidence_sources` lists every side's verdict with its evidence level
(`configuration` for the account, `source_declared` for a repository).

## Agent scope

The person's `ara-scope` when given; else `write-enabled` when any repository analysis resolved it so; else
`read-only`, the definition's default when the write surface is unknown. The scope decides the severity of the
conditional and scope-calibrated questions as the question bank describes.

## Limits

- The account answers configuration, not behaviour: CloudTrail on does not show that the application logs the
  principal of each write; an alarm does not show that it is tuned to error rates.
- API Gateway method-level IAM authorization and per-route throttling of HTTP APIs beyond the default route are not
  read; X-Ray and Application Signals on EC2 instances are not collected.
- CodeCommit is read at the commit the default branch points to, capped at 2,000 files and 20 MB per repository;
  binary and vendored files are skipped. Other Git hosts need a local checkout.

## Schema check

`ara.py validate` (and `finish`) checks each repository bundle against the vendored `references/04-output-contract.md`:
the four files; the top-level keys (extra keys are warnings); the 13 per-finding fields and `ara_metadata`, with the
conditional trio and the DATA-Q1 sub-checks; each of the 43 questions exactly once across `findings[]` and
`evaluations[]`; tier and counts derived from the findings; the sidecar; a self-contained HTML; no secret-looking value
left. The workload report passes the same check. The portfolio bundle is checked for its files, keys, sidecar and
repositories.

## Comparing with AWS Transform

```bash
python3 scripts/ara.py compare --reference <aws-transform>/<name>-ara-report.json \
  --candidate "$RUN_DIR/04-agentic-readiness/services/<name>/agentic-readiness-analysis/<name>-ara-report.json" --markdown
```

Compare a repository report with an AWS Transform run of the same repository; the workload report adds the account
and is not expected to match it.
