#!/usr/bin/env python3
"""Hooks for moda-skill: a read-only guard before shell tools and a stop gate at the end of a turn. Python stdlib only.

  hook.py guard   PreToolUse: reads the hook event JSON on stdin, finds every `aws ...` invocation in the shell
                  command (or the service and operation of Kiro CLI's `use_aws` tool) and exits 2 (blocked, reason
                  on stderr) unless each one is a read-only metadata call. A `use_aws` call without them is blocked.
  hook.py stop    Stop: if the latest run under ./artifacts is incomplete, was touched recently and is not paused,
                  prints {"decision": "block", "reason": ...} so the client starts another turn.
  hook.py pause "reason" / resume   Mark the latest run as waiting for the person (the stop gate then stays quiet).
  --root DIR      (guard, stop) the project folder whose run is enforced; `moda-skill config` writes it, so a
                  `cd` into a subfolder does not change which run the guard checks.

The same file serves Kiro CLI (.kiro/hooks/*.json), Claude Code (.claude/settings.json) and Codex (.codex/hooks.json);
`moda-skill config` wires it. Exit codes follow the shared convention: 0 allow, 2 block.
"""
import json
import os
from pathlib import Path
import re
import shlex
import sys
import time

# `generate-` and `test-` are left out on purpose: `kms generate-data-key` returns key material and
# `apigateway test-invoke-method` calls the backend. The helpers use neither.
READ_PREFIXES = ("describe-", "list-", "get-", "batch-get-", "head-", "lookup-", "search-", "query-", "check-", "estimate-", "preview-", "validate-", "simulate-", "select-")
# Data content and credential material: denied even though the verb reads. Mirrors DenyDataContentReads in
# docs/iam/assessment-policy.json and adds the calls that return secrets, passwords, tokens or credentials.
DENY = {
    ("secretsmanager", "get-secret-value"), ("secretsmanager", "batch-get-secret-value"), ("ssm", "get-parameter"),
    ("ssm", "get-parameters"), ("ssm", "get-parameters-by-path"), ("ssm", "get-parameter-history"),
    ("s3api", "get-object"), ("s3api", "select-object-content"), ("logs", "get-log-events"), ("logs", "get-query-results"),
    ("logs", "filter-log-events"), ("logs", "start-query"), ("kms", "decrypt"), ("dynamodb", "get-item"),
    ("dynamodb", "batch-get-item"), ("dynamodb", "scan"), ("dynamodb", "query"), ("dynamodb", "execute-statement"),
    ("kinesis", "get-records"), ("sqs", "receive-message"), ("lambda", "get-function"), ("lambda", "get-layer-version"),
    ("rds", "download-db-log-file-portion"), ("ecr", "get-login-password"), ("ecr", "get-authorization-token"),
    ("ecr-public", "get-login-password"), ("ecr-public", "get-authorization-token"), ("codeartifact", "get-authorization-token"),
    ("sts", "get-session-token"), ("sts", "get-federation-token"), ("sts", "assume-role"), ("sso", "get-role-credentials"),
    ("codecommit", "get-blob"), ("eks", "get-token"), ("ec2", "get-password-data"), ("ec2", "get-console-output"),
    ("ec2", "get-console-screenshot"), ("redshift", "get-cluster-credentials"), ("redshift", "get-cluster-credentials-with-iam"),
    ("rds-data", "execute-statement"), ("redshift-data", "execute-statement"), ("athena", "get-query-results"),
    ("cognito-idp", "admin-get-user"), ("cognito-identity", "get-credentials-for-identity"), ("iam", "get-login-profile"),
    ("configure", "export-credentials"),
    # Source code of Lambda code-vulnerability findings and container image layer content.
    ("inspector2", "batch-get-code-snippet"), ("ecr", "get-download-url-for-layer"), ("ecr-public", "get-download-url-for-layer"),
}
# Any other call whose name says it returns secret material is denied as well.
SENSITIVE_OPERATION = re.compile(r"secret-value|password|credential|token|parameter-history|console-output|console-screenshot")
# The one write the assessment may perform (optional host inspection, AWS-RunShellScript only), plus local CLI verbs.
ALLOW_EXACT = {("ssm", "send-command"), ("sso", "login"), ("sso", "logout"),
               ("sts", "get-caller-identity"), ("s3", "ls"), ("s3api", "list-buckets"), ("cloudtrail", "lookup-events")}
HOST_INSPECTION_DOCUMENT = "AWS-RunShellScript"
# `aws configure` subcommands that only read or set profile options; `get`/`set` of a credential key is refused.
CONFIGURE_ALLOWED = {"", "list", "list-profiles", "get", "set", "sso", "sso-session", "help"}
CREDENTIAL_KEY = re.compile(r"(?i)(aws_access_key_id|aws_secret_access_key|aws_session_token|aws_security_token)$")
ALLOW_SERVICES = {"help", "--version"}
# Metadata calls whose names match SENSITIVE_OPERATION but return no secret.
SENSITIVE_METADATA = {("iam", "get-account-password-policy"), ("iam", "get-credential-report"),
                      ("iam", "list-service-specific-credentials")}
AWS_BINARIES = {"aws", "aws.exe", "aws2"}
LAUNCHERS = {"env", "exec", "nohup", "time", "command", "nice", "ionice", "stdbuf", "caffeinate", "builtin"}
SHELLS = {"sh", "bash", "zsh", "dash", "ksh", "fish"}
INLINE_FLAGS = {"python": {"-c"}, "python3": {"-c"}, "py": {"-c"}, "node": {"-e", "--eval", "-p", "--print"},
                "nodejs": {"-e", "--eval", "-p", "--print"}, "perl": {"-e", "-E"}, "ruby": {"-e"},
                "pwsh": {"-c", "-command"}, "powershell": {"-c", "-command"}}
INTERPRETERS = set(INLINE_FLAGS) | {"pwsh.exe", "powershell.exe", "python.exe", "py.exe"}
# Inline code that calls AWS: an SDK import or client, a module import in PowerShell, an aws CLI phrase or an argv list.
# The SDK named in text ("AWS SDK for Python (Boto3)") is not a call.
INLINE_AWS = re.compile(r"(?i)\b(?:import|from)\s+(?:boto3|botocore|aioboto3)\b|\b(?:boto3|botocore|aioboto3)\s*\.\s*(?:client|resource|session|Session)\b|"
                        r"__import__\(\s*['\"]boto3|require\(\s*['\"](?:aws-sdk|@aws-sdk/)|\bfrom\s+['\"]@aws-sdk/|import\s*\(\s*['\"]@aws-sdk/|"
                        r"Import-Module\s+(?:AWS\.Tools|AWSPowerShell)|\baws\s+[a-z0-9-]+\s+[a-z]+-[a-z-]+|['\"]aws(?:\.exe)?['\"]\s*,")
# Programs that reach a Kubernetes API with this machine's credentials. During a run the cluster is read only through the
# export the person runs (k8s_export.sh, start option `k8s <path>`) or through host inspection (`k8s` with `ssm`), and
# k8s_import.py records it; the agent never runs these itself.
KUBE_BINARIES = {"kubectl", "kubectl.exe", "helm", "helm.exe", "k9s", "oc", "oc.exe", "eksctl", "eksctl.exe", "kubectx", "kubens"}
KUBE_EXPORT_SCRIPTS = {"k8s_export.sh", "k8s_export.ps1"}
KUBE_RUNNERS = {"xargs", "watch", "-exec", "-execdir", "parallel"}
# Inline code that reaches a cluster: a Kubernetes client library, an argv list (["kubectl", ...]) or a command phrase
# ("kubectl get pods", "helm list"). The bare word in a label or a URL ("bastion (kubectl)", "get-helm-3") is not a call.
KUBE_VERBS = ("get|describe|delete|apply|exec|logs|create|patch|edit|scale|rollout|port-forward|cp|run|auth|config|top|label|"
              "annotate|drain|cordon|uncordon|api-resources|api-versions|version|cluster-info|proxy|debug|wait|set|replace")
INLINE_KUBE = re.compile(r"(?i)kubernetes\.client|from\s+kubernetes\s+import|import\s+kubernetes|@kubernetes/client-node|k8s\.io/client-go|"
                         r"['\"](?:kubectl|helm|eksctl|k9s|oc)(?:\.exe)?['\"]\s*,|"
                         r"\b(?:kubectl|oc)\s+(?:" + KUBE_VERBS + r")\b|"
                         r"\bhelm\s+(?:list|ls|get|install|upgrade|uninstall|status|history|rollback|template|repo|test|pull)\b|"
                         r"\beksctl\s+(?:get|create|delete|upgrade|utils|scale|drain|set|unset|enable|anywhere)\b")
KUBE_REASON = ("{0} talks to the Kubernetes API with this machine's credentials; during an assessment the cluster is read only through "
               "the export the person runs (k8s_export.sh, start option k8s <path>) or through host inspection (k8s with ssm), "
               "recorded with k8s_import.py")
GLOBAL_WITH_VALUE = {"--profile", "--region", "--output", "--query", "--endpoint-url", "--cli-connect-timeout", "--cli-read-timeout",
                     "--ca-bundle", "--color", "--cli-binary-format"}
RECENT_SECONDS = 90 * 60
MAX_CONTINUES = 3
STAGES_FILE_HINT = "01-setup/access-check.json, scope.json, 02-toolkit/toolkit-check.json, 03-as-is(-enriched)/inventory.json, 04-review/findings.json + diagrams/as-is.aws.svg, 05-modernization/pathways.json, 06-assessment/assessment.html"


def read_event():
    raw = sys.stdin.read() if not sys.stdin.isatty() else ""
    try:
        data = json.loads(raw) if raw.strip() else {}
    except ValueError:
        data = {}
    return data if isinstance(data, dict) else {}


def command_text(event):
    tool_input = event.get("tool_input") or event.get("toolInput") or event.get("input") or {}
    if isinstance(tool_input, str):
        return tool_input
    for key in ("command", "cmd", "script"):
        value = tool_input.get(key)
        if isinstance(value, str):
            return value
        if isinstance(value, list):
            argv = [str(v) for v in value]
            if len(argv) >= 3 and os.path.basename(argv[0]) in SHELLS and re.fullmatch(r"-[a-z]*c", argv[1]):
                return argv[2]  # ["bash", "-lc", "<script>"]: the script is what runs
            return shlex.join(argv)
    return event.get("command") if isinstance(event.get("command"), str) else ""


AWS_TOOLS = {"use_aws"}  # Kiro CLI's built-in AWS tool: it calls AWS without a shell command line


def cli_name(value):
    """`DescribeInstances` or `describe_instances` -> `describe-instances`; CLI names pass through unchanged."""
    text = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "-", str(value).strip())
    return text.replace("_", "-").lower()


def aws_tool_call(event):
    """(service, operation, arguments) for a structured AWS tool call, ("", "", []) when its fields are missing,
    None for other tools. The tool's parameters become CLI-style `--name value` arguments."""
    tool_input = event.get("tool_input") or event.get("toolInput") or event.get("input") or {}
    if not isinstance(tool_input, dict):
        tool_input = {}
    service = tool_input.get("service_name") or tool_input.get("serviceName") or tool_input.get("service")
    operation = tool_input.get("operation_name") or tool_input.get("operationName") or tool_input.get("operation")
    tool = str(event.get("tool_name") or event.get("toolName") or "")
    if tool not in AWS_TOOLS and not (isinstance(service, str) and isinstance(operation, str)):
        return None
    if not isinstance(service, str) or not isinstance(operation, str) or not service.strip() or not operation.strip():
        return "", "", []
    parameters = tool_input.get("parameters") if isinstance(tool_input.get("parameters"), dict) else {}
    arguments = [part for key, value in parameters.items() for part in ("--" + cli_name(key), str(value))]
    return cli_name(service), cli_name(operation), arguments


def split_substitutions(command):
    """The command with every `$(...)` and backtick substitution blanked out, and the inner commands (nested ones too)."""
    pattern = re.compile(r"\$\(([^()]*)\)|`([^`]*)`")
    text, inner = command, []
    match = pattern.search(text)
    while match:
        inner.append(match.group(1) if match.group(1) is not None else match.group(2))
        text = text[:match.start()] + " " + text[match.end():]
        match = pattern.search(text)
    return text, inner


def strip_wrappers(tokens):
    """Drop env assignments and launchers (`env`, `nohup`, `timeout 60`, `sudo -u x`, ...) in front of a command."""
    return strip_wrappers_with_env(tokens)[0]


def strip_wrappers_with_env(tokens):
    """strip_wrappers, plus the `NAME=value` assignments it dropped (they set the command's environment)."""
    assignments, changed = [], True
    while tokens and changed:
        changed = False
        while tokens and (re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", tokens[0]) or tokens[0] in LAUNCHERS):
            if "=" in tokens[0] and tokens[0] not in LAUNCHERS:
                assignments.append(tokens[0])
            tokens, changed = tokens[1:], True
        if tokens and tokens[0] == "timeout":
            tokens, changed = tokens[2:] if len(tokens) > 2 else [], True
        if tokens and tokens[0] == "sudo":
            tokens, changed = tokens[1:], True
            while tokens and tokens[0].startswith("-"):
                tokens = tokens[2:] if tokens[0] in {"-u", "-g", "-C", "-D", "-h", "-p", "-r", "-t", "-U"} else tokens[1:]
    if tokens and tokens[0] in {"export", "declare", "typeset", "readonly", "set", "setenv"}:
        assignments += [t for t in tokens[1:] if "=" in t]
    return tokens, assignments


SEPARATORS = {";", "&&", "||", "|", "&", "\n", "(", ")", ";;", "|&"}


def shell_words(text):
    """Quote-aware split into words and control operators, so `;` or `&` inside quotes stays part of a word."""
    lexer = shlex.shlex(text, posix=True, punctuation_chars="();<>|&\n")
    lexer.whitespace = " \t\r"
    lexer.whitespace_split = True
    try:
        return list(lexer)
    except ValueError:  # unbalanced quotes: fall back to a plain split so an aws call is still seen
        return re.split(r"\s+|(?<=[;&|()\n])|(?=[;&|()\n])", text)


HEREDOC = re.compile(r"(?<!<)<<(-?)[ \t]*(?:'([^'\n]+)'|\"([^\"\n]+)\"|\\?([A-Za-z_][\w.-]*))")


def split_heredocs(command):
    """The command without its here-document bodies, and [(the line that opened it, body, quoted delimiter)]. A body is
    input, not shell: `python3 - <<'PY'` feeds Python code and `cat > notes.md <<'EOF'` feeds text."""
    lines, kept, docs, i = command.split("\n"), [], [], 0
    while i < len(lines):
        line = lines[i]
        kept.append(line)
        i += 1
        for match in HEREDOC.finditer(line):
            strip_tabs, delimiter = match.group(1) == "-", next(g for g in match.groups()[1:] if g)
            body = []
            while i < len(lines) and (lines[i].lstrip("\t") if strip_tabs else lines[i]) != delimiter:
                body.append(lines[i])
                i += 1
            i += 1  # the delimiter line
            docs.append((line, "\n".join(body), match.group(4) is None))
    return "\n".join(kept), docs


def heredoc_segments(opener, body, quoted, depth):
    """What a here-document runs: a shell runs it as commands, an interpreter as inline code (checked like `-c`); any
    other program reads it as data. An unquoted delimiter still expands `$(...)` and backticks in the body."""
    part = next((p for p in re.split(r"&&|\|\||[;|&]", opener) if HEREDOC.search(p)), opener)
    tokens = strip_wrappers(shell_words(part.split("<<", 1)[0]))
    program = os.path.basename(tokens[0]).lower() if tokens else ""
    out = []
    if program in SHELLS:
        out += segments_with_env(body, depth + 1)
    elif program in INTERPRETERS:
        flags = INLINE_FLAGS.get(program.split(".")[0]) or {"-c"}
        out.append(([program, sorted(flags)[0], body], []))
    if not quoted and program not in SHELLS:
        for nested in split_substitutions(body)[1]:
            out += segments_with_env(nested, depth + 1)
    return out


def segments(command, depth=0):
    """Split a shell command line into simple commands: operators, substitutions, wrappers, `sh -c`, `eval` and
    here-documents."""
    return [tokens for tokens, _ in segments_with_env(command, depth)]


def segments_with_env(command, depth=0):
    """segments, each with the environment assignments in front of it (`AWS_PROFILE=x aws ...`, `export X=y`)."""
    command, docs = split_heredocs(command) if depth < 5 else (command, [])
    text, inner = split_substitutions(command)
    parts, current = [], []
    for word in shell_words(text):
        if word in SEPARATORS:
            parts.append(current)
            current = []
        elif word:
            current.append(word)
    parts.append(current)
    out = []
    for tokens in parts:
        tokens, assignments = strip_wrappers_with_env(tokens)
        if not tokens:
            if assignments:
                out.append(([], assignments))
            continue
        program = os.path.basename(tokens[0])
        inline = next((i for i, t in enumerate(tokens[1:], 1) if re.fullmatch(r"-[a-z]*c", t)), None) if program in SHELLS else None
        if depth < 5 and inline is not None and inline + 1 < len(tokens):
            out += segments_with_env(tokens[inline + 1], depth + 1)
        elif depth < 5 and program == "eval":
            out += segments_with_env(" ".join(tokens[1:]), depth + 1)
        else:
            out.append((tokens, assignments))
    for nested in inner:
        out += segments_with_env(nested, depth + 1) if depth < 5 else []
    for opener, body, quoted in docs:
        out += heredoc_segments(opener, body, quoted, depth)
    return out


def inline_code_reason(tokens):
    """Inline interpreter code that calls AWS (`python3 -c "import boto3..."`) cannot be checked, so it is refused."""
    program = os.path.basename(tokens[0]).lower()
    if program not in INTERPRETERS:
        return None
    for i, token in enumerate(tokens[1:], 1):
        flag = token.lower()
        if flag in {"-encodedcommand", "-ec", "-enc", "-e"} and program.startswith(("pwsh", "powershell")):
            return f"{program} {token} hides the command it runs; run the aws CLI directly"
        if flag in INLINE_FLAGS.get(program.split(".")[0], set()):
            code = " ".join(tokens[i + 1:i + 2])
            if INLINE_AWS.search(code):
                return f"inline {program} code that calls AWS cannot be checked; run the aws CLI or a helper script"
    return None


def kube_reason(tokens, ctx):
    """During a run: the reason a simple command reaches Kubernetes on its own, else None. kubectl, helm, eksctl and the
    like are refused as the program (also behind xargs, watch or find -exec); the export script is refused when a shell
    runs it (reading it is fine); inline code that calls Kubernetes is refused; and ~/.kube, which holds this machine's
    cluster credentials, is not read."""
    if not ctx or not tokens:
        return None
    names = [os.path.basename(re.sub(r"^[$(`]+", "", t)) for t in tokens]
    for k, name in enumerate(names):
        if name in KUBE_BINARIES and (k == 0 or tokens[k - 1] in KUBE_RUNNERS or names[k - 1] in KUBE_RUNNERS):
            return KUBE_REASON.format(name)
    program = names[0].lower()
    if names[0] in KUBE_EXPORT_SCRIPTS or (program.split(".")[0] in SHELLS | {"pwsh", "powershell", "source", "."}
                                           and any(n in KUBE_EXPORT_SCRIPTS for n in names[1:])):
        return ("k8s_export is for the person to run with their own kubectl access; the agent asks for the file it writes "
                "(start option k8s <path>) and records it with k8s_import.py")
    if program in INTERPRETERS:
        for i, token in enumerate(tokens[1:], 1):
            if token.lower() in INLINE_FLAGS.get(program.split(".")[0], set()) and INLINE_KUBE.search(" ".join(tokens[i + 1:i + 2])):
                return f"inline {program} code that calls Kubernetes cannot be checked; " + KUBE_REASON.format("it").split("; ", 1)[1]
    home = (Path.home() / ".kube").resolve()
    for k, token in enumerate(tokens):
        if ".kube" in token and tokens[k - 1] != "--kubeconfig" and not token.startswith("--kubeconfig="):  # a path on the inspected host
            target = expand(token, ctx["root"])
            if target == home or home in target.parents:
                return "~/.kube holds this machine's Kubernetes credentials; the assessment does not read it"
    return None


# Package installs during a run: the stage helpers bring what an assessment needs, and nothing else is installed from the
# internet (a field run pip-installed a machine-translation package and its model when its translators stalled).
INSTALL = re.compile(r"^(?:sudo\s+)?(?:\S*/)?(?:(?:pip3?|pipx|conda|mamba|micromamba|brew|gem|port)\s+(?:install|add)\b|"
                     r"python[0-9.]*\s+-m\s+pip\s+install\b|uv\s+(?:pip\s+install|add|tool\s+install)\b|"
                     r"(?:apt|apt-get|yum|dnf)\s+install\b)")


def helper_profile_reason(tokens, ctx):
    """During a run: a stage helper (or any program other than the aws CLI, which scope_reason judges) given a --profile
    that is not the run's. A field run on environment credentials had a reviewer pass another account's profile to the
    price helper."""
    if not ctx or not tokens or os.path.basename(tokens[0]) in ("aws", "aws.exe"):
        return None
    values = [tokens[k + 1] for k, t in enumerate(tokens[:-1]) if t == "--profile"]
    values += [t.split("=", 1)[1] for t in tokens if t.startswith("--profile=")]
    for value in (v.strip("'\"") for v in values):
        if not value or value.startswith("-"):  # --profile "" reaches here as the next option: no profile given
            continue
        if ctx["mode"] != "profile":
            return "this run uses the environment credentials stage 1 verified; --profile would switch identities"
        if value != ctx["profile"]:
            return f"AWS calls in this run use --profile {ctx['profile']} (the profile stage 1 verified); this command uses --profile {value}"
    return None


def install_reason(tokens, ctx):
    """During a run: the reason a command installs a package, else None (npm is left to the toolkit's renderer setup)."""
    if not ctx or not tokens:
        return None
    if INSTALL.search(" ".join(tokens)):
        return ("an assessment installs no packages: the stage helpers bring what the run needs, and a report is "
                "translated by the translators themselves, never by a translation package, engine or service")
    return None


# Programs whose arguments are text or file names, never a command they start: `grep -n aws doctor.py` or `echo aws`
# names the word, it does not run the CLI. `find` runs a command only after -exec/-execdir/-ok/-okdir.
TEXT_PROGRAMS = {"grep", "egrep", "fgrep", "rg", "ag", "ack", "sed", "awk", "gawk", "cat", "echo", "printf", "head", "tail",
                 "less", "more", "jq", "yq", "ls", "wc", "sort", "uniq", "cut", "tr", "diff", "cmp", "file", "stat", "basename",
                 "dirname", "realpath", "readlink", "test", "[", "which", "type", "whereis", "man", "git", "find"}
FIND_EXEC = {"-exec", "-execdir", "-ok", "-okdir"}


def aws_call(tokens):
    """(service, operation, arguments) of the aws invocation in the tokens, found anywhere so that `xargs aws ...`,
    `find -exec aws ...` and `watch aws ...` are checked too; None when no aws binary appears or when the word is only an
    argument of a program that reads text (`grep aws`, `echo aws`)."""
    start = next((i for i, t in enumerate(tokens) if os.path.basename(re.sub(r"^[$(`]+", "", t)) in AWS_BINARIES), None)
    if start is None:
        return None
    program = os.path.basename(tokens[0]) if tokens else ""
    substituted = tokens[start][:1] in {"$", "(", "`"}  # `echo $(aws ...)` runs the CLI inside the argument
    if (start > 0 and not substituted and program in TEXT_PROGRAMS
            and not (program == "find" and FIND_EXEC & set(tokens[1:start]))):
        return None
    positional, i = [], start + 1
    while i < len(tokens) and len(positional) < 2:
        t = tokens[i]
        if t in GLOBAL_WITH_VALUE:
            i += 2
        elif t.startswith("--"):
            i += 1
        else:
            positional.append(t)
            i += 1
    service = positional[0] if positional else ""
    operation = positional[1] if len(positional) > 1 else ""
    return service, operation, tokens[i:]


def option_value(arguments, name):
    for k, token in enumerate(arguments):
        if token == name and k + 1 < len(arguments):
            return arguments[k + 1]
        if token.startswith(name + "="):
            return token.split("=", 1)[1]
    return None


# AWS CLI commands that change the CLI installation itself rather than call AWS: `aws update` replaces the local
# binaries (and on Windows 2.36.0 to 2.39.0 could run a file from the working folder, CVE-2026-151629).
CLI_SELF_COMMANDS = {"update"}


def judge(service, operation, arguments=()):
    """None when allowed, else the reason the call is blocked."""
    arguments = list(arguments)
    if service in CLI_SELF_COMMANDS:
        return f"aws {service} changes the AWS CLI installation, not an AWS call; the person upgrades the CLI outside the run"
    if service in ALLOW_SERVICES:
        return None
    if service == "configure":
        key = next((a for a in arguments if not a.startswith("-")), "")
        if operation not in CONFIGURE_ALLOWED:
            return f"aws configure {operation} is not allowed; the assessment only lists profiles and sets profile options"
        if operation in {"get", "set"} and CREDENTIAL_KEY.search(key):
            return f"aws configure {operation} {key} reads or writes credential material; use a profile with a role"
        return None
    if (service, operation) in DENY:
        return f"aws {service} {operation} reads data content or credentials; the assessment never does (see docs/iam/assessment-policy.json)"
    if (service, operation) == ("ssm", "send-command"):
        document = option_value(arguments, "--document-name")
        if document != HOST_INSPECTION_DOCUMENT:
            return f"aws ssm send-command is allowed only with the {HOST_INSPECTION_DOCUMENT} document the host inspection uses"
        return None
    if (service, operation) in ALLOW_EXACT:
        return None
    if SENSITIVE_OPERATION.search(operation) and (service, operation) not in SENSITIVE_METADATA:
        return f"aws {service} {operation} returns secret material; the assessment never reads it"
    if service == "s3" and operation != "ls":
        return f"aws s3 {operation} moves object data; only `aws s3 ls` and s3api metadata calls are allowed"
    if service == "ssm" and operation.startswith("get-command"):
        return None
    if operation.startswith(READ_PREFIXES):
        return None
    if not operation or operation == "help" or operation == "wait":
        return None  # `aws <service> help`, `aws <service> wait <read-condition>`
    return f"aws {service} {operation} is not a read-only metadata call; the assessment runs describe/list/get only"


BOOTSTRAP = {("sts", "get-caller-identity"), ("sso", "login"), ("sso", "logout"), ("login", ""), ("help", ""), ("", "")}
# Environment variables that change which credentials, profile files or endpoint the AWS CLI uses.
CREDENTIAL_ENV = re.compile(r"^(AWS_ACCESS_KEY_ID|AWS_SECRET_ACCESS_KEY|AWS_SESSION_TOKEN|AWS_SECURITY_TOKEN|AWS_CONFIG_FILE|"
                            r"AWS_SHARED_CREDENTIALS_FILE|AWS_ROLE_ARN|AWS_ROLE_SESSION_NAME|AWS_WEB_IDENTITY_TOKEN_FILE|"
                            r"AWS_CONTAINER_CREDENTIALS_[A-Z_]+|AWS_CONTAINER_AUTHORIZATION_TOKEN[A-Z_]*|AWS_ENDPOINT_URL[A-Z_]*|"
                            r"AWS_CA_BUNDLE|AWS_LOGIN_CACHE_DIRECTORY)=")
PROFILE_ENV = re.compile(r"^(AWS_PROFILE|AWS_DEFAULT_PROFILE)=(.*)$")
# Profile settings that decide which identity a profile resolves to; frozen once the run's profile is verified.
IDENTITY_KEYS = re.compile(r"(?i)(^|\.)(role_arn|source_profile|credential_source|credential_process|mfa_serial|"
                           r"web_identity_token_file|role_session_name|external_id|sso_[a-z_]+|endpoint_url|ca_bundle)$")
FILE_PATH_KEYS = ("path", "file_path", "filePath", "target_file", "notebook_path", "destination", "new_path", "old_path")
WRITE_PROGRAMS = {"cp", "mv", "rm", "tee", "truncate", "ln", "install", "chmod", "chown", "touch", "dd", "rsync", "unlink",
                  "rmdir", "mkdir", "shred", "patch", "ed"}
PLAN_FILE = "agent-commands.json"
APPROVED_FILE = "agent-commands.approved.json"


def run_context(project_root):
    """The assessment run the guard enforces, once stage 1 has written its scope: the latest run under ./artifacts
    with scope.json. None outside an assessment project, so the guard then only applies its read-only rules."""
    run = latest_run(project_root) if project_root else None
    if run is None or not (run / "scope.json").is_file():
        return None
    try:
        scope = json.loads((run / "scope.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        scope = {}
    auth = scope.get("auth") or {}
    return {"run": run, "root": Path(project_root).resolve(), "mode": auth.get("mode"), "profile": auth.get("profile"),
            "regions": scope.get("regions") or []}


def protected_paths(ctx):
    """Files the agent must not change while a run is active: AWS credentials and config, the installed skills and
    hook settings (with the guard's heartbeat and the AWS files `moda-skill launch` wrote for the run), and the run files
    that record what the person and the checks decided."""
    home, root, run = Path.home(), ctx["root"], ctx["run"]
    roots = [home / ".aws", home / ".kiro/skills", home / ".claude/skills", home / ".agents/skills", home / ".kiro/hooks",
             home / ".codex/hooks.json", home / ".claude/settings.json", home / ".local/share/moda-skill",
             root / ".kiro/skills", root / ".claude/skills", root / ".agents/skills", root / ".kiro/hooks",
             root / ".claude/settings.json", root / ".claude/settings.local.json", root / ".codex/hooks.json",
             root / ".moda/aws", root / GUARD_SEEN]
    files = [run / "01-setup/access-check.json", run / "scope.json", run / APPROVED_FILE]
    return [p.resolve() for p in roots], [p.resolve() for p in files]


def expand(path, root):
    text = os.path.expandvars(os.path.expanduser(str(path).strip().strip("'\"")))
    candidate = Path(text)
    return (candidate if candidate.is_absolute() else Path(root) / candidate).resolve()


def protected_reason(path, ctx):
    roots, files = protected_paths(ctx)
    target = expand(path, ctx["root"])
    for item in files:
        if target == item:
            return f"{item.name} records the run's verified access and decisions; only the stage helpers write it"
    for item in roots:
        if target == item or item in target.parents:
            return f"{item} holds credentials, skills or hook settings; the agent does not change it during an assessment"
    return None


def file_tool_paths(event):
    """Paths a file-editing tool is about to write (Kiro write, Claude Code Edit/Write, Codex apply_patch)."""
    tool_input = event.get("tool_input") or event.get("toolInput") or event.get("input") or {}
    paths = []
    if isinstance(tool_input, dict):
        for key in FILE_PATH_KEYS:
            if isinstance(tool_input.get(key), str):
                paths.append(tool_input[key])
        for key in ("paths", "files"):
            if isinstance(tool_input.get(key), list):
                paths += [p if isinstance(p, str) else str(p.get("path", "")) for p in tool_input[key] if p]
        text = "\n".join(v for v in tool_input.values() if isinstance(v, str))
    else:
        text = str(tool_input)
    patch = r"(?m)^\*\*\* (?:Add File|Update File|Delete File|Move to): (.+)$"  # Codex apply_patch
    paths += [p.strip() for p in re.findall(patch, text)]
    return [p for p in paths if p]


def shell_write_targets(tokens):
    """Paths a simple command writes: redirection targets, and the arguments of programs that change files."""
    targets = [tokens[k + 1] for k, t in enumerate(tokens[:-1]) if t in {">", ">>", ">|", "&>", "&>>", ">&"}]
    program = os.path.basename(tokens[0]) if tokens else ""
    edits_in_place = program in {"sed", "perl", "ruby"} and any(re.fullmatch(r"-[a-zA-Z]*i.*", t) for t in tokens[1:])
    if program in WRITE_PROGRAMS or edits_in_place:
        targets += [t for t in tokens[1:] if not t.startswith("-")]
    return targets


def canonical(service, operation, arguments):
    """A call in comparable form: service, operation and the sorted (option, value) pairs."""
    pairs, k, arguments = [], 0, list(arguments)
    while k < len(arguments):
        token = arguments[k]
        if token.startswith("--") and "=" in token:
            pairs.append(token.split("=", 1))
            k += 1
        elif token.startswith("--") and k + 1 < len(arguments) and not arguments[k + 1].startswith("--"):
            pairs.append([token, arguments[k + 1]])
            k += 2
        else:
            pairs.append([token, ""] if token.startswith("--") else ["", token])
            k += 1
    return [service, operation, sorted(pairs)]


def cli_canonical(tokens):
    """canonical() of the aws invocation in the tokens, with global options (`--profile`, `--region`) included."""
    start = next(i for i, t in enumerate(tokens) if os.path.basename(re.sub(r"^[$(`]+", "", t)) in AWS_BINARIES)
    positional, rest, i = [], [], start + 1
    while i < len(tokens):
        t = tokens[i]
        if t.startswith("--"):
            rest.append(t)
            if "=" not in t and i + 1 < len(tokens) and not tokens[i + 1].startswith("--") and (t in GLOBAL_WITH_VALUE or len(positional) >= 2):
                rest.append(tokens[i + 1])
                i += 1
        elif len(positional) < 2:
            positional.append(t)
        else:
            rest.append(t)
        i += 1
    positional += [""] * (2 - len(positional))
    return canonical(positional[0], positional[1], rest)


def tool_canonical(event):
    tool_input = event.get("tool_input") or event.get("toolInput") or {}
    service, operation, arguments = aws_tool_call(event)
    if tool_input.get("region"):
        arguments += ["--region", str(tool_input["region"])]
    if tool_input.get("profile_name") or tool_input.get("profile"):
        arguments += ["--profile", str(tool_input.get("profile_name") or tool_input.get("profile"))]
    return canonical(service, operation, arguments)


def call_profile(form):
    return next((v for k, v in form[2] if k == "--profile"), None)


def scope_reason(form, ctx, assignments=(), arguments=None):
    """Profile pinning: during a run every AWS call uses the profile stage 1 verified, and nothing swaps credentials."""
    for assignment in assignments:
        if CREDENTIAL_ENV.match(assignment):
            return f"{assignment.split('=', 1)[0]} would change the credentials or endpoint the AWS CLI uses during the assessment"
        match = PROFILE_ENV.match(assignment)
        if match and (ctx["mode"] != "profile" or match.group(2).strip("'\"") != ctx["profile"]):
            return f"{match.group(1)} must stay the run's profile ({ctx['profile'] or 'environment credentials'})"
    if form is None:
        return None
    service, operation = form[0], form[1]
    profile = call_profile(form)
    if service == "configure":
        if operation == "set":
            ordered = arguments if arguments is not None else [v for k, v in form[2] if k == ""]
            key = next((a for a in ordered if not a.startswith("-")), "")
            target = key.split(".")[1] if key.startswith("profile.") and key.count(".") >= 2 else (profile or "default")
            if IDENTITY_KEYS.search(key) and (ctx["mode"] != "profile" or target == ctx["profile"]):
                return f"aws configure set {key} would change which identity the run's verified profile uses"
        return None
    if (service, operation) in BOOTSTRAP or service in {"sso", "login", "help"}:
        return None
    if ctx["mode"] == "profile":
        if profile != ctx["profile"]:
            return (f"AWS calls in this run use --profile {ctx['profile']} (the profile stage 1 verified); "
                    f"this call uses {('--profile ' + profile) if profile else 'no --profile'}")
    elif profile:
        return "this run uses the environment credentials stage 1 verified; --profile would switch identities"
    return None


def plan_reason(form, ctx):
    """Approved-command mode: during a run the agent's own AWS calls must be ones plan_check.py approved."""
    service, operation = form[0], form[1]
    if service in {"configure", "sso", "login", "help"} or (service, operation) in BOOTSTRAP:
        return None
    hint = (f"write it to {ctx['run'] / PLAN_FILE}, run `python3 <skills>/moda-skill/scripts/plan_check.py --run-dir "
            f"{ctx['run']}`, then run exactly the approved command")
    approved_file, plan_file = ctx["run"] / APPROVED_FILE, ctx["run"] / PLAN_FILE
    try:
        approved = json.loads(approved_file.read_text(encoding="utf-8"))
        import hashlib  # here, not at the top: OpenSSL takes a fifth of the guard's start-up and most calls never need it
        current = hashlib.sha256(plan_file.read_bytes()).hexdigest()
    except (OSError, ValueError):
        return f"aws {service} {operation} is not in an approved command list; {hint}"
    if approved.get("source_sha256") != current:
        return f"{PLAN_FILE} changed after it was approved; {hint}"
    if not any(entry.get("form") == form for entry in approved.get("commands", [])):
        return f"aws {service} {operation} with these arguments is not in the approved list; {hint}"
    return None


# A shell command the guard looks at: AWS, encoded PowerShell, Kubernetes tools, or a path of the skills, hooks and run records.
RELEVANT = re.compile(r"(?i)aws|boto|encodedcommand|-enc\b|\bpwsh\b|\bpowershell\b|\.kiro|\.claude|\.agents|\.codex|install|\badd\b|--profile|"
                      r"kubectl|helm|k9s|eksctl|kubectx|kubens|\boc\b|k8s_export|kubernetes|\.kube|"
                      + re.escape(APPROVED_FILE) + "|access-check|scope\\.json|moda-skill|guard-seen")


GUARD_SEEN = ".moda/guard-seen.json"


def mark_guard_seen(project_root):
    """The heartbeat `moda.py preflight` reads: the guard ran for the preflight command itself, so it runs in this client
    session (hooks registered, trusted and enabled). A folder that cannot be written is left alone."""
    if not project_root:
        return
    try:
        path = Path(project_root) / GUARD_SEEN
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"seen_at": time.time()}) + "\n", encoding="utf-8")
    except OSError:
        pass


def guard(event, project_root=None, pinned=False):
    """`pinned` is set when the hook command names the project (`--root`); the agent's current folder, which a `cd` can
    move into a subfolder, then does not decide which run is enforced."""
    paths, structured, command = file_tool_paths(event), aws_tool_call(event), command_text(event)
    if command and "moda.py" in command and "preflight" in command:
        mark_guard_seen(project_root if pinned else (event.get("cwd") or project_root))
    if not paths and structured is None and not (command and RELEVANT.search(command)):
        return 0  # nothing to check: answer before reading the run folder, so a loaded host still answers in time
    ctx = run_context(project_root if pinned else (event.get("cwd") or project_root))
    blocked = []
    if ctx:
        for path in paths:
            reason = protected_reason(path, ctx)
            if reason:
                blocked.append(reason)
        if blocked:
            sys.stderr.write("moda-skill read-only guard blocked this file change:\n- " + "\n- ".join(dict.fromkeys(blocked)) + "\n")
            return 2
    if structured is not None:
        service, operation, arguments = structured
        reason = judge(service, operation, arguments) if service and operation else (
            "this AWS tool call names no service and operation, so it cannot be checked")
        if not reason and ctx:
            form = tool_canonical(event)
            reason = scope_reason(form, ctx) or plan_reason(form, ctx)
        if reason:
            sys.stderr.write("moda-skill read-only guard blocked this AWS tool call:\n- " + reason +
                             "\nUse the equivalent describe/list/get call, or tell the person what you needed and why.\n")
            return 2
        return 0
    if not command or not RELEVANT.search(command):
        return 0
    for tokens, assignments in segments_with_env(command):
        if ctx:
            reason = scope_reason(None, ctx, assignments)
            if reason:
                blocked.append(reason)
            for target in shell_write_targets(tokens):
                reason = protected_reason(target, ctx)
                if reason:
                    blocked.append(reason)
            if any(".aws/credentials" in t or re.search(r"\.aws/(sso|cli|login)/cache", t) for t in tokens):
                blocked.append("~/.aws/credentials and the credential caches hold secrets; the assessment never reads them")
        if not tokens:
            continue
        reason = (inline_code_reason(tokens) or kube_reason(tokens, ctx) or install_reason(tokens, ctx)
                  or helper_profile_reason(tokens, ctx))
        if reason:
            blocked.append(reason)
            continue
        call = aws_call(tokens)
        if call is None:
            continue
        reason = judge(*call)
        if not reason and ctx:
            form = cli_canonical(tokens)
            reason = scope_reason(form, ctx, arguments=call[2]) or plan_reason(form, ctx)
        if reason:
            blocked.append(reason)
    if blocked:
        sys.stderr.write("moda-skill read-only guard blocked this command:\n- " + "\n- ".join(dict.fromkeys(blocked)) +
                         "\nUse the equivalent describe/list/get call, or tell the person what you needed and why.\n")
        return 2
    return 0


def latest_run(project_root):
    root = Path(project_root) / "artifacts"
    runs = [r for w in root.iterdir() if w.is_dir() for r in w.iterdir() if r.is_dir()] if root.is_dir() else []
    return max(runs, key=lambda p: p.stat().st_mtime) if runs else None


def newest_mtime(run):
    newest = run.stat().st_mtime
    for path in run.rglob("*"):
        try:
            newest = max(newest, path.stat().st_mtime)
        except OSError:
            pass
    return newest


# Kiro CLI records a turn's usage when the turn ends and, after its stop gate has continued a turn, may not run the Stop
# hooks again at the real end. So one background refresher per run waits for the report, then refreshes on a widening
# schedule for about half an hour; a second stop while it runs leaves it alone (pid file in the run folder).
DELAYED_REFRESH = ("import os, pathlib, subprocess, sys, time\n"
                   "report = pathlib.Path(sys.argv[1])\n"
                   "lock = report.parent.parent / '.moda-refresh.pid'\n"
                   "try:\n"
                   "    os.kill(int(lock.read_text()), 0)\n"
                   "    sys.exit(0)  # another refresher is already waiting for this run\n"
                   "except (OSError, ValueError):\n"
                   "    pass\n"
                   "lock.write_text(str(os.getpid()))\n"
                   "try:\n"
                   "    for _ in range(180):  # up to 90 minutes: it can start while the inventory is still being collected\n"
                   "        if report.is_file():\n"
                   "            break\n"
                   "        time.sleep(30)\n"
                   "    if report.is_file():\n"
                   "        for wait in (25, 60, 120, 120, 180, 180, 300, 300, 300, 300):\n"
                   "            time.sleep(wait)\n"
                   "            subprocess.run(sys.argv[2:], capture_output=True, timeout=90)\n"
                   "finally:\n"
                   "    try:\n"
                   "        lock.unlink()\n"
                   "    except OSError:\n"
                   "        pass\n")


# Seconds the stop hook waits for the usage refresh before handing it to a background process; inside the clients' 90 s
# limit for the stop hook.
REFRESH_SECONDS = 60


def refresh_usage(run, event, delayed=False):
    """After a turn of a finished run: re-read the AI tool's session records and rewrite the report's usage block, so the
    turn that wrote the report is counted too. Never blocks the stop and never fails it. `delayed` also starts the same
    refresh in the background 25 seconds later: Kiro CLI writes a turn's usage only after its stop hook has run, so the
    refresh at the stop itself misses the last (and usually largest) turn."""
    import subprocess  # nosec B404 - this skill's own script, list-form arguments
    script = Path(__file__).resolve().parents[2] / "aws-modernization-pathway/scripts/assessment_report.py"
    report = run / "06-assessment/assessment.html"
    if not script.is_file() or not (report.is_file() or delayed):
        return
    command = [sys.executable, str(script), "refresh-usage", "--run-dir", str(run)]
    transcript = event.get("transcript_path") if isinstance(event, dict) else None
    if isinstance(transcript, str) and transcript.endswith(".jsonl") and Path(transcript).is_file():
        command += ["--transcript", transcript]
    if report.is_file():
        try:
            subprocess.run(command, capture_output=True, text=True, timeout=REFRESH_SECONDS)  # nosec B603
        except subprocess.TimeoutExpired:
            # a loaded machine: finish the refresh in the background rather than leave the report on mid-run figures
            try:
                subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,  # nosec B603
                                 start_new_session=True, close_fds=True)
            except OSError:
                pass
        except (OSError, subprocess.SubprocessError):
            pass
    if delayed and not os.environ.get("MODA_NO_DELAYED_REFRESH"):
        try:
            subprocess.Popen([sys.executable, "-c", DELAYED_REFRESH, str(report), *command], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,  # nosec B603
                             stderr=subprocess.DEVNULL, start_new_session=True, close_fds=True)
        except OSError:
            pass


# Names of common run languages for the stop gate's reminder; another code is named by its code.
LANGUAGE_NAMES = {"ko": "Korean", "ja": "Japanese", "zh": "Chinese", "de": "German", "fr": "French", "es": "Spanish", "pt": "Portuguese", "it": "Italian"}


def stop(event, project_root):
    run = latest_run(project_root)
    if run is None or (run / ".moda-paused").exists():
        return 0
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import moda  # noqa: E402
    info = moda.inspect(run)
    # Kiro CLI hands the hook no transcript and records the turn after the hook: refresh again once it has, also when the
    # turn ended while the report was still rendering in the background (stage 5 not yet done).
    kiro = (Path(project_root) / ".kiro").is_dir() and not (isinstance(event, dict) and event.get("transcript_path"))
    if event.get("stop_hook_active"):
        # Claude Code's stop after the hook asked to continue: never block twice, but count the turn that finished the run
        if info["complete"]:
            refresh_usage(run, event, delayed=kiro)
        return 0
    if info["complete"]:
        refresh_usage(run, event, delayed=kiro)
        summary = run / "06-assessment/assessment-summary.json"
        try:
            status = json.loads(summary.read_text(encoding="utf-8")).get("status", "")
        except (OSError, ValueError):
            status = ""
        language = info.get("language", "en")
        if not str(status).startswith("Draft") and (language.split("-")[0] == "en" or info.get("deliverable")):
            return 0
        if str(status).startswith("Draft"):
            reason = f"The report for {info['workload']}/{info['run_id']} is still '{status}'. Fix what the status names (diagram coverage or missing diagrams), re-run assessment_report.py, then finish."
        else:
            reason = (f"The run language is {language}, but 06-assessment-{language}/assessment.html does not exist yet. Translate the finished English "
                      f"report with the output-language workflow (localize_artifacts.py prepare, chunks, merge, check, apply), then finish.")
    else:
        stage = next(s for s in info["stages"] if s["state"] != "done")
        if kiro:
            # Once Kiro's stop gate has continued a turn, the end of that turn may run no Stop hook; when stages 3 to 5 run
            # in that one turn, this is the last chance to start the refresher, which waits for the report.
            refresh_usage(run, event, delayed=True)
        if time.time() - newest_mtime(run) > RECENT_SECONDS:
            return 0
        reason = (f"Run {info['workload']}/{info['run_id']} is not finished: stage {stage['stage']} is {stage['state']} "
                  f"(missing {', '.join(stage['missing'])}). Continue with that stage skill. If you stopped because the person must decide something, "
                  f"run `python3 <skills>/moda-skill/scripts/hook.py pause \"<what you need>\"` and ask them.")
    language = str(info.get("language") or "en")
    if language.split("-")[0] != "en":
        # the gate fires during stage 5 (specialists, synthesis, rendering, translation), where progress lines drift into English
        name = LANGUAGE_NAMES.get(language.split("-")[0].lower())
        reason += (f" Write your progress lines and messages to the person in the run language, "
                   f"{f'{name} ({language})' if name else language}.")
    counter = run / ".moda-stop-continues"
    try:
        count = int(counter.read_text().strip() or 0)
    except (OSError, ValueError):
        count = 0
    if count >= MAX_CONTINUES:
        return 0
    counter.write_text(str(count + 1))
    # Claude Code shows a block as "Stop hook reported a problem"; the reason says it is the run continuing
    print(json.dumps({"decision": "block", "reason": "moda-skill keeps the run going (not an error). " + reason}))
    return 0


def main():
    if len(sys.argv) < 2 or sys.argv[1] not in {"guard", "stop", "pause", "resume"}:
        print(__doc__)
        return 2
    pinned = "--root" in sys.argv[2:-1]
    root_arg = sys.argv[sys.argv.index("--root") + 1] if pinned else None
    project_root = root_arg or os.environ.get("MODA_PROJECT_ROOT") or os.getcwd()
    if sys.argv[1] == "guard":
        return guard(read_event(), project_root, pinned=pinned)
    if sys.argv[1] == "stop":
        return stop(read_event(), project_root)
    run = latest_run(project_root)
    if run is None:
        print("no run to mark")
        return 0
    if sys.argv[1] == "pause":
        (run / ".moda-paused").write_text(" ".join(sys.argv[2:]) or "waiting for the person", encoding="utf-8")
        print(f"paused {run.parent.name}/{run.name}")
    else:
        for name in (".moda-paused", ".moda-stop-continues"):
            (run / name).unlink(missing_ok=True)
        print(f"resumed {run.parent.name}/{run.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
