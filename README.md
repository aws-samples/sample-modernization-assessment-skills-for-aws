# AWS Modernization Assessment Skills

**English** · [한국어](README.ko.md)

**Demo reports:** [English](https://aws-samples.github.io/sample-modernization-assessment-skills-for-aws/examples/assessment-shopnow-en.html) · [Korean](https://aws-samples.github.io/sample-modernization-assessment-skills-for-aws/examples/assessment-shopnow-ko.html) (demo workload `shopnow`, identifiers masked)

These agent skills run an AWS modernization assessment of one workload as a repeatable
procedure. You install them into **Kiro CLI, Claude Code or Codex**, give the agent an account and
a workload, and receive one report. The report opens with modernization: where the workload stands
on seven modernization directions, and the top recommendations with why each is worth doing. It
then shows the current architecture, the six Well-Architected pillars with the findings behind
their grades, five Specialist SA Agent reviews, a combined target architecture and the evidence.

The agent does the analysis and writes the report. Helper scripts do the steps that must come out
the same every time: collection, checks, grading, diagrams, rendering and validation.

> **Sample code, not for production use.** This repository is sample code that shows one
> approach. Review it with your security, legal and compliance teams before you use it in your
> environment, and run it only against accounts you are authorized to assess. Reports are drafts
> written with AI assistance.

## What the report looks like

![Executive summary: what was assessed, the counts of key issues, failed checks, warnings and open questions, and the seven modernization directions at a glance](docs/img/en/report-at-a-glance.png)

![Current architecture drawn from the observed configuration: one view per VPC and one for the regional services, picked with the chips above the drawing; resources placed by Availability Zone and subnet, security groups as frames, single points of failure marked](docs/img/en/report-current-architecture.png)

![A Specialist SA Agent's review: what it sees, what it would leave for now and why, and each recommendation with the current state, the proposed change and its value](docs/img/en/report-specialist.png)

The screenshots come from a Claude Code run against the demo workload `shopnow` (7 CloudFormation stacks,
71 resources). Open the complete reports of that workload in your browser:
[English](https://aws-samples.github.io/sample-modernization-assessment-skills-for-aws/examples/assessment-shopnow-en.html) and [Korean](https://aws-samples.github.io/sample-modernization-assessment-skills-for-aws/examples/assessment-shopnow-ko.html)
(`lang ko`). The same files are in [docs/examples](docs/examples). The account ID, the user and profile names, resource IDs, load balancer IDs, the
organization ID, public IP addresses and the random parts of generated names are replaced with examples.

## Quick start

Step-by-step guides with screens for each client:
[Kiro CLI](docs/guides/kiro-cli.md) · [Claude Code](docs/guides/claude-code.md) · [Codex](docs/guides/codex.md).
Every command and option is in the [reference](docs/REFERENCE.md).

### 1. Install

You need Python 3.11 or later (`python3`; on Windows `py -3` or `python`) and `curl`.

```bash
# macOS, Linux, WSL or AWS CloudShell
curl -fsSL https://github.com/aws-samples/sample-modernization-assessment-skills-for-aws/releases/latest/download/install.sh | sh
```

```powershell
# Windows, PowerShell 5.1 or 7 (a normal window, not "Run as administrator")
irm https://github.com/aws-samples/sample-modernization-assessment-skills-for-aws/releases/latest/download/install.ps1 | iex
```

If the installer asks you to, add `~/.local/bin` to your PATH (`export PATH="$HOME/.local/bin:$PATH"`,
and the same line in `~/.zshrc` or `~/.bashrc`). Then check it with `moda-skill version`. Offline
installs, mirrors and what the installer changes are in the
[reference](docs/REFERENCE.md#installer-details).

### 2. Set up a project

```bash
mkdir my-assessment && cd my-assessment
moda-skill config --harness kiro               # or claude | codex
moda-skill doctor
```

`config` copies the stage skills and the `/moda-skill` entry skill into the client's project skill
folder, adds the AWS Knowledge MCP server and downloads the two pinned companion skills. On Kiro
CLI it also installs the small-model agent the report translation runs on. It also registers the
read-only guard and the stop gate ([safety controls](docs/SAFETY.md)); each client asks you to
trust them once, and a run starts only when the guard runs. `doctor` should report `local_prerequisites_ready` and `mcp: connected`.

### 3. Run

Open the client in that folder:

| | Kiro CLI | Claude Code | Codex |
|---|---|---|---|
| Open | `kiro-cli chat` | `claude` | `codex` |
| Trust the project hooks | Trust the workspace when asked | Accept them at session start | Trust the folder, then `/hooks` and `t` |
| Turn off per-command prompts | `/tools trust-all` | `--dangerously-skip-permissions` | `-a never -s danger-full-access` |
| Model and effort | `/model`, then the effort setting | `/model`, `/effort high` | `/model` or `-m <model> -c model_reasoning_effort=high` |
| Start | `/moda-skill start ...` | `/moda-skill start ...` | `$moda-skill start ...` |

```text
/moda-skill start profile assessment region us-east-1 workload shopnow tag Project=shopnow lang ko
```

A run makes several hundred tool calls, which is why the table turns the per-command prompts off;
the hooks still check every shell command and file edit. The agent verifies the account, confirms
the scope with you in one message (without asking again for what you already gave), runs the five
stages and writes the report. Options such as host inspection (`ssm`), Kubernetes (`k8s`) and
`write-ok` are listed in the [reference](docs/REFERENCE.md#start-options).

## What the report contains

`assessment.html` is one file with five pages, a menu and previous/next links:

| Page | What it holds |
|---|---|
| 1 · Executive summary | Scope; the seven modernization directions and the two foundations, each with its status and the reason in one line; the top five recommendations with the current state, the change and why it is worth doing; the Well-Architected review with the key improvements and where to start; how the report was produced (AI tool, model, tokens per model) |
| 2 · AS-IS architecture | The current architecture drawn from the collected configuration, the collection coverage, the resource mix, software and images (runtime, image, vulnerabilities), and Kubernetes workloads when an export was given |
| 3 · Well-Architected pillars | Grade per pillar with the checks that decide it, the key issues with their suggestion, and the failed and warned checks with open questions; local security checks next to imported [Service Screener](skills/aws-architecture-review/references/service-screener.md) results |
| 4 · Modernization recommendations | The five Specialist SA Agent reviews (what they see, what they set aside and why, each recommendation with its value, quantitative evidence and prerequisites, and a diagram), the combined target architecture, and the nine directions with why or why not |
| Appendix | Evidence, method and provenance, all findings, account-level services, reference material, terms |

The report is written in English. With `lang ko` (or another language tag) the finished report is
translated once at the end into `06-assessment-ko/`, and the English report stays next to it.

Everything a run produces stays in one folder:

```text
artifacts/<workload>/<UTC run id>/
  scope.json, run-metadata.json        confirmed scope; AI tool, model and usage
  01-setup/            account and permission verification
  02-toolkit/          MCP, renderer and tool checks
  03-as-is/            inventory, raw evidence, collection manifest
  03-supplementary/    follow-up reads (task definitions, images, scan findings, source manifests)
  03-kubernetes/       sanitized Kubernetes export (only with k8s)
  03-as-is-enriched/   the merged evidence the review reads
  04-review/           findings, scorecard, software.json, kubernetes.json, diagrams/
  05-modernization/    specialist reviews and diagrams, pathways, target diagram
  06-assessment/       assessment.html and assessment.md (English)
  06-assessment-ko/    the translated report, with lang ko
  localization-work/   translation plan and checks
```

## What the assessment looks at

- **The workload's AWS configuration.** Every tagged service (Resource Groups Tagging API), the
  inventory of the default and discovered services, CloudFormation templates and stack drift, and
  the account posture: Security Hub, GuardDuty, Config, Inspector, Access Analyzer, Compute
  Optimizer, Trusted Advisor, Health, Organizations and Cost Explorer spend by service.
- **Containers and images.** ECS task definitions and tasks (image, CPU and memory, health check,
  user and privileges, secrets passed as references), ECR images and their scan findings, EKS
  node groups, add-ons and their latest compatible versions, upgrade insights and Fargate profiles.
- **Software.** Amazon Inspector findings for the instances, functions and images the workload
  runs (CVE, package, installed and fixed version); runtime, framework and AWS SDK versions with
  their support dates; dependency manifests and their versions from the workload's repositories.
- **Optional, with your consent.** Host inspection over SSM Run Command (`ssm <instance-id>`), and
  Kubernetes workloads (`k8s`): replicas, requests and limits, probes, HPA and PDB, security
  context, images. See [safety controls](docs/SAFETY.md#kubernetes-inspection).

Data contents are never read: no S3 objects, database rows, log events or secret values, no
environment variable values, and no Kubernetes Secrets or ConfigMaps.

## How judgements are made

- **Each finding points to its evidence.** A finding names the resource and the raw evidence file,
  and says whether the evidence came from API configuration, a template or source declaration, a
  scan or a measurement on a host. What cannot be determined is reported as unknown, not estimated.
- **Grades come with their reasons.** Each pillar gets a grade by a published rule, and every grade
  tile shows the checks that decided it. Numeric scores appear only in the appendix.

  | Grade | Rule (the first rule that matches applies) |
  |---|---|
  | Fix first | any high-severity FAIL |
  | Needs work | any FAIL, or three or more WARN |
  | Watch | one or two WARN, or any open question (UNKNOWN) |
  | Sound | every judged check passed and no open question |
  | Unassessed | no judged checks |

- **Five Specialist SA Agents.** Container & Serverless, Database, Data Analytics, GenAI and DevOps.
  Each is an AI agent in the role of an AWS specialist SA: it reviews its area and draws the
  proposed change. Each recommendation names the resources, why it is worth doing, an alternative
  (improving the current setup counts), how to undo it and the evidence. Each option it sets aside
  says why not now and what would change the view. "No change for now" is a valid review.
- **Seven directions and two foundations.** Container, Serverless, Managed Services, Managed
  Database, Managed Analytics, GenAI and Open Source, plus Modern DevOps and Cloud Native, are each
  rated recommended, recommended when conditions are met, not recommended or not assessed, with
  the reason in the same table.
- **Numbers have a source.** Costs are AWS Price List API On-Demand prices with their basis, not a
  bill forecast. A validator rejects advice that cites references that do not exist, states
  amounts, schedules or improvement percentages without a source, or uses promotional wording.
  Services such as AWS Transform or Amazon Inspector are suggested only when a finding calls for
  them (an outdated runtime, a vulnerable package, a resource no scan covers).

## How it works

![How a run works: you start it; the main agent in Kiro CLI, Claude Code or Codex follows the five stage skills and runs the helper scripts; the helpers read the AWS account read-only; Specialist SA Agent and translator sub-agents add their parts; hooks check every command; you receive assessment.html](docs/img/en/how-it-works.svg)

| Stage | Skill | Produces |
|---|---|---|
| 0 | [moda-skill](skills/moda-skill/SKILL.template.md), [aws-skills-install](skills/aws-skills-install/SKILL.md) | The `/moda-skill` entry point; installation with hash checks; MCP configuration |
| 1 | [aws-cli-setup](skills/aws-cli-setup/SKILL.md) | Verified account and access, and the confirmed scope |
| 2 | [aws-mcp-setup](skills/aws-mcp-setup/SKILL.md) | AWS Knowledge MCP, companion skills, tool checks, run metadata |
| 3 | [aws-as-is-analysis](skills/aws-as-is-analysis/SKILL.md) | Inventory, account posture, raw evidence, container, image and software facts, optional host and Kubernetes inspection |
| 4 | [aws-architecture-review](skills/aws-architecture-review/SKILL.md) | Findings and grades for the six pillars, the current-state diagram |
| 5 | [aws-modernization-pathway](skills/aws-modernization-pathway/SKILL.md) | Specialist SA Agent reviews, directions, target diagram, the report and its translation |

Each skill is a `SKILL.md` the agent follows, helper scripts in `scripts/` and references in
`references/`. Every stage checks that the account and run ID match the previous stage.
Architecture diagrams are drawn by code (`diagram.py`) from the collected configuration, with the
official AWS icons from the companion skill `aws-diagram-design`; no model draws them. The two
companion skills, `aws-diagram-design` and `aws-bento-deck`, are downloaded at
[pinned commits](skills/aws-mcp-setup/assets/dependencies.lock.json) with their licenses.

### Models

Use a mid-level or larger model at effort `high` or above. This is a recommendation, not a gate.

| Client | Recommended | Tested with |
|---|---|---|
| Claude Code | A Claude model at Sonnet level or above | `claude-opus-5-5` |
| Codex | A mid-level or larger GPT model (not mini, nano or luna) | `openai.gpt-6-astra` |
| Kiro CLI | Either of the above | `claude-opus-5.5` |

Small models tend to skip steps and give shallower recommendations. `/moda-skill start` reads the
session's model and effort from the client's own records and prints the recommendation in one
line; the report records the model and says so when a small one was used. The tiers are in
[models.json](skills/moda-skill/assets/models.json).

The report translation runs at low effort by design, on a small model: Claude Haiku 5.5 on Claude Code
(`moda-skill config` maps the `haiku` alias to it in the project settings) and on Kiro CLI (the
`moda-translator` agent). Codex uses the session's own model at low effort, started without the parent
conversation, because it hands a sub-agent its task in a form only the parent's model can read.
Translation needs care
with numbers and terms rather than deep reasoning. The translation checker refuses a changed number or
identifier, an avoided term, an English label left in place, a verb sentence ending, and a sentence
that still reads as English (the trace of word-by-word substitution, which Luna produced in a
measured Codex run). When the chosen model is not available in your setup, the agent retries one
size up. On Claude Code with Amazon Bedrock, check that Claude Haiku 5.5 is enabled in the account.

## Permissions

The helpers only read from AWS, so one role that can read every resource is enough. Create a
dedicated role (for example `ModernizationAssessmentRole`, trusted by your account) and attach two
policies:

1. The AWS managed policy **`ReadOnlyAccess`** (type "AWS managed - job function"). It covers every
   call the skills make, including `inspector2:ListFindings` and the EKS insight and add-on reads.
   `ViewOnlyAccess` is not enough: it lacks `cloudformation:GetTemplate` and `codecommit:GetFile`.
2. [`docs/iam/assessment-policy.json`](docs/iam/assessment-policy.json) as an inline policy. It
   denies the data and content reads that `ReadOnlyAccess` would otherwise allow (`s3:GetObject`,
   `secretsmanager:GetSecretValue`, `dynamodb:Scan`, `logs:GetLogEvents`, `lambda:GetFunction`,
   Inspector code snippets, ECR layer downloads). It also allows the one write the skills can
   perform: SSM Run Command for the optional host inspection (and the Kubernetes export through a
   host), limited to the `AWS-RunShellScript` document and the instances you name. Replace
   `REGION`, `ACCOUNT_ID` and `INSTANCE_ID` in the `HostInspectionRunShellScriptOnNamedInstances`
   statement for each engagement, or delete it if you do not use host inspection.

In CloudShell, point a profile at that role. The container credential provider supplies and
refreshes the source credentials, so no key is written to disk:

```bash
ACCOUNT=$(aws sts get-caller-identity --query Account --output text)
aws configure set role_arn arn:aws:iam::$ACCOUNT:role/ModernizationAssessmentRole --profile assessment
aws configure set credential_source EcsContainer --profile assessment
aws configure set region us-east-1 --profile assessment
aws --profile assessment sts get-caller-identity     # Arn ends in assumed-role/ModernizationAssessmentRole/...
```

Then tell the agent to use `profile assessment`. Host inspection also needs the SSM Agent and an
instance profile with `AmazonSSMManagedInstanceCore` on the instances you inspect. The toolkit gives
the role no Kubernetes access (it creates no EKS access entry and generates no token); Kubernetes
objects come only from the optional export ([details](docs/SAFETY.md#kubernetes-inspection)).

A denied call does not stop the run: the collector records `access_denied`, the related checks
become UNKNOWN, and the report notes it. An account mismatch does stop it: the run ends when the
account STS returns differs from the one you named.

**Where the collected data goes.** Everything is stored under `artifacts/` on the machine that runs
the helpers. The agent reads this evidence to write the report, so it is sent to the model provider
of the agent you use. Use an agent your organization has approved for this account's metadata.
The files hold identifiers in clear (account ID, ARNs, IAM user names), dependency names and
versions, and, with `k8s`, the sanitized Kubernetes objects. The report shows the account ID and
resource ARNs and masks only IAM user names. Treat the folder and the report as confidential data
of the account owner, and delete the folder when the engagement ends.

## Safety controls

- **Read-only guard and stop gate.** The guard checks every `aws` command before it
  runs and blocks anything that is not a metadata read, including data and credential reads, AWS
  calls hidden in other commands, and `kubectl` from the agent. Once a run has a scope, every AWS
  call must use the run's profile, and commands the agent writes itself need prior approval from
  `plan_check.py`. The stop gate keeps the agent going until the report is complete. A run does
  not start while the guard is not running, unless you give `allow-no-guard "<reason>"`.
- **Only the run's AWS identity.** The guard and the helpers refuse another profile or account.
  `moda-skill launch <client> --profile <name>` (or `--environment`) also hides the machine's other
  profiles from the agent's commands ([details](docs/SAFETY.md#starting-the-client-with-the-runs-identity-only)).
- **A profile that can change the account.** Stage 1 checks the profile with the IAM policy
  simulator and pauses when it can make changes: switch to a read-only profile, stop, or continue
  with a reason (or give it up front with `write-ok "<reason>"`). At the end, `write_audit.py`
  lists any change the run's principal made, from CloudTrail.

The guard does not see AWS tools you add yourself, such as an AWS API MCP server; the read-only
role is the control that holds in every case. Details: [docs/SAFETY.md](docs/SAFETY.md).

## Tested clients

On 2026-12-04, the full assessment ran once on each client against two workloads in us-east-1, with the report
in Korean (`lang ko`, so each run includes the translation) at effort high: the demo workload of the sample
reports (7 CloudFormation stacks, 71 resources) and a legacy application on Amazon EC2 in a workshop account.

![Run time and approximate cost of the six runs: on the demo workload Kiro CLI 41 minutes and about $3.5, Claude Code 35 minutes and about $13, Codex 35 minutes and about $35; on the legacy EC2 workload Kiro CLI 36 minutes and about $2.8, Claude Code 35 minutes and about $12, Codex 30 minutes and about $21](docs/img/en/tested-clients.svg)

| Workload | Client | Model | Run time | Report | Usage | Approx. cost (USD) |
|---|---|---|---|---|---|---|
| Demo | Kiro CLI 3.8.1 | `claude-opus-5.5`; translation `claude-haiku-5.5` | 41 min | Final | 173.1 credits | $3.5 |
| Demo | Claude Code 2.1.335 (Amazon Bedrock) | `claude-opus-5-5`; translation `claude-haiku-5-5` | 35 min | Final | 33.6 M input (95% cached), 629 K output | $13 |
| Demo | Codex CLI 0.172.0 (Amazon Bedrock) | `openai.gpt-5.6-sol`; translation `openai.gpt-5.6-luna` | 35 min | Final | 45.4 M input (98% cached), 182 K output | $35 |
| Legacy EC2 | Kiro CLI 3.8.1 | `claude-opus-5.5`; translation `claude-haiku-5.5` | 36 min | Final | 138.5 credits | $2.8 |
| Legacy EC2 | Claude Code 2.1.335 (Amazon Bedrock) | `claude-opus-5-5`; translation `claude-haiku-5-5` | 35 min | Final | 27.6 M input (95% cached), 443 K output | $12 |
| Legacy EC2 | Codex CLI 0.172.0 (Amazon Bedrock) | `openai.gpt-5.6-sol`; translation `openai.gpt-5.6-sol` | 30 min | Final | 22.2 M input (97% cached), 130 K output | $21 |

Run time is from the start message to the final message. A run with the report in English skips the
translation, so it takes less time and costs less. Each figure comes from a single run, not a benchmark.

**The cost column is a rough estimate based on these test runs, not a quote, and prices can change.** It applies
the us-east-1 on-demand prices of the AWS Price List of 2026-12-03 (see
[Amazon Bedrock pricing](https://aws.amazon.com/bedrock/pricing/)) to the token counts in the client logs, with
prompt-cache reads and writes at their own prices. Claude Code ran on global cross-Region inference profiles
(Global prices) and Codex in the Region (Standard prices). For Kiro CLI the column counts $20 per 1,000 credits,
the Kiro Pro plan rate on [kiro.dev/pricing](https://kiro.dev/pricing/); add-on credits cost $0.04 each, twice as
much. Taxes are not included. What a run costs you depends on the workload, the model, the Region, your plan and
the prices on the day, so check the current prices before you plan with these figures. In the demo run Codex
translated on `openai.gpt-5.6-luna`; Codex now translates on the session's model, as in the legacy EC2 run.

## Limits

- Grades, scores and direction ratings follow this toolkit's own deterministic rules, documented in
  the [review method](skills/aws-architecture-review/references/review-method.md#qualitative-grades).
  They are not AWS Well-Architected Tool results or a security certification.
- The agent writes the key issues and the Specialist SA Agent recommendations. The helpers confirm
  that cited references exist and reject made-up amounts, schedules and promotional wording, but
  they cannot prove that the advice is right.
- The scope is the workload you name. Application logic is not reviewed: from source code only
  dependency manifests and runtime declarations are read. Database contents are not inspected.
- Vulnerabilities appear only where Amazon Inspector (or ECR basic scanning) scans the resource;
  the list per resource is capped, so a count is a lower bound. Support dates come from a curated
  table with its checked date and sources.
- Kubernetes internals are seen only with an export (`k8s`); without one, EKS is judged through the
  AWS API.
- Costs are published On-Demand list prices with their basis, not a bill forecast. Savings, dates
  and effort in person-days are not estimated.
- The AI tool, model and usage are read from the client's own session records, not reported by the
  agent. Claude Code and Codex record tokens per model; Kiro CLI records credits for the session
  and not which model a sub-agent used. A client writes a turn's usage when the turn ends, so
  without hooks the last turn is counted only when you run `report` again.

## Verification

```bash
python3 -m unittest discover -s tests                                 # unit tests (no AWS access)
python3 scripts/validate_bundle.py                                    # SKILL.md front matter, references, assets
python3 skills/aws-skills-install/scripts/build_manifest.py --check   # install manifest matches sources
```

The two copies of `report_kit.py` must stay identical byte for byte, and a test checks this.
Validation history is in [docs/VALIDATION.md](docs/VALIDATION.md); upstream sources and pinned
versions are in [docs/SOURCES.md](docs/SOURCES.md).

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). After you change anything under `skills/`, rebuild the
manifest (`python3 skills/aws-skills-install/scripts/build_manifest.py`) and run the three checks
above. Skill definitions and the canonical report drafts are written in English. Reports in other
languages are produced with `localize_artifacts.py` and the glossary; the skill text itself is not
translated.

## Security

To report a security issue, follow [CONTRIBUTING.md](CONTRIBUTING.md#security-issue-notifications).
Please do not open a public issue for a vulnerability.

## License

This project is licensed under the MIT-0 License; see [LICENSE](LICENSE). The companion skills are
downloaded at pinned commits under their own licenses. Those licenses are recorded in
[dependencies.lock.json](skills/aws-mcp-setup/assets/dependencies.lock.json) and copied next to each
installed companion skill as `UPSTREAM-LICENSE`.
