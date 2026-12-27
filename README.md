# AWS Modernization Assessment Skills

**English** · [한국어](README.ko.md)

**Demo reports:** [English](https://aws-samples.github.io/sample-modernization-assessment-skills-for-aws/examples/assessment-shopnow-en.html) · [Korean](https://aws-samples.github.io/sample-modernization-assessment-skills-for-aws/examples/assessment-shopnow-ko.html) (demo workload `shopnow`, identifiers masked)

Agent skills that assess one AWS workload for modernization. Install them into Kiro CLI, Claude Code or Codex,
point the agent at an account and a workload, and you get one HTML report: the current architecture, a
Well-Architected review, modernization recommendations and the evidence behind each of them.

> **Sample code, not for production use.** Review it with your security, legal and compliance teams before you
> use it, and run it only against accounts you are authorized to assess. Reports are drafts written with AI assistance.

## At a glance

| | |
|---|---|
| **Runs in** | Kiro CLI, Claude Code or Codex |
| **You provide** | A read-only role in the AWS account, the workload (a tag or stacks) and the Region |
| **You get** | `assessment.html` (5 pages), plus the evidence folder it was built from |
| **Run time** | 35 to 41 minutes in our tests ([details](#cost-and-run-time)) |
| **AI cost** | About $3.5 to $35 per run in our tests. It depends on the model and on the size of the workload you assess; a rough estimate, and prices change ([details](#cost-and-run-time)) |
| **AWS access** | Read-only. Data contents such as S3 objects, database rows and secret values are never read ([details](#security-and-data)) |

## Use cases

| Situation | Typically used by | Start with |
|---|---|---|
| Planning a modernization, or preparing a first discussion with the workload owner | Solutions architects, partners | The modernization directions and the top five recommendations in the executive summary |
| Checking a running workload for risks such as single points of failure, runtimes at end of support and known vulnerabilities | SREs, DevOps engineers | The Well-Architected pillars, and the software and images |
| Getting a current picture of the infrastructure before a change, a migration or a handover | Infrastructure and operations teams | The current architecture diagrams and the resource mix |
| Choosing a target architecture | Architects | The five specialist reviews and the target architecture |

## What you get

- **One report with five pages.** Executive summary, current architecture, Well-Architected pillars, modernization
  recommendations and an appendix. The report is in English; add `lang ko` (or another language) for a translated copy.
- **Diagrams from the live configuration.** One view per VPC, laid out by Availability Zone and subnet, with single
  points of failure marked. Code draws them from what was collected, not a model.
- **Findings you can trace.** Each finding names the resource and its evidence file. Anything the configuration
  cannot answer is reported as unknown instead of guessed.
- **The same facts on every run.** Scripts do the collection, checks, grading, diagrams and rendering. The agent
  does the analysis and the writing.

## Demo

![Executive summary: what was assessed, the counts of key issues, failed checks, warnings and open questions, and the seven modernization directions at a glance](docs/img/en/report-at-a-glance.png)

![Current architecture drawn from the observed configuration: one view per VPC and one for the regional services, picked with the chips above the drawing; resources placed by Availability Zone and subnet, security groups as frames, single points of failure marked](docs/img/en/report-current-architecture.png)

![A Specialist SA Agent's review: what it sees, what it would leave for now and why, and each recommendation with the current state, the proposed change and its value](docs/img/en/report-specialist.png)

These screenshots come from a Claude Code run on the demo workload `shopnow` (7 CloudFormation stacks, 71 resources).
Open the full reports in your browser: [English](https://aws-samples.github.io/sample-modernization-assessment-skills-for-aws/examples/assessment-shopnow-en.html) ·
[Korean](https://aws-samples.github.io/sample-modernization-assessment-skills-for-aws/examples/assessment-shopnow-ko.html)
(files in [docs/examples](docs/examples); account, user, resource and network identifiers are replaced with examples).

| Page | What it holds |
|---|---|
| 1 · Executive summary | Scope, the seven modernization directions, the top five recommendations, the Well-Architected summary, the AI tool and model used |
| 2 · AS-IS architecture | Current architecture, collection coverage, resource mix, software and images, Kubernetes workloads (with `k8s`) |
| 3 · Well-Architected pillars | Grade per pillar, key issues, failed and warned checks, open questions, [Service Screener](skills/aws-architecture-review/references/service-screener.md) results when you import them |
| 4 · Modernization | Five Specialist SA Agent reviews, the combined target architecture, each direction with why or why not |
| Appendix | Evidence, method, all findings, references, terms |

## Quick start

Guides with screenshots: [Kiro CLI](docs/guides/kiro-cli.md) · [Claude Code](docs/guides/claude-code.md) · [Codex](docs/guides/codex.md).
Every command and option: [reference](docs/REFERENCE.md).

### 1. Install

You need Python 3.11 or later and `curl`.

```bash
# macOS, Linux, WSL or AWS CloudShell
curl -fsSL https://github.com/aws-samples/sample-modernization-assessment-skills-for-aws/releases/latest/download/install.sh | sh
```

```powershell
# Windows, PowerShell 5.1 or 7 (a normal window, not "Run as administrator")
irm https://github.com/aws-samples/sample-modernization-assessment-skills-for-aws/releases/latest/download/install.ps1 | iex
```

Check with `moda-skill version`. If the command is not found, add `~/.local/bin` to your PATH.
Offline installs and mirrors: [installer details](docs/REFERENCE.md#installer-details).

### 2. Set up a project

```bash
mkdir my-assessment && cd my-assessment
moda-skill config --harness kiro      # or claude | codex
moda-skill doctor                     # expect local_prerequisites_ready and mcp: connected
```

`config` installs the skills, the AWS Knowledge MCP server and the read-only guard into this folder.
Your client asks you once to trust the guard.

### 3. Run

Create the read-only role first ([permissions](#permissions)). Then open the client in the project folder:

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

The agent checks the account, confirms the scope with you in one message and then runs to the end. A run makes
several hundred tool calls, which is why the table turns per-command prompts off; the guard still checks every
command and file edit. Host inspection (`ssm`), Kubernetes (`k8s`), agentic readiness (`ara`) and other options: [start options](docs/REFERENCE.md#start-options).

## How it works

![How a run works: you start it; the main agent in Kiro CLI, Claude Code or Codex follows the five stage skills and runs the helper scripts; the helpers read the AWS account read-only; Specialist SA Agent and translator sub-agents add their parts; hooks check every command; you receive assessment.html](docs/img/en/how-it-works.svg)

| Stage | What happens | Skill |
|---|---|---|
| 1 · Scope | Verifies the account and access, confirms the scope with you | [aws-cli-setup](skills/aws-cli-setup/SKILL.md) |
| 2 · Toolkit | Connects the AWS Knowledge MCP server, checks the tools | [aws-mcp-setup](skills/aws-mcp-setup/SKILL.md) |
| 3 · Collect | Reads the inventory, account posture, containers, images and software versions | [aws-as-is-analysis](skills/aws-as-is-analysis/SKILL.md) |
| 4 · Review | Grades the six pillars, draws the current architecture | [aws-architecture-review](skills/aws-architecture-review/SKILL.md) |
| 4a · Agent readiness (optional, `ara`) | Judges whether the workload is ready to be called by AI agents on the 43 questions of the AWS Transform managed Agentic Readiness Analysis, from the account and the workload's repositories (CodeCommit and local checkouts) | [aws-agentic-readiness](skills/aws-agentic-readiness/SKILL.md) |
| 5 · Modernize | Runs five specialist reviews, rates the directions, writes and translates the report | [aws-modernization-pathway](skills/aws-modernization-pathway/SKILL.md) |

[moda-skill](skills/moda-skill/SKILL.template.md) is the `/moda-skill` entry point that drives the stages, and
[aws-skills-install](skills/aws-skills-install/SKILL.md) installs them with hash checks.

### What it reads

| Area | Sources |
|---|---|
| AWS configuration | Tagged resources, CloudFormation templates and drift, Security Hub, GuardDuty, Config, Inspector, Access Analyzer, Compute Optimizer, Trusted Advisor, Health, Organizations, Cost Explorer spend by service |
| Containers | ECS task definitions and tasks, ECR images and scan findings, EKS node groups, add-ons, upgrade insights, Fargate profiles |
| Software | Inspector findings (CVE, package, fixed version), runtime, framework and AWS SDK versions with support dates, dependency manifests in the workload's repositories |
| Optional, with your consent | Host inspection over SSM Run Command (`ssm`), Kubernetes workloads from an export (`k8s`), source code of the workload's CodeCommit repositories and local checkouts for the agentic readiness analysis (`ara`) |
| **Never read** | S3 objects, database rows, log events, secret values, environment variable values, Kubernetes Secrets and ConfigMaps |

### How it judges

Each Well-Architected pillar gets a grade by a fixed rule, and the report shows the checks that decided it:

| Grade | Rule (the first one that matches applies) |
|---|---|
| Fix first | Any high-severity FAIL |
| Needs work | Any FAIL, or three or more WARN |
| Watch | One or two WARN, or any open question (UNKNOWN) |
| Sound | Every judged check passed and no open question |
| Unassessed | No judged checks |

- **Five Specialist SA Agents** (Container & Serverless, Database, Data Analytics, GenAI, DevOps) review their area.
  Each recommendation names the resources, its value, an alternative and how to undo it. "No change for now" is a valid answer.
- **Seven directions and two foundations** (Container, Serverless, Managed Services, Managed Database, Managed
  Analytics, GenAI, Open Source; Modern DevOps, Cloud Native) are each rated recommended, conditional, not
  recommended or not assessed, with the reason.
- **Numbers need a source.** Costs in the report are AWS Price List On-Demand prices. A validator rejects references
  that do not exist, amounts or percentages without a source, and promotional wording.

### Models

Use a mid-level or larger model at effort `high` or above. Smaller models tend to skip steps and give shallower
recommendations. `/moda-skill start` checks the session's model against [models.json](skills/moda-skill/assets/models.json)
and tells you when it is below the recommendation.

| Client | Recommended model |
|---|---|
| Claude Code | Claude at Sonnet level or above |
| Codex | A mid-level or larger GPT model (not mini, nano or luna) |
| Kiro CLI | Either of the above |

The report translation runs on a small model at low effort: Claude Haiku 5.5 on Claude Code and Kiro CLI, and the
session's model on Codex. On Claude Code with Amazon Bedrock, enable Claude Haiku 5.5 in the account.
Details: [report translation](docs/REFERENCE.md#report-translation).

## Cost and run time

![Run time and approximate cost of the three runs on the demo workload: Kiro CLI 41 minutes and about $3.5, Claude Code 35 minutes and about $13, Codex 35 minutes and about $35](docs/img/en/tested-clients.svg)

| Client | Model | Run time | Report | Usage | Approx. cost (USD) |
|---|---|---|---|---|---|
| Kiro CLI 3.8.1 | `claude-opus-5.5` | 41 min | Final | 173.1 credits | $3.5 |
| Claude Code 2.1.335 (Amazon Bedrock) | `claude-opus-5-5` | 35 min | Final | 33.6 M input (95% cached), 629 K output | $13 |
| Codex CLI 0.172.0 (Amazon Bedrock) | `openai.gpt-5.6-sol` | 35 min | Final | 45.4 M input (98% cached), 182 K output | $35 |

One run per client on 2026-12-04: the demo workload (7 stacks, 71 resources in us-east-1), report in Korean with
the translation included, effort high. A run with the report in English skips the translation and costs less.

> [!IMPORTANT]
> **These costs are rough estimates from single test runs, not quotes, and prices can change.** Check the current
> prices before you plan with them.
>
> - **Claude Code and Codex:** token counts from the client logs at the us-east-1 on-demand prices of the AWS
>   Price List (2026-12-03), with cache reads and writes priced separately. Claude Code used global cross-Region
>   inference (Global prices), Codex the in-Region endpoint (Standard prices). See [Amazon Bedrock pricing](https://aws.amazon.com/bedrock/pricing/).
> - **Kiro CLI:** $20 per 1,000 credits, the Kiro Pro plan rate on [kiro.dev/pricing](https://kiro.dev/pricing/).
>   Add-on credits cost $0.04 each.
> - Taxes are not included. Your cost depends on the workload, the model, the Region and your plan.

## Security and data

### Permissions

The helpers only read from AWS. Create one role (for example `ModernizationAssessmentRole`) with two policies:

| Policy | What it does |
|---|---|
| AWS managed **`ReadOnlyAccess`** | Allows every call the skills make. `ViewOnlyAccess` is not enough: it lacks `cloudformation:GetTemplate` and `codecommit:GetFile`. |
| [`docs/iam/assessment-policy.json`](docs/iam/assessment-policy.json) (inline) | Denies the data reads `ReadOnlyAccess` would allow (S3 objects, secret values, DynamoDB scans, log events, Lambda code, ECR layers, Inspector code snippets). Allows one write: SSM Run Command on the instances you name, for the optional host inspection. Replace `REGION`, `ACCOUNT_ID` and `INSTANCE_ID` in that statement, or delete it. |

- Start the run with `profile <name>` for a profile that uses this role. CloudShell setup: [docs/CLOUDSHELL.md](docs/CLOUDSHELL.md).
- Host inspection also needs the SSM Agent and `AmazonSSMManagedInstanceCore` on the instances. The role gets no
  Kubernetes access; Kubernetes objects come only from the optional export.
- A denied call does not stop the run: the related checks become UNKNOWN and the report says so. A different
  account than the one you named stops it.

### Safety controls

| Control | What it does |
|---|---|
| Read-only guard | Checks every `aws` command before it runs and blocks anything that is not a metadata read, including AWS calls hidden in other commands. A run does not start without it unless you give `allow-no-guard "<reason>"`. |
| The run's identity only | The guard and the helpers refuse another profile or account. `moda-skill launch <client> --profile <name>` also hides your other profiles from the agent. |
| Write check | Stage 1 pauses when the profile can change the account. At the end, `write_audit.py` lists from CloudTrail any change the run's principal made. |
| Stop gate | Keeps the agent working until the report is complete. |
| CLI advisory check | `moda-skill doctor` and stage 1 warn when your AWS CLI version has a published security advisory, such as CVE-2026-151629 on Windows ([details](docs/SAFETY.md#aws-cli-security-advisories)). |

The guard does not see AWS tools you add yourself, such as an AWS API MCP server. The read-only role is the control
that holds in every case. Details: [docs/SAFETY.md](docs/SAFETY.md).

### Where your data goes

- Collected evidence stays in `artifacts/` on the machine that runs the helpers ([folder layout](docs/REFERENCE.md#run-folder)).
- The agent reads that evidence, so it is sent to your client's model provider. Use a client your organization
  approves for this account's metadata.
- The files and the report contain identifiers such as the account ID and ARNs; the report masks IAM user names.
  Treat both as the account owner's confidential data and delete the folder when the engagement ends.

## Limits

- Grades follow this toolkit's own rules ([review method](skills/aws-architecture-review/references/review-method.md#qualitative-grades)).
  They are not AWS Well-Architected Tool results or a security certification.
- The helpers check that references exist and that numbers have a source, but they cannot prove that the advice is right.
- Application logic and database contents are not reviewed. From source code, only dependency manifests and runtime declarations are read, unless you add `ara` and agree to source reading: then the agentic readiness analysis reads the source of the workload's repositories ([Safety](docs/SAFETY.md#agentic-readiness-analysis-ara)). Without source, about half of its questions stay unanswered and the agent-readiness tier is a lower bound.
- Vulnerabilities appear only where Amazon Inspector or ECR scanning covers the resource, so counts are a lower bound.
- Without a Kubernetes export (`k8s`), EKS is judged through the AWS API only.
- Costs in the report are On-Demand list prices, not a bill forecast. Savings, dates and effort are not estimated.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for the checks to run before a pull request. Validation history is in
[docs/VALIDATION.md](docs/VALIDATION.md), and upstream sources and pinned versions are in [docs/SOURCES.md](docs/SOURCES.md).

## Reporting a security issue

Follow [CONTRIBUTING.md](CONTRIBUTING.md#security-issue-notifications). Please do not open a public issue for a vulnerability.

## License

MIT-0, see [LICENSE](LICENSE). The companion skills `aws-diagram-design` and `aws-bento-deck` are downloaded at pinned
commits under their own licenses, recorded in [dependencies.lock.json](skills/aws-mcp-setup/assets/dependencies.lock.json).
