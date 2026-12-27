# Agentic readiness: method

## Why a separate layer

ARA is a design-time review of one repository. It reads source, IaC, CI/CD and configuration, and it cannot see
what was created in the console, IaC that drifted, or controls that live in the account rather than in the code.
This toolkit already reads the account read-only, so it adds that view next to the ARA verdict instead of folding it
in. Folding it in would make the tier differ from an AWS Transform run of the same repository for reasons a reader
cannot see; keeping it separate keeps both comparable.

## Inputs

| Input | Where it comes from | Evidence level |
|---|---|---|
| ARA findings and evaluations | `04-agentic-readiness/services/<name>/agentic-readiness-analysis/<name>-ara-report.json` | `source_declared` |
| Account checks | `04-review/findings.json` (rule IDs in `assets/corroboration.json`) | `configuration` |
| WAF rate-based rules | the `wafv2 get-web-acl-for-resource` response behind a passing `SEC_WAF` check | `configuration` |
| Lambda tracing | `TracingConfig.Mode` of the in-scope Lambda functions in the inventory | `configuration` |

No AWS call is made for corroboration. A question whose account evidence was not collected, was denied, or applies
to no in-scope resource is `not checkable`; it is never guessed.

## Questions and limits

| ARA question | Account evidence | Limit |
|---|---|---|
| AUTH-Q5 credential management | `SECRET_ROTATION`, `ECS_SECRETS_IN_ENVIRONMENT` | Credentials the application builds or reads outside the account are seen only in the repository. |
| AUTH-Q6 audit logging | `CLOUDTRAIL_LOGGING`, `ELB_ACCESS_LOGS`, `CLOUDFRONT_LOGGING` | Account logs record AWS API calls and HTTP requests, not the agent or user an application action was taken for. |
| STATE-Q5 rate limiting | `SEC_WAF`, `CLOUDFRONT_WAF`, rate-based rules in the associated web ACL | API Gateway stage throttling is not collected. A web ACL without a rate-based rule does not limit request rates. |
| OBS-Q1 tracing | Active X-Ray tracing on in-scope Lambda functions | X-Ray and Application Signals settings of containers and instances are not collected. |
| OBS-Q2 alerting | `ALARM_COVERAGE`, `ALARM_NOTIFICATION_TARGET` | Alarms show that thresholds and notifications exist, not that they are tuned to error rates and latency. |
| ENG-Q1 infrastructure governance | `IAC_COVERAGE`, `STACK_DRIFT` | Resources managed outside CloudFormation (for example Terraform) count as unmanaged. |

The account result of a question is `pass` when every judged check passes, `gap` when any fails or warns, and
`unknown` when nothing was judged. It applies to the whole workload; the same account result sits next to the verdict
of every repository.

## Results

| Repository verdict | Account result | Result | Reading |
|---|---|---|---|
| finding | pass | resolved by account | The control exists in the account although the repository does not declare it. Worth moving into code; the ARA finding stays. |
| finding | gap | confirmed | Both sides show the gap. |
| pass | pass | confirmed | Both sides show the control. |
| pass | gap | conflicts | The repository declares the control, the account does not have it (drift, another environment, or not deployed). |
| N/A or not evaluated | any | not checkable | ARA did not judge the question for this repository. |
| any | unknown | not checkable | No judged account evidence. |

## Schema check

`ara.py validate` (and `finish`) checks each per-repository bundle against the vendored
`references/04-output-contract.md`:

- the four files `<name>-ara-report.{md,json,html}` and `<name>-ara-report.metadata.json`;
- the top-level keys `repo_name`, `metadata`, `classification`, `counts`, `findings`, `evaluations`,
  `remediation_roadmap`, `recommended_actions` (extra keys are allowed and listed as warnings: clients add some);
- `metadata.analysis_type == "ara"`, `td_version`, an ISO date, and the same three fields in the sidecar;
- the 13 per-finding fields and `ara_metadata` (`native_severity`, `safety_impact`; the conditional trio on API-Q4,
  STATE-Q1, AUTH-Q6, DATA-Q1, DATA-Q2; `data_q1_subchecks` on DATA-Q1); unified severity mapped from the native one;
  `category_display` mapped from `category`; priority against the static table (a difference is a warning);
- every one of the 43 question IDs of the vendored question bank exactly once across `findings[]` and `evaluations[]`;
- `classification` counts, tier and sub-qualifier as the classification table derives them from the findings, and
  `counts` consistent with the findings;
- an HTML file that fetches no external asset, and no secret-looking value left after redaction.

The portfolio bundle is checked for its four files, its top-level keys, `analysis_type: portfolio-ara`, the sidecar
with `portfolio_name_source`, and the same repositories as the plan. A bundle that passes can be consumed by the
portfolio definition and by planning definitions that read ARA JSON.

## Comparing with AWS Transform

```bash
python3 scripts/ara.py compare --reference <aws-transform>/<name>-ara-report.json \
  --candidate "$RUN_DIR/04-agentic-readiness/services/<name>/agentic-readiness-analysis/<name>-ara-report.json" --markdown
```

It prints whether the tier and the BLOCKER IDs match and lists every question whose outcome differs (native
severity of a finding, or the evaluation status). Results on the sample Spring Boot repository are in
[docs/VALIDATION.md](https://github.com/aws-samples/sample-modernization-assessment-skills-for-aws/blob/main/docs/VALIDATION.md#agentic-readiness-ara).
