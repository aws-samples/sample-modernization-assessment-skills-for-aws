# Command and option reference

**English** · [한국어](REFERENCE.ko.md)

The [README](../README.md) covers the usual path. This page lists every command and option.

## Subcommands inside the client

Kiro CLI and Claude Code use `/moda-skill`; Codex uses `$moda-skill`. Plain-language requests
also work ("prepare moda-skill", "start the assessment", "평가 시작해").

| Command | What it does |
|---|---|
| `/moda-skill` | Shows the current run and the next step |
| `/moda-skill prepare` | Installs or checks the skills, the MCP server and the companion skills from inside the client |
| `/moda-skill start [options]` | Verifies the account, confirms the scope, runs the five stages and writes the report |
| `/moda-skill status` | Shows the progress of the latest run, stage by stage |
| `/moda-skill resume` | Continues the latest run from its first incomplete stage |
| `/moda-skill report` | Renders `06-assessment` again for the latest run (and reads the AI usage again) |
| `/moda-skill doctor` | Checks prerequisites, skills, the AWS Knowledge MCP connection and the session's model |
| `/moda-skill version` / `help` | Shows the installed version / the command table |

## Start options

Options can be given in any order. Anything you name is not asked again in the scope interview.

| Option | Meaning | Example |
|---|---|---|
| `profile <name>` | AWS CLI profile for the run | `profile assessment` |
| `region <r>` | Region or regions to assess | `region us-east-1` |
| `account <12 digits>` | Account the profile must resolve to; the run stops on a mismatch | `account 111122223333` |
| `workload <name>` | Name of the workload, used in the run folder and the report | `workload shopnow` |
| `stack <name>` \| `tag K=V` \| `account-wide` | How the workload is scoped: CloudFormation stacks, a tag, or the whole account | `tag Project=shopnow` |
| `ssm <instance-id,...>` \| `no-ssm` | Host inspection through SSM Run Command on the named instances, or none | `ssm i-0abc123` |
| `k8s <export.json>` | Imports a Kubernetes export you made with `k8s_export.sh` (see [Safety](SAFETY.md#kubernetes-inspection)) | `k8s moda-k8s-export.json` |
| `k8s` with `ssm <instance-id>` | Runs the same fixed Kubernetes export on that host through SSM, after you confirm | `ssm i-0abc123 k8s` |
| `ara` \| `ara <path>[,<path>...]` | Agent readiness (ARA): the 43 questions of the AWS Transform managed Agentic Readiness Analysis answered from the account and the workload's repositories, with an Agent readiness page in the report. The scope interview asks before any source is read: the workload's CodeCommit repositories and the local checkouts you name ([Safety](SAFETY.md#agentic-readiness-analysis-ara)). Without source, the questions only code answers are listed as needing a repository and the tier is a lower bound. `<path>=<type>` sets the repo type (application, infrastructure-only, deployment-config, monorepo, library) | `ara` · `ara ~/src/orders-api,~/src/infra=infrastructure-only` |
| `ara-scope read-only\|write-enabled` | With `ara`: the agent access level; inferred from the code otherwise, read-only without source | `ara-scope write-enabled` |
| `lang <tag>` | Report language; English by default, translated once at the end | `lang ko` |
| `write-ok "<reason>"` | Continue with a profile that can change the account without the stage 1 pause; your reason is recorded | `write-ok "own sandbox account"` |
| `allow-no-guard "<reason>"` | Start although the read-only guard hook is not running; your reason is recorded and the final message says so ([Safety](SAFETY.md#the-hooks)) | `allow-no-guard "hooks disabled by policy"` |
| `use defaults` | Skip the scope interview and take the defaults | `use defaults` |

```text
/moda-skill start profile assessment region us-east-1 workload shopnow tag Project=shopnow lang ko
```

## The `moda-skill` command in a terminal

| Command | What it does |
|---|---|
| `moda-skill config --harness kiro\|claude\|codex` | Copies the skills into the project, adds the AWS Knowledge MCP server and downloads the companion skills |
| `moda-skill doctor [--harness ...]` | Checks a configured project |
| `moda-skill launch kiro\|claude\|codex --profile <name>\|--environment [--print] [-- <client args>]` | Starts the client so that the commands its agent runs see only the run's AWS identity ([Safety](SAFETY.md#starting-the-client-with-the-runs-identity-only)) |
| `moda-skill version` / `where` / `list` | Active version / its install path / installed versions |
| `moda-skill use <version>` / `rollback` | Switches the active version / back to the previous one |
| `moda-skill update [--from <zip>]` | Installs the latest release and makes it current |
| `moda-skill uninstall --yes` | Removes the installed versions and the launcher; project skills stay |

Options of `config`:

| Option | Meaning |
|---|---|
| `--no-hooks` | Leaves out the read-only guard and the stop gate, which are registered by default; a run then needs the start option `allow-no-guard "<reason>"` |
| `--update` | Replaces older skill copies you have not modified, and the `moda-translator` agent even if you edited it |
| `--scope project\|user` | Install into the project (default) or into your home directory |
| `--project-root DIR` | Project folder, when it is not the current folder |
| `--skip-mcp` / `--skip-companions` | Leave the MCP configuration / the companion skills alone |
| `--dry-run` | Show what would change |

`config` changes nothing outside the project (or your home with `--scope user`). On Kiro CLI it
also installs the `moda-translator` agent (`.kiro/agents/moda-translator.json`) that the report
translation runs on.

## Installer details

The installer (`install.sh`, `install.ps1`):

- downloads `moda-skill-<version>.zip` and `SHA256SUMS` from the release and verifies the checksum;
- unpacks the release under `~/.local/share/moda-skill/versions/<version>/` (Windows:
  `%LOCALAPPDATA%\moda-skill\versions\`);
- creates the `moda-skill` launcher: `~/.local/bin/moda-skill` on Unix, `moda-skill.cmd` and
  `moda-skill.ps1` in `%LOCALAPPDATA%\moda-skill\bin` on Windows, and on Windows adds that folder
  to your user PATH unless you pass `-NoModifyPath`;
- refuses to run as root on Unix, and warns in an elevated window on Windows.

To install offline or from another host:

- Put the zip and `SHA256SUMS` in one folder and run `sh install.sh --from moda-skill-<version>.zip`
  (Windows: `.\install.ps1 -From .\moda-skill-<version>.zip`).
- Or point the installer at a mirror that serves `VERSION`, the zip and `SHA256SUMS`:
  `MODA_SKILL_BASE_URL=https://<your host>/path sh install.sh`.

If `moda-skill` is not found after installing, check that `~/.local/share/moda-skill/current`
(Windows: `%LOCALAPPDATA%\moda-skill\current`) exists and run the installer again. When a download
or checksum check fails, the installer prints the reason.

## Without the installer

Clone this repository and open your client in it. The `.kiro/skills`, `.claude/skills` and
`.agents/skills` folders already hold the rendered `moda-skill` entry skill and the installer
skill, so `/moda-skill prepare` works from the first prompt. You need Python 3.11 or later, AWS CLI
v2, Git and Node.js 18 or later (for PNG export). [D2](https://d2lang.com) is optional: with
`diagram.py --d2` it renders a structural cross-check of a diagram. Sign in with an SSO profile or
temporary credentials; see [aws-cli-setup](../skills/aws-cli-setup/SKILL.md). For CloudShell,
including an `assessment` profile that refreshes its own credentials, see
[CLOUDSHELL.md](CLOUDSHELL.md).

A folder made by unzipping the release or cloning contains only the two bootstrap skills
(`moda-skill` and `aws-skills-install`). `/moda-skill start` checks for the five stage skills
first and, when they are missing, tells you to run `moda-skill config --harness <client>` in that
folder and restart the client. Do not use older copies under `~/.kiro/skills` instead: installed
project skills take precedence, and old global copies only confuse the agent.

## Run folder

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
  04-agentic-readiness/  workload ARA report (services/<workload>/), per-repository reports, CodeCommit
                       sources (sources/), schema check, agentic-readiness.json (only with ara)
  05-modernization/    specialist reviews and diagrams, pathways, target diagram
  06-assessment/       assessment.html and assessment.md (English)
  06-assessment-ko/    the translated report, with lang ko
  localization-work/   translation plan and checks
```

## Agentic readiness (ARA)

With `ara`, stage 4a runs between the review and the modernization stage:

1. With your consent to source reading, `fetch_sources.py` reads the workload's CodeCommit repositories (the in-scope
   repositories and the CodeCommit sources of in-scope pipelines) into `04-agentic-readiness/sources/`, read-only.
2. `ara.py plan` lists the repository runs (fetched and local) and the workload report.
3. One sub-agent per repository runs the vendored definition (`skills/aws-agentic-readiness/assets/upstream/`) and writes
   `<name>-ara-report.{md,json,html}` and its sidecar; two or more repositories also get the portfolio report.
4. `ara.py finish` answers each of the 43 questions from the account (`assets/account-questions.json` maps them to the
   review's checks and collected facts) and from the repository reports, and writes the workload report
   `<workload>-ara-report.*` in the same contract. A gap on either side is a finding; for identity and rate limits at the
   entry point a control on either side is enough. Questions only source answers, with no repository, are listed as
   needing a repository, and the tier is then a lower bound.

The report gets a page **5 · Agent readiness** with the tier, the coverage, the BLOCKERs, the evidence per question
(account and repositories, with finding and evidence IDs) and links to the ARA reports. To compare a repository report
with AWS Transform on the same repository:

```bash
python3 skills/aws-agentic-readiness/scripts/ara.py compare --reference <atx>/<name>-ara-report.json \
  --candidate artifacts/<workload>/<run>/04-agentic-readiness/services/<name>/agentic-readiness-analysis/<name>-ara-report.json --markdown
```

To move the pinned definitions: `python3 skills/aws-agentic-readiness/scripts/sync_upstream.py --commit <sha>`, then
`build_manifest.py`. The sync stops when the upstream layout changed.

## Report translation

The report is written in English. With `lang ko` (or another language tag) the finished report is translated
once at the end into `06-assessment-ko/`, and the English report stays in `06-assessment/`.

- Translators run on a small model at low effort, since translation needs care with numbers and terms more than
  deep reasoning: Claude Haiku 5.5 on Claude Code (`moda-skill config` maps the `haiku` alias to it in the
  project settings) and on Kiro CLI (the `moda-translator` agent). Codex uses the session's model at low effort.
- The translation checker refuses a changed number or identifier, an avoided term, an English label left in
  place and a sentence that still reads as English.
- When the chosen model is not available, the agent retries one size up. On Claude Code with Amazon Bedrock,
  enable Claude Haiku 5.5 in the account.

## Useful follow-up prompts

> Import the Service Screener result at `<path>/api-full.json` read-only and show it beside the
> local checks in the security chapter, then regenerate 06-assessment.

> Inspect instances `<i-...>` through SSM (inspect_host.py --execute). Do not collect source
> bodies, environment variable values, logs or database data.

> Import the Kubernetes export at `<path>/moda-k8s-export.json` and update the review and the report.

> Render the report again. *(Same as `/moda-skill report`.)*

The report language is chosen at the start (`lang ko`); a run started in English can still be
translated afterwards with "Write the report in Korean", and the English report stays in
`06-assessment/`.
