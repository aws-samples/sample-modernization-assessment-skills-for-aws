# Safety controls

**English** · [한국어](SAFETY.ko.md)

The assessment is read-only against AWS. The control that holds in every case is the read-only
role described in the [README](../README.md#permissions). This page describes the checks the
toolkit adds on top of it.

## The hooks

`moda-skill config --harness <client>` registers the read-only guard (on shell commands, file
edits and, in Kiro CLI, the `use_aws` tool) and the stop gate with the client
(`.kiro/hooks/moda-skill.json`, `.claude/settings.json` or `.codex/hooks.json`); `--no-hooks` leaves
them out. Each client asks you to trust project hooks once: Kiro CLI, trust the workspace; Claude
Code, accept them at session start; Codex, `/hooks`, then `t`.

**A run starts only with the guard running.** The guard records a heartbeat
(`.moda/guard-seen.json`) when it checks the preflight command that `start` and `resume` run. When
there is none from the last two minutes, the preflight stops the run (exit 5): the hooks are not
registered, not trusted, or turned off in the client. Trust them and restart the client. If hooks
cannot run where you are, start with `allow-no-guard "<reason>"`: the reason is recorded in
`.moda/no-guard.json`, the final message says the run had no guard, and the read-only role is then
the only control.

**Read-only guard.** It checks every `aws` command before it runs:

- It blocks anything that is not a metadata read such as describe, list or get, and blocks data
  and credential reads as well (`get-secret-value`, `s3api get-object`, `eks get-token`,
  `ecr get-login-password`, `inspector2 batch-get-code-snippet`, `ecr get-download-url-for-layer`).
- It looks inside `bash -c`, `eval`, `xargs`, `sudo` and command substitutions, and rejects inline
  Python, Node.js or PowerShell code that calls AWS.
- It allows `ssm send-command` only with the `AWS-RunShellScript` document that host inspection
  uses; during a run only `inspect_host.py` sends it, with its fixed probe.
- During a run it refuses `kubectl`, `helm` and `eksctl` run by the agent, the Kubernetes export
  script, and reads of `~/.kube`.
- It refuses `aws update`, which changes the AWS CLI installation rather than calling AWS.
- In Kiro CLI it also checks the built-in `use_aws` tool.

The guard does not see AWS tools that you add yourself, such as an AWS API MCP server.

**Stop gate.** It asks the agent to continue while a run still has unfinished stages or a draft
report. After the turn that finishes a run it reads the AI tool's usage again, so the report
counts that last turn too.

The hook commands use the project folder's absolute path, so the guard keeps checking after the
agent changes into a subfolder. If you move the project folder, run
`moda-skill config --harness <client>` again.

## Rules once a run has a scope

When a run has a `scope.json`, the guard applies stricter rules:

- Every AWS call must use the run's credentials: its profile, or no profile at all on a run with
  environment credentials. That holds for the `--profile` option of the helpers too. Environment
  variables that switch credentials, profile files or the endpoint are rejected, and so are
  changes to the run profile's `role_arn`, `source_profile` or SSO settings.
- The helpers check the credentials themselves, also when no hook runs: `collect.py`,
  `supplement.py` and `list_price.py` refuse another profile, a profile on a run with environment
  credentials, and credentials of another account (`sts get-caller-identity` against
  `scope.json`) before any other AWS call.
- AWS commands the agent runs outside the helpers must first be listed in
  `RUN_DIR/agent-commands.json` and approved by `plan_check.py`. It approves only plain read
  commands on the run's profile and regions, and rejects options that change the endpoint or TLS
  checks, print request details or read local files. It also rejects any `ssm send-command` the
  agent writes itself. The guard then allows exactly the approved commands.
- The agent cannot edit `~/.aws`, the installed skills, the hook settings, the guard's heartbeat,
  the AWS files `moda-skill launch` wrote (`.moda/aws`), or the files that record the run's
  verified access and decisions (`01-setup/access-check.json`, `scope.json` and the approved
  command list).

## Starting the client with the run's identity only

The guard and the helpers refuse another profile or account when they see one. To keep the other
AWS profiles on this machine out of the agent's reach as well, start the client with
`moda-skill launch`:

```bash
moda-skill launch kiro --profile assessment -- chat --trust-all-tools   # client arguments after --
moda-skill launch claude --environment                                  # the AWS_* credentials exported in this shell
```

It writes `.moda/aws/config` with the run's profile only (with its `source_profile` chain and SSO
session) and an empty `.moda/aws/credentials`, and points the commands the agent runs at them.
Keys are never copied: a profile whose keys are in `~/.aws/credentials` reads them through
`credential_process` (`export_credentials.py`), which refuses any profile this launch did not allow and
lets the AWS CLI (`aws configure export-credentials`) answer for the run's profile; no moda-skill code
reads or prints a key value.
Any other profile then fails with "The config profile could not be found". The client keeps your
own credentials for its model:

| Client | What sees only the run's identity |
|---|---|
| Claude Code | The commands it runs (a `CLAUDE_CODE_SHELL_PREFIX` wrapper). On Amazon Bedrock the model keeps your profile. |
| Codex | The commands it runs (`shell_environment_policy`). Because of the `-c` options Codex notes that it runs without its shared background server. |
| Kiro CLI | The whole process. Kiro signs in with its own account, not the AWS config. |

`--print` shows the plan without starting the client. The launch is optional: without it the
guard and the helper checks still apply.

## A profile that can change the account

Use the read-only role whenever you can. If the profile can still change the account, for example
an administrator role or an IAM user's access keys, the toolkit adds these checks. All of them use
read-only calls.

1. **Stage 1 checks the profile.** After the STS check, `verify_access.py` uses the IAM policy
   simulator (`iam simulate-principal-policy`, and `iam get-role` for a role session) to test 20
   representative changes, data reads and credential operations. It records the principal type
   and the result as `write_capability` (`yes`, `no` or `unknown`) in
   `01-setup/access-check.json`. For `yes` or `unknown` the agent pauses and offers three choices:
   switch to a read-only profile, stop, or continue with this profile and give a reason. With the
   start option `write-ok "<reason>"` the reason is given up front: the agent says in one line
   what the profile can do and continues. The agent never creates or changes IAM resources. The
   simulator does not evaluate organization SCPs or resource policies; those can only deny more,
   so a `no` result is reliable.
2. **The collecting helpers do not start** (`collect.py`, `supplement.py`,
   `inspect_host.py --execute`) until the decision to continue is recorded in `scope.json`
   (`write_capable_acknowledged`). They also do not start when a skill file differs from the
   install manifest.
3. **The guard holds the run to its profile**, as described above.
4. **CloudTrail is checked at the end.** `write_audit.py` uses `cloudtrail lookup-events` to list
   management events with `ReadOnly=false` made by the run's principal during the run, in every
   region in scope and in us-east-1. The report shows the result under Method and provenance: no
   change, the changes found, or the regions it could not read. Each change names the tool that
   made it, because other work done with the same principal during the run (a deployment from
   another session, for example) appears too. CloudTrail can take up to 15 minutes to show an
   event, and data events are not included.

## AWS CLI security advisories

`moda-skill doctor` and stage 1 compare the local `aws --version` with the published advisories in
[aws-cli-advisories.json](../skills/aws-cli-setup/assets/aws-cli-advisories.json). When your version and platform
are affected, they show a warning with the advisory ID and the fixed version, and the run continues. Upgrade the AWS
CLI yourself when convenient; the agent does not install software during a run.

| Advisory | Affected | Fixed in | What it means for the assessment |
|---|---|---|---|
| CVE-2026-151629 | AWS CLI v2 2.36.0 to 2.39.0 on Windows: `aws update` can run a crafted file from the folder it is started in | 2.39.1 | The assessment never runs `aws update`, and the guard refuses it |

## What is never stored

- Credential values, in any output. With a profile, static keys are removed from the environment
  of the helpers.
- Data contents: S3 objects, database rows, queue messages, log events, secret values.
- Environment variable values of ECS task definitions, CodeBuild projects and Lambda functions:
  the names are kept, the values are replaced at write time.
- Source code: from repositories only dependency manifests and runtime declarations are read
  (package.json, requirements.txt, pyproject.toml, pom.xml, *.csproj, go.mod, Dockerfile `FROM`).
  The one exception is the optional agentic readiness analysis (start option `ara`, below), which
  reads the source of the workload's CodeCommit repositories and of the checkouts you name after you
  agree to it.
- From Amazon Inspector: finding metadata only (CVE, package, installed and fixed version,
  severity); code snippets are never requested.

## Agentic readiness analysis (ARA)

Off by default. With the start option `ara` the run judges agent readiness on the 43 questions of the AWS Transform
managed Agentic Readiness Analysis, from the account it already read and, with your consent, from the workload's source.

- **Account.** No new AWS calls for the questions: the account side uses only what stages 3 and 4 collected and judged.
- **Consent for source.** About half of the questions can only be answered from code. The scope interview asks before
  any source is read; with no, only the account is used and the report lists the questions that need a repository.
  `scope.json` records the answer (`agentic_readiness.consented`); the source helpers refuse to run without it.
- **What is read.** The workload's CodeCommit repositories (in scope, or the CodeCommit source of an in-scope pipeline),
  read by `fetch_sources.py` with `codecommit get-repository`, `get-branch`, `get-folder` and `get-file` only, at the
  default branch's commit, capped at 2,000 files and 20 MB per repository, binary and vendored files skipped, into
  `04-agentic-readiness/sources/` in the run folder; and the local checkouts you name with `ara <path>`. Nothing in the
  repositories is changed; the analysis runs no builds, tests, package managers or network commands. Repositories on
  other Git hosts are listed, not fetched.
- **Secrets in cited snippets.** The sub-agents cite the location and never copy a secret value. `ara.py redact` then
  masks values that still look like secrets (passwords and tokens in assignments, access key IDs, private keys,
  credentials in URLs, bearer tokens, JWTs) in every ARA artifact, and the schema check fails while any remain. Only
  the counts are kept (`redactions.json`). The fetched source itself is not masked: treat `sources/` and the ARA files
  as the repository owner's confidential data and delete them with the run folder.
- **Where it goes.** The excerpts are read by the agent, so they reach your client's model provider like the rest of
  the evidence.
- **Unmodified definitions.** The ARA definitions are vendored byte for byte at a pinned commit
  (`skills/aws-agentic-readiness/assets/upstream/lock.json`); `sync_upstream.py --check` and the tests fail if a vendored
  file was edited.

## Kubernetes inspection

The assessment role gets no Kubernetes access: the toolkit creates no EKS access entry, generates
no token, and the guard refuses `kubectl`, `helm` and `eksctl` from the agent during a run. Without
the start option `k8s` the review sees EKS only through the AWS API. With it, the Kubernetes
objects come from one of two read-only paths.

**Import (`k8s <export.json>`).** You run the export with your own kubectl access and give the file:

```bash
sh skills/aws-as-is-analysis/scripts/k8s_export.sh --output moda-k8s-export.json   # or k8s_export.ps1
```

It runs `kubectl version`, reads the API server URL of the current context, and runs
`kubectl get -A -o json` for namespaces, Deployments, StatefulSets, DaemonSets, ReplicaSets, pods,
Services, Ingresses, HorizontalPodAutoscalers, PodDisruptionBudgets, NetworkPolicies,
ResourceQuotas, LimitRanges, ServiceAccounts and nodes. With Python 3 available it sanitizes the
objects before it writes the file.

**Through a host (`k8s` together with `ssm <instance-id>`).** The same fixed export runs on that
host through SSM Run Command with the host's existing kubectl access, for example a bastion that
reaches a private-endpoint cluster. The scope interview asks you to confirm that the host's
Kubernetes credentials are used for read-only `kubectl get`. The objects are sanitized on the host
before they are returned.

In both cases Secrets and ConfigMaps are never requested. Container environment values, command
lines and arguments, probe commands and headers, `managedFields`, the last-applied annotation,
long annotations and any `data` fields are removed before anything is stored, and a file that
holds a Secret or a ConfigMap with data is refused. Delete your export file when the assessment is
done.
