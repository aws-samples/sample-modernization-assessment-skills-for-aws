# Safety controls

**English** · [한국어](SAFETY.ko.md)

The assessment is read-only against AWS. The control that holds in every case is the read-only
role described in the [README](../README.md#permissions). This page describes the checks the
toolkit adds on top of it.

## The hooks

`moda-skill config --harness <client> --hooks` registers the read-only guard (on shell commands,
file edits and, in Kiro CLI, the `use_aws` tool) and the stop gate with the client
(`.kiro/hooks/moda-skill.json`, `.claude/settings.json` or `.codex/hooks.json`). Each client asks
you to trust project hooks once: Kiro CLI, trust the workspace; Claude Code, accept them at session
start; Codex, `/hooks`, then `t`.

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
- In Kiro CLI it also checks the built-in `use_aws` tool.

The guard does not see AWS tools that you add yourself, such as an AWS API MCP server.

**Stop gate.** It asks the agent to continue while a run still has unfinished stages or a draft
report. After the turn that finishes a run it reads the AI tool's usage again, so the report
counts that last turn too.

The hook commands use the project folder's absolute path, so the guard keeps checking after the
agent changes into a subfolder. If you move the project folder, run
`moda-skill config --harness <client> --hooks` again.

## Rules once a run has a scope

When a run has a `scope.json`, the guard applies stricter rules:

- Every AWS call must use the run's profile. Environment variables that switch credentials,
  profile files or the endpoint are rejected, and so are changes to the run profile's
  `role_arn`, `source_profile` or SSO settings.
- AWS commands the agent runs outside the helpers must first be listed in
  `RUN_DIR/agent-commands.json` and approved by `plan_check.py`. It approves only plain read
  commands on the run's profile and regions, and rejects options that change the endpoint or TLS
  checks, print request details or read local files. It also rejects any `ssm send-command` the
  agent writes itself. The guard then allows exactly the approved commands.
- The agent cannot edit `~/.aws`, the installed skills, the hook settings, or the files that record
  the run's verified access and decisions (`01-setup/access-check.json`, `scope.json` and the
  approved command list).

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

## What is never stored

- Credential values, in any output. With a profile, static keys are removed from the environment
  of the helpers.
- Data contents: S3 objects, database rows, queue messages, log events, secret values.
- Environment variable values of ECS task definitions, CodeBuild projects and Lambda functions:
  the names are kept, the values are replaced at write time.
- Source code: from repositories only dependency manifests and runtime declarations are read
  (package.json, requirements.txt, pyproject.toml, pom.xml, *.csproj, go.mod, Dockerfile `FROM`).
- From Amazon Inspector: finding metadata only (CVE, package, installed and fixed version,
  severity); code snippets are never requested.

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
