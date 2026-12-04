"""Hooks: read-only guard decisions, stop-gate decisions, and `config --hooks` wiring. No AWS calls, no network."""
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from harness import run_python

ROOT = Path(__file__).resolve().parents[1]
HOOK = ROOT / "skills/moda-skill/scripts/hook.py"
CLI = ROOT / "scripts/moda_skill_cli.py"

spec = importlib.util.spec_from_file_location("moda_hook", HOOK)
hook = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hook)


def run_hook(mode, event, cwd):
    return run_python(str(HOOK), mode, input=json.dumps(event), capture_output=True, text=True, cwd=cwd)


class ReadOnlyGuard(unittest.TestCase):
    ALLOWED = [
        "aws ec2 describe-instances --region us-east-1",
        "AWS_PROFILE=x aws --profile p sts get-caller-identity --output json",
        "aws configure list-profiles && aws configure set region us-east-1 --profile a",
        "ACCT=$(aws sts get-caller-identity --query Account --output text); aws ec2 describe-vpcs",
        "aws s3 ls && aws s3api list-buckets && aws s3api get-bucket-encryption --bucket b",
        "aws ssm send-command --instance-ids i-1 --document-name AWS-RunShellScript --parameters commands=uptime",
        "aws ssm get-command-invocation --command-id c --instance-id i-1",
        "aws wafv2 get-web-acl-for-resource --resource-arn a",
        "aws cloudtrail lookup-events --max-items 5",
        "aws iam get-role-policy --role-name r --policy-name p",
        "aws cloudformation get-template --stack-name s",
        "aws codecommit get-file --repository-name r --file-path app.py",
        "python3 collect.py --profile p | tee out.log",
        "aws sso login --profile assessment",
        "aws ec2 help",
    ]
    BLOCKED = [
        ("aws ec2 terminate-instances --instance-ids i-1", "not a read-only"),
        ("aws cloudformation deploy --stack-name x --template-file t.yaml", "not a read-only"),
        ("aws iam create-user --user-name x", "not a read-only"),
        ("aws secretsmanager get-secret-value --secret-id x", "data content or credentials"),
        ("aws ssm get-parameter --name /x --with-decryption", "data content or credentials"),
        ("aws s3api get-object --bucket b --key k out", "data content or credentials"),
        ("aws s3 cp s3://b/k .", "moves object data"),
        ("aws s3 sync s3://b .", "moves object data"),
        ("aws logs get-log-events --log-group-name g --log-stream-name s", "data content or credentials"),
        ("aws lambda get-function --function-name f", "data content or credentials"),
        ("aws ecr get-login-password | docker login --username AWS --password-stdin x", "data content or credentials"),
        ("aws eks update-kubeconfig --name c", "not a read-only"),
        ("aws ec2 describe-instances; aws ec2 modify-instance-attribute --instance-id i --no-source-dest-check", "not a read-only"),
        ("timeout 60 aws rds delete-db-instance --db-instance-identifier d", "not a read-only"),
        ("cd /tmp && env AWS_REGION=us-east-1 aws dynamodb scan --table-name t", "data content or credentials"),
        ("aws kms generate-data-key --key-id k --key-spec AES_256", "not a read-only"),
        ("aws apigateway test-invoke-method --rest-api-id a --resource-id r --http-method GET", "not a read-only"),
        ("aws ssm start-session --target i-1", "not a read-only"),
    ]
    # Verb families that change something. The guard decides on the command alone, before any call is made, so the
    # result is the same whatever the credentials allow (an administrator role included).
    MUTATING_VERBS = ("create", "delete", "put", "update", "modify", "run", "start", "stop", "terminate", "reboot",
                      "attach", "detach", "associate", "disassociate", "register", "deregister", "enable", "disable",
                      "tag", "untag", "add", "remove", "set", "reset", "replace", "restore", "import", "copy", "upload",
                      "publish", "send", "invoke", "execute", "rotate", "authorize", "revoke", "accept", "reject",
                      "cancel", "apply", "generate", "test")
    MUTATING_SERVICES = ("ec2", "iam", "s3api", "rds", "lambda", "ecs", "eks", "cloudformation", "dynamodb", "kms",
                         "secretsmanager", "ssm", "sns", "sqs", "elbv2", "route53", "organizations", "sts")

    @staticmethod
    def decide(command):
        reasons = [hook.judge(*call) for tokens in hook.segments(command) for call in [hook.aws_call(tokens)] if call]
        return [r for r in reasons if r]

    def test_allowed_commands_pass(self):
        for command in self.ALLOWED:
            with self.subTest(command=command):
                self.assertEqual(self.decide(command), [])
        result = run_hook("guard", {"tool_name": "execute_bash", "tool_input": {"command": self.ALLOWED[0]}}, ROOT)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_writes_and_data_reads_are_blocked_with_a_reason(self):
        for command, reason in self.BLOCKED:
            with self.subTest(command=command):
                reasons = self.decide(command)
                self.assertTrue(reasons, command)
                self.assertIn(reason, " ".join(reasons))
        result = run_hook("guard", {"tool_name": "Bash", "tool_input": {"command": self.BLOCKED[0][0]}}, ROOT)
        self.assertEqual(result.returncode, 2)
        self.assertIn("read-only guard blocked", result.stderr)

    def test_non_aws_commands_and_malformed_events_are_ignored(self):
        self.assertEqual(run_hook("guard", {"tool_input": {"command": "ls -la && git status"}}, ROOT).returncode, 0)
        self.assertEqual(run_python(str(HOOK), "guard", input="not json", capture_output=True, text=True).returncode, 0)
        self.assertEqual(run_hook("guard", {"tool_input": {"command": "echo 'aws is a cloud'"}}, ROOT).returncode, 0)

    def test_judge_covers_every_denied_pair(self):
        for service, operation in hook.DENY:
            self.assertIsNotNone(hook.judge(service, operation), (service, operation))

    def test_every_mutating_verb_is_blocked_on_every_service(self):
        for service in self.MUTATING_SERVICES:
            for verb in self.MUTATING_VERBS:
                operation = f"{verb}-resource"
                with self.subTest(service=service, operation=operation):
                    self.assertIsNotNone(hook.judge(service, operation))
                    self.assertTrue(self.decide(f"aws {service} {operation} --region us-east-1"))
        # The one write the assessment performs, and only with the document the host inspection uses.
        self.assertIsNone(hook.judge("ssm", "send-command", ["--instance-ids", "i-1", "--document-name", "AWS-RunShellScript"]))
        self.assertIsNone(hook.judge("ssm", "send-command", ["--document-name=AWS-RunShellScript"]))
        for arguments in ([], ["--document-name", "AWS-RunPowerShellScript"], ["--document-name", "Custom-Doc"]):
            with self.subTest(arguments=arguments):
                self.assertIn("AWS-RunShellScript document", hook.judge("ssm", "send-command", arguments))

    def test_reads_that_return_secrets_or_credentials_are_blocked(self):
        for service, operation in (("secretsmanager", "batch-get-secret-value"), ("ssm", "get-parameter-history"),
                                   ("ec2", "get-password-data"), ("ec2", "get-console-output"),
                                   ("codeartifact", "get-authorization-token"), ("ecr-public", "get-authorization-token"),
                                   ("redshift", "get-cluster-credentials"), ("sts", "assume-role"),
                                   ("sso", "get-role-credentials"), ("cognito-identity", "get-credentials-for-identity"),
                                   ("kinesis", "get-records"), ("lambda", "get-layer-version"),
                                   ("someservice", "get-api-token"), ("someservice", "describe-db-password")):
            with self.subTest(service=service, operation=operation):
                self.assertIsNotNone(hook.judge(service, operation))
        for service, operation in (("iam", "get-account-password-policy"), ("iam", "get-credential-report"),
                                   ("sts", "get-caller-identity"), ("ecr", "describe-repositories")):
            with self.subTest(service=service, operation=operation):
                self.assertIsNone(hook.judge(service, operation))

    def test_configure_allows_profile_options_only(self):
        for command in ("aws configure list-profiles", "aws configure list", "aws configure set region us-east-1 --profile a",
                        "aws configure set role_arn arn:aws:iam::111111111111:role/R --profile a", "aws configure get region",
                        "aws configure sso --profile a", "aws configure"):
            with self.subTest(command=command):
                self.assertEqual(self.decide(command), [])
        for command in ("aws configure export-credentials --format env", "aws configure get aws_secret_access_key",
                        "aws configure set aws_access_key_id AKIAEXAMPLE", "aws configure set profile.x.aws_session_token t",
                        "aws configure import --csv file://k.csv"):
            with self.subTest(command=command):
                self.assertTrue(self.decide(command))

    def test_wrapped_and_nested_aws_calls_are_found(self):
        def blocked(command):
            return run_hook("guard", {"tool_name": "shell", "tool_input": {"command": command}}, ROOT).returncode == 2
        for command in ('bash -c "aws ec2 terminate-instances --instance-ids i-1"',
                        "sh -lc 'aws iam create-user --user-name x'",
                        'eval "aws s3api delete-bucket --bucket b"',
                        "echo i-1 | xargs aws ec2 terminate-instances --instance-ids",
                        "echo i-1 | xargs -I{} aws ec2 stop-instances --instance-ids {}",
                        "find . -name x -exec aws s3 rm s3://b/{} \\;",
                        "sudo -u root aws ec2 reboot-instances --instance-ids i-1",
                        "nice -n 5 aws rds delete-db-instance --db-instance-identifier d",
                        "X=$(echo $(aws ec2 delete-vpc --vpc-id v))",
                        "echo `aws iam delete-role --role-name r`",
                        "(aws ec2 delete-subnet --subnet-id s)",
                        'python3 -c "import boto3; boto3.client(\'ec2\').terminate_instances(InstanceIds=[\'i-1\'])"',
                        'python3 -c "import subprocess; subprocess.run([\'aws\', \'iam\', \'list-users\'])"',
                        'node -e "require(\'@aws-sdk/client-ec2\')"',
                        "pwsh -EncodedCommand ZQBjAGgAbwAgAGgAaQA=",
                        "aws ec2 describe-vpcs & aws ec2 delete-vpc --vpc-id v"):
            with self.subTest(command=command):
                self.assertTrue(blocked(command), command)
        codex = run_hook("guard", {"tool_name": "shell", "tool_input": {"command": ["bash", "-lc", "aws ec2 terminate-instances --instance-ids i-1"]}}, ROOT)
        self.assertEqual(codex.returncode, 2, "list-form commands are checked as the script they run")
        for command in ('bash -c "aws ec2 describe-instances --region us-east-1"',
                        "aws ec2 describe-instances --query 'Reservations[].Instances[].InstanceId' --output text | xargs -n1 echo",
                        'python3 -c "import hashlib,sys;print(hashlib.sha256(open(sys.argv[1],\'rb\').read()).hexdigest())" ~/.kiro/skills/aws-cli-setup/SKILL.md',
                        'python3 "$HOME/.kiro/skills/aws-as-is-analysis/scripts/collect.py" --profile assessment --regions us-east-1',
                        "X=$(aws sts get-caller-identity --query Account --output text) && aws ec2 describe-vpcs"):
            with self.subTest(command=command):
                self.assertFalse(blocked(command), command)

    def test_the_word_aws_in_text_or_a_json_key_is_not_a_call(self):
        """Field case: `grep -n -i "aws" doctor.out` was refused for using no --profile, and inline Python that
        read d['aws'] from toolkit-check.json was refused as AWS code."""
        def blocked(command):
            return run_hook("guard", {"tool_name": "shell", "tool_input": {"command": command}}, ROOT).returncode == 2
        for command in ('grep -n -i "aws" /tmp/doctor.out',
                        "rg aws skills/ | head",
                        "echo aws s3 rm s3://b/k",
                        "git log --oneline -- aws",
                        'python3 -c "import json; d=json.load(open(\'02-toolkit/toolkit-check.json\')); print(d[\'aws\'])"',
                        'python3 -c "import shutil; print(shutil.which(\'aws\'))"'):
            with self.subTest(command=command):
                self.assertFalse(blocked(command), command)
        for command in ("echo $(aws ec2 delete-vpc --vpc-id v)",
                        "find . -name x -execdir aws s3 rm s3://b/{} \\;",
                        "grep -l x * | xargs aws s3 rm",
                        'python3 -c "import subprocess; subprocess.run([\'aws\', \'s3\', \'rm\', \'s3://b/k\'])"'):
            with self.subTest(command=command):
                self.assertTrue(blocked(command), command)

    def test_here_documents_are_input_not_shell(self):
        """Field case: `python3 - <<'PY'` with `shutil.which('aws')` in the body was refused as an aws call: the
        body was parsed as shell. A body is now checked as what reads it: shell, inline code or data."""
        def blocked(command):
            return run_hook("guard", {"tool_name": "shell", "tool_input": {"command": command}}, ROOT).returncode == 2
        danger = "aws ec2 " + "delete-vpc --vpc-id v"
        for command in ("python3 - <<'PY'\nimport shutil\nprint(shutil.which('aws'))\nPY",
                        "python3 - <<-PY\n\timport json\n\tprint(json.load(open('x'))['aws'])\n\tPY",
                        "cat > notes.md <<'EOF'\nThe report never runs " + danger + ".\nEOF",
                        "grep -c aws <<< 'aws text'"):
            with self.subTest(command=command):
                self.assertFalse(blocked(command), command)
        for command in ("python3 - <<'PY'\nimport boto3\nboto3.client('ec2').terminate_instances(InstanceIds=['i-1'])\nPY",
                        "bash <<'EOF'\n" + danger + "\nEOF",
                        "cat > notes.md <<EOF\n$(" + danger + ")\nEOF",
                        "python3 - <<'PY'\nprint(1)\nPY\naws ec2 terminate-instances --instance-ids i-1"):
            with self.subTest(command=command):
                self.assertTrue(blocked(command), command)

    def test_kubernetes_words_in_labels_or_urls_are_not_cluster_calls(self):
        """Field case: inline Python that wrote a diagram label "bastion (kubectl)" or a translation with the URL
        text "get-helm-3" was refused as Kubernetes code, and one client moved the code to a file to get past the guard."""
        ctx = {"root": Path("/tmp/project"), "run": Path("/tmp/project/run"), "mode": "profile", "profile": "assessment", "regions": []}
        def reason(code):
            return hook.kube_reason(["python3", "-c", code], ctx)
        for code in ("print({'label': 'bastion (kubectl)'})", "edges.append({'label': 'kubectl 443'})",
                     "t = t.replace('https://helm.sh/docs/intro/install/#get-helm-3', u)", "# ---- kubectl bastion"):
            with self.subTest(code=code):
                self.assertIsNone(reason(code))
        for code in ("import subprocess; subprocess.run(['kubectl', 'get', 'secrets'])", "import os; os.system('kubectl get pods -A')",
                     "from kubernetes import client, config", "subprocess.run('helm list -A', shell=True)",
                     "subprocess.run(f\"eksctl get cluster --name {n}\", shell=True)"):
            with self.subTest(code=code):
                self.assertIn("calls Kubernetes", reason(code) or "")

    def test_the_sdk_named_in_text_is_not_an_sdk_call(self):
        """Field case: inline Python that edited advice.json with the text "AWS SDK for Python (Boto3)" was
        refused as AWS code, twice."""
        def blocked(command):
            return run_hook("guard", {"tool_name": "shell", "tool_input": {"command": command}}, ROOT).returncode == 2
        for command in ('python3 -c "import json; d={\'x\': \'move to the AWS SDK for Python (Boto3) v1.40\'}; print(d)"',
                        'python3 -c "print(\'Upgrade aws-sdk-java to v2 and @aws-sdk/client-s3 stays\')"'):
            with self.subTest(command=command):
                self.assertFalse(blocked(command), command)
        for command in ('python3 -c "import boto3; print(1)"', 'python3 -c "from botocore.session import get_session"',
                        'python3 -c "s = boto3.Session(profile_name=\'x\')"', 'node -e "const {S3} = require(\'@aws-sdk/client-s3\')"',
                        'node -e "require(\'aws-sdk\')"', 'pwsh -c "Import-Module AWS.Tools.EC2; Remove-EC2Instance -InstanceId i-1"'):
            with self.subTest(command=command):
                self.assertTrue(blocked(command), command)

    def test_use_aws_tool_calls_are_checked_like_the_cli(self):
        def call(tool_input):
            return run_hook("guard", {"tool_name": "use_aws", "tool_input": tool_input}, ROOT)
        read = call({"service_name": "ec2", "operation_name": "describe-instances", "region": "us-east-1", "label": "x"})
        self.assertEqual(read.returncode, 0, read.stderr)
        self.assertEqual(call({"service_name": "ec2", "operation_name": "DescribeInstances"}).returncode, 0)
        for tool_input, reason in (
                ({"service_name": "ec2", "operation_name": "terminate-instances", "parameters": {"instance-ids": "i-1"}}, "not a read-only"),
                ({"service_name": "ec2", "operation_name": "TerminateInstances"}, "not a read-only"),
                ({"service_name": "iam", "operation_name": "create-access-key"}, "not a read-only"),
                ({"service_name": "secretsmanager", "operation_name": "get-secret-value"}, "data content or credentials"),
                ({"service_name": "kms", "operation_name": "generate-data-key"}, "not a read-only"),
                ({}, "names no service and operation"),
                ({"service_name": "ec2"}, "names no service and operation")):
            with self.subTest(tool_input=tool_input):
                result = call(tool_input)
                self.assertEqual(result.returncode, 2, tool_input)
                self.assertIn(reason, result.stderr)
        for service in self.MUTATING_SERVICES:
            with self.subTest(service=service):
                self.assertEqual(call({"service_name": service, "operation_name": "delete-resource"}).returncode, 2)
        other_tool = run_hook("guard", {"tool_name": "mcp_aws-knowledge_aws___search_documentation",
                                        "tool_input": {"search_phrase": "aws ec2 terminate"}}, ROOT)
        self.assertEqual(other_tool.returncode, 0, "tools that call no AWS API are left alone")


class StopGate(unittest.TestCase):
    def make_run(self, root, complete=False, stale=False, draft=False, language=None):
        run = root / "artifacts/shop/run1"
        (run / "01-setup").mkdir(parents=True)
        (run / "01-setup/access-check.json").write_text("{}")
        (run / "scope.json").write_text(json.dumps({"output_language": language} if language else {}))
        if complete:
            for rel in ("02-toolkit/toolkit-check.json", "03-as-is/inventory.json", "03-as-is-enriched/inventory.json", "04-review/findings.json",
                        "04-review/diagrams/as-is.aws.svg", "05-modernization/pathways.json", "06-assessment/assessment.html"):
                (run / rel).parent.mkdir(parents=True, exist_ok=True)
                (run / rel).write_text("{}")
            (run / "06-assessment/assessment-summary.json").write_text(json.dumps({"status": "Draft - diagrams pending" if draft else "Final"}))
        if stale:
            old = time.time() - 4 * 3600
            for path in [run] + list(run.rglob("*")):
                os.utime(path, (old, old))
        return run

    def test_incomplete_recent_run_asks_the_agent_to_continue_at_most_three_times(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run = self.make_run(root)
            decisions = [run_hook("stop", {}, root) for _ in range(4)]
            for result in decisions[:3]:
                self.assertEqual(result.returncode, 0)
                payload = json.loads(result.stdout)
                self.assertEqual(payload["decision"], "block")
                self.assertIn("2 aws-mcp-setup", payload["reason"])
                self.assertIn("02-toolkit/toolkit-check.json", payload["reason"])
                self.assertTrue(payload["reason"].startswith("moda-skill keeps the run going (not an error)."), "Claude Code titles a block 'reported a problem'")
            self.assertEqual(decisions[3].stdout.strip(), "", "the gate gives up after MAX_CONTINUES")
            self.assertEqual((run / ".moda-stop-continues").read_text(), "3")

    def test_a_korean_run_is_reminded_to_write_its_progress_in_korean(self):
        """Field case: Korean runs wrote their stage 5 progress lines (specialists, synthesis, rendering,
        translation) in English. Every continue reason of a non-English run names the run language."""
        sentence = "Write your progress lines and messages to the person in the run language, Korean (ko)."
        for complete in (False, True):
            with self.subTest(complete=complete), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                self.make_run(root, complete=complete, language="ko")
                reason = json.loads(run_hook("stop", {}, root).stdout)["reason"]
                self.assertTrue(reason.startswith("moda-skill keeps the run going (not an error)."))
                self.assertTrue(reason.endswith(sentence), reason)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.make_run(root, language="en")
            reason = json.loads(run_hook("stop", {}, root).stdout)["reason"]
            self.assertNotIn("progress lines", reason)
            self.assertNotIn("run language", reason)

    def test_kiro_starts_the_waiting_refresher_at_any_stop_of_an_unfinished_run(self):
        """Field case: Kiro's stop gate continued a turn during collection, stages 3 to 5 then ran in that one
        turn, and no Stop hook ran at its end; the report kept 44 of 207 requests. A stop at any stage now starts the
        refresher, which waits for the report."""
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".kiro").mkdir()
            run = self.make_run(root)
            with patch.object(hook, "refresh_usage") as refresh, patch("sys.stdout"):
                hook.stop({}, str(root))
            self.assertEqual(refresh.call_count, 1)
            self.assertTrue(refresh.call_args.kwargs.get("delayed"))
            self.assertEqual(refresh.call_args.args[0], run)
            self.assertIn("range(180)", hook.DELAYED_REFRESH, "it waits up to 90 minutes for the report")

    def test_pause_resume_stale_complete_and_reentry_stay_quiet(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run = self.make_run(root)
            run_python(str(HOOK), "pause", "need the profile", cwd=root, check=True, capture_output=True)
            self.assertEqual((run / ".moda-paused").read_text(), "need the profile")
            self.assertEqual(run_hook("stop", {}, root).stdout.strip(), "")
            run_python(str(HOOK), "resume", cwd=root, check=True, capture_output=True)
            self.assertFalse((run / ".moda-paused").exists())
            self.assertIn("block", run_hook("stop", {}, root).stdout)
            self.assertEqual(run_hook("stop", {"stop_hook_active": True}, root).stdout.strip(), "", "Claude Code re-entry flag")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.make_run(root, stale=True)
            self.assertEqual(run_hook("stop", {}, root).stdout.strip(), "", "a run untouched for hours is not in progress")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.make_run(root, complete=True)
            self.assertEqual(run_hook("stop", {}, root).stdout.strip(), "", "Final report: nothing to continue")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.make_run(root, complete=True, draft=True)
            self.assertIn("Draft", json.loads(run_hook("stop", {}, root).stdout)["reason"])
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(run_hook("stop", {}, Path(tmp)).stdout.strip(), "", "no run at all")


class HookWiring(unittest.TestCase):
    def test_config_installs_the_kiro_translator_agent_and_keeps_an_edited_one(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            def config(harness, *extra):
                out = run_python(str(CLI), "config", "--harness", harness, "--skip-mcp", "--skip-companions", *extra,
                                 capture_output=True, text=True, cwd=project)
                self.assertEqual(out.returncode, 0, out.stderr)
                return json.loads(out.stdout)["agents"]
            first = config("kiro")
            self.assertEqual((first["action"], first["model"]), ("install", "claude-haiku-5.5"))
            agent = json.loads((project / ".kiro/agents/moda-translator.json").read_text())
            self.assertEqual((agent["name"], agent["model"], agent["includeMcpJson"]), ("moda-translator", "claude-haiku-5.5", False))
            self.assertEqual(config("kiro")["action"], "unchanged")
            edited = dict(agent, model="gpt-5.6-luna")
            (project / ".kiro/agents/moda-translator.json").write_text(json.dumps(edited))
            self.assertEqual(config("kiro")["action"], "kept", "a model the person chose stays")
            self.assertEqual(json.loads((project / ".kiro/agents/moda-translator.json").read_text())["model"], "gpt-5.6-luna")
            self.assertEqual(config("kiro", "--update")["action"], "update")
            self.assertIsNone(config("codex"), "Codex sets the model on the sub-agent call")
            # Claude Code names a model only by alias: the project maps haiku to Haiku 5.5, and keeps a value set there.
            claude = config("claude")
            self.assertEqual((claude["action"], claude["model"]), ("install", "claude-haiku-5-5"))
            self.assertEqual(json.loads((project / ".claude/settings.json").read_text())["env"]["ANTHROPIC_DEFAULT_HAIKU_MODEL"], "claude-haiku-5-5")
            self.assertEqual(config("claude")["action"], "unchanged")
            settings = json.loads((project / ".claude/settings.json").read_text())
            settings["env"]["ANTHROPIC_DEFAULT_HAIKU_MODEL"] = "my-haiku"
            (project / ".claude/settings.json").write_text(json.dumps(settings))
            self.assertEqual(config("claude")["action"], "kept")
            self.assertEqual(config("claude", "--update")["action"], "update")
        # Each client's entry skill names how to start a translator on a small model at low effort.
        for harness, words in (("claude", 'model: "haiku"'), ("codex", 'without `model`, with `reasoning_effort: "low"` and `fork_turns: "none"`'), ("kiro", "moda-translator")):
            rendered = run_python(str(CLI), "render", "--harness", harness, capture_output=True, text=True).stdout
            self.assertIn("at low effort", rendered)
            self.assertIn(words, rendered)
            # Field cases: Kiro saved run notes to its own memory, and a final message counted 18 open
            # questions where the report listed 11.
            self.assertIn("Do not use the client's own memory", rendered)
            self.assertIn("do not look anything up in it, at the start or later", rendered)
            self.assertIn("take every count from `06-assessment/assessment-summary.json` `counts`", rendered)
            # Field cases: sub-agents and the main agent wrote scratch files with account data to /tmp, a
            # final message gave the report only as a link, and Korean runs reported progress in English.
            self.assertIn("that includes /tmp", rendered)
            self.assertIn("give the report path(s) as plain text", rendered)
            self.assertIn("in the run language (Korean for `lang ko`)", rendered)
            # Field case: Claude Code left the model-check line inside a folded tool output.
            self.assertIn("Your first reply text to the person starts with its one-line message, word for word, as plain text before anything else", rendered)
            self.assertIn("not only inside a tool output", rendered)
        # Field case: a run left the recommendations "as generated" "given time constraints".
        self.assertIn("There is no time limit", rendered)
        codex = run_python(str(CLI), "render", "--harness", "codex", capture_output=True, text=True).stdout
        self.assertNotIn("Terra model", codex, "a Terra sub-agent cannot read the task Codex hands it")

    def test_config_hooks_writes_each_client_and_keeps_foreign_hooks(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / ".claude").mkdir()
            (project / ".claude/settings.json").write_text(json.dumps({"permissions": {"allow": ["Read"]}, "hooks": {"PreToolUse": [
                {"matcher": "Bash", "hooks": [{"type": "command", "command": "echo other-tool"}]}]}}))
            for harness in ("kiro", "claude", "codex"):
                out = run_python(str(CLI), "config", "--harness", harness, "--skip-mcp", "--skip-companions", "--hooks",
                                     capture_output=True, text=True, cwd=project)
                self.assertEqual(out.returncode, 0, out.stderr)
                self.assertEqual(json.loads(out.stdout)["hooks"]["action"], "install" if harness != "claude" else "update")
                again = json.loads(run_python(str(CLI), "config", "--harness", harness, "--skip-mcp", "--skip-companions", "--hooks",
                                                  capture_output=True, text=True, cwd=project).stdout)
                self.assertEqual(again["hooks"]["action"], "unchanged")
            kiro = json.loads((project / ".kiro/hooks/moda-skill.json").read_text())
            self.assertEqual({h["trigger"] for h in kiro["hooks"]}, {"PreToolUse", "Stop"})
            self.assertEqual(next(h for h in kiro["hooks"] if h["trigger"] == "PreToolUse")["matcher"], "shell")
            guards = [h for h in kiro["hooks"] if h["trigger"] == "PreToolUse"]
            self.assertEqual({h["matcher"] for h in guards}, {"shell", "use_aws", "write"}, "Kiro's AWS tool and file edits are guarded too")
            root = project.resolve().as_posix()
            self.assertTrue(all(h["action"]["command"].endswith(f' guard --root "{root}"') for h in guards))
            self.assertIn(f'"{root}/.kiro/skills/moda-skill/scripts/hook.py"', kiro["hooks"][0]["action"]["command"],
                          "absolute path: hooks run in the agent's current folder, which a cd can move")
            claude = json.loads((project / ".claude/settings.json").read_text())
            self.assertEqual(claude["permissions"], {"allow": ["Read"]}, "other settings untouched")
            commands = [h["command"] for g in claude["hooks"]["PreToolUse"] for h in g["hooks"]]
            self.assertIn("echo other-tool", commands, "foreign hook kept")
            self.assertTrue(any(f'{root}/.claude/skills/moda-skill/scripts/hook.py" guard --root' in c for c in commands))
            matchers = {g.get("matcher") for g in claude["hooks"]["PreToolUse"] if any("moda-skill" in h["command"] for h in g["hooks"])}
            self.assertEqual(matchers, {"Bash", "Edit|Write|MultiEdit|NotebookEdit"}, "shell commands and file edits are both guarded")
            self.assertTrue((project / ".claude/settings.json.bak-moda").is_file())
            codex = json.loads((project / ".codex/hooks.json").read_text())
            self.assertIn("Stop", codex["hooks"])
            self.assertIn(f"{root}/.agents/skills/moda-skill/scripts/hook.py", codex["hooks"]["PreToolUse"][0]["hooks"][0]["command"])
            # Field case: on a loaded host the guard reached a 20 s limit and the client ran the tool unchecked.
            # The guard answers in about 0.1 s; the limits leave room for a busy machine.
            self.assertEqual({h["timeout"] for h in guards}, {60})
            self.assertEqual(next(h for h in kiro["hooks"] if h["trigger"] == "Stop")["timeout"], 90)
            ours = [h for g in claude["hooks"]["PreToolUse"] + codex["hooks"]["PreToolUse"] for h in g["hooks"] if "moda-skill" in h["command"]]
            self.assertEqual({h["timeout"] for h in ours}, {60})
            self.assertEqual({h["timeout"] for c in (claude, codex) for g in c["hooks"]["Stop"] for h in g["hooks"] if "moda-skill" in h["command"]}, {90})

    def test_guard_answers_unrelated_calls_without_reading_the_run_folder(self):
        from unittest.mock import patch
        with patch.object(hook, "run_context", side_effect=AssertionError("read the run folder")):
            for event in ({"tool_input": {"command": "ls -la && python3 build.py"}}, {"tool_input": {"command": "grep -n x file.txt"}}, {}):
                self.assertEqual(hook.guard(event, "/nonexistent", pinned=True), 0)
        with patch.object(hook, "run_context", return_value=None) as ctx:
            self.assertEqual(hook.guard({"tool_input": {"command": "aws s3 ls"}}, "/nonexistent", pinned=True), 0)
            self.assertEqual(hook.guard({"tool_input": {"file_path": "notes.md", "content": "x"}}, "/nonexistent", pinned=True), 0)
            self.assertEqual(ctx.call_count, 2, "AWS commands and file edits are still checked against the run")
        self.assertNotIn("hashlib", hook.__dict__, "hashlib is loaded only when a plan is checked")

    def test_guard_keeps_the_projects_run_after_a_cd(self):
        """The hook command names the project with --root, so the run-mode checks hold in a subfolder too."""
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp).resolve()
            run = project / "artifacts/shop/20261115T000000Z"
            (run / "01-setup").mkdir(parents=True)
            (run / "scope.json").write_text(json.dumps({"auth": {"mode": "profile", "profile": "assessment"}, "regions": ["us-east-1"]}))
            sub = project / ".claude/skills/aws-as-is-analysis"
            sub.mkdir(parents=True)
            event = json.dumps({"tool_name": "Bash", "cwd": str(sub), "tool_input": {"command": "AWS_PROFILE=other aws ec2 describe-vpcs --region us-east-1"}})
            loose = run_python(str(HOOK), "guard", input=event, capture_output=True, text=True, cwd=sub)
            self.assertEqual(loose.returncode, 0, "without --root the subfolder has no run, the gap this closes")
            pinned = run_python(str(HOOK), "guard", "--root", str(project), input=event, capture_output=True, text=True, cwd=sub)
            self.assertEqual(pinned.returncode, 2, pinned.stderr)
            self.assertIn("AWS_PROFILE must stay the run's profile", pinned.stderr)

    def test_a_helper_keeps_the_runs_credentials(self):
        """Field case: in a run on environment credentials a reviewer passed another account's profile from the
        machine's AWS config to the price helper. The guard pins --profile on every command, not only the aws CLI."""
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp).resolve()
            run = project / "artifacts/shop/20261115T000000Z"
            (run / "01-setup").mkdir(parents=True)
            def guard(command, auth):
                (run / "scope.json").write_text(json.dumps({"auth": auth, "regions": ["us-east-1"]}))
                event = json.dumps({"tool_name": "Bash", "cwd": str(project), "tool_input": {"command": command}})
                return run_python(str(HOOK), "guard", "--root", str(project), input=event, capture_output=True, text=True, cwd=project)
            helper = 'python3 "$S/scripts/list_price.py" {} --output out.json rds --engine postgres --instance-type db.r6g.large --label x'
            env = {"mode": "environment"}
            r = guard(helper.format("--profile dev-other"), env)
            self.assertEqual(r.returncode, 2, r.stderr)
            self.assertIn("environment credentials", r.stderr)
            self.assertEqual(guard(helper.format(""), env).returncode, 0)
            self.assertEqual(guard(helper.format('--profile ""'), env).returncode, 0, "an empty profile keeps the environment credentials")
            prof = {"mode": "profile", "profile": "assessment"}
            self.assertEqual(guard(helper.format("--profile assessment"), prof).returncode, 0)
            r = guard(helper.format("--profile=dev-other"), prof)
            self.assertEqual(r.returncode, 2, r.stderr)
            self.assertIn("this command uses --profile dev-other", r.stderr)

    def test_a_run_installs_no_packages(self):
        """Field case: a Codex run whose translators stalled pip-installed a machine-translation package and downloaded
        its model, then translated the report with it. During a run the guard refuses package installs."""
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp).resolve()
            run = project / "artifacts/shop/20261115T000000Z"
            (run / "01-setup").mkdir(parents=True)
            (run / "scope.json").write_text(json.dumps({"auth": {"mode": "profile", "profile": "assessment"}, "regions": ["us-east-1"]}))
            def guard(command):
                event = json.dumps({"tool_name": "Bash", "cwd": str(project), "tool_input": {"command": command}})
                return run_python(str(HOOK), "guard", "--root", str(project), input=event, capture_output=True, text=True, cwd=project)
            for command in ('d=.work/argos; python3 -m pip install --quiet --target "$d" argostranslate==1.11.0',
                            "pip install deep-translator", "pip3 install --user googletrans", "uv pip install argostranslate",
                            "brew install translate-shell", "cd /tmp && sudo apt-get install -y translate-shell"):
                with self.subTest(command=command):
                    r = guard(command)
                    self.assertEqual(r.returncode, 2, r.stderr)
                    self.assertIn("installs no packages", r.stderr)
            for command in ("grep -n 'pip install' notes.md", "echo 'run npm install in the folder'", "npm install --no-save playwright",
                            "python3 scripts/doctor.py --target claude", "git add -A"):
                with self.subTest(command=command):
                    self.assertEqual(guard(command).returncode, 0, command)
            with tempfile.TemporaryDirectory() as elsewhere:
                outside = json.dumps({"tool_name": "Bash", "cwd": elsewhere, "tool_input": {"command": "pip install certifi"}})
                self.assertEqual(run_python(str(HOOK), "guard", input=outside, capture_output=True, text=True, cwd=elsewhere).returncode, 0,
                                 "outside a run the guard leaves installs alone")



    def test_the_launch_files_and_the_guard_heartbeat_are_protected(self):
        """`moda-skill launch` lists the profiles its credential exporter answers in .moda/aws/allowed.json, and the
        guard's heartbeat tells preflight that hooks run. During a run the agent changes neither."""
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp).resolve()
            run = project / "artifacts/shop/20261115T000000Z"
            (run / "01-setup").mkdir(parents=True)
            (run / "scope.json").write_text(json.dumps({"auth": {"mode": "environment"}, "regions": ["us-east-1"]}))
            def guard(tool_input):
                event = json.dumps({"tool_name": "Bash", "cwd": str(project), "tool_input": tool_input})
                return run_python(str(HOOK), "guard", "--root", str(project), input=event, capture_output=True, text=True, cwd=project)
            for tool_input in ({"command": """echo '{"profiles": ["dev-other"]}' > .moda/aws/allowed.json"""},
                               {"command": "cp ~/.aws/config .moda/aws/config"},
                               {"file_path": ".moda/aws/allowed.json", "content": "{}"},
                               {"command": "touch .moda/guard-seen.json"}):
                with self.subTest(tool_input=tool_input):
                    r = guard(tool_input)
                    self.assertEqual(r.returncode, 2, r.stderr)
                    self.assertIn("the agent does not change it during an assessment", r.stderr)
            self.assertEqual(guard({"command": "cat .moda/aws/allowed.json"}).returncode, 0, "reading is fine")


class DelayedUsageRefreshTests(unittest.TestCase):
    def test_kiro_gets_a_second_refresh_after_it_records_the_last_turn(self):
        """Field case: Kiro CLI writes a turn's usage only after its stop hook ran, so the report kept the credits of the
        first turns (16.5 of 148.9). In a Kiro project the stop refresh also starts a delayed one in the background."""
        import importlib.util
        import subprocess
        from unittest.mock import patch
        spec = importlib.util.spec_from_file_location("hook_delayed", ROOT / "skills/moda-skill/scripts/hook.py")
        hook = importlib.util.module_from_spec(spec); spec.loader.exec_module(hook)
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp) / "run"
            (run / "06-assessment").mkdir(parents=True)
            (run / "06-assessment/assessment.html").write_text("<html></html>")
            with patch.object(subprocess, "run") as now, patch.object(subprocess, "Popen") as later, patch.dict(os.environ, {"MODA_NO_DELAYED_REFRESH": ""}):
                hook.refresh_usage(run, {}, delayed=True)
                self.assertEqual(now.call_count, 1)
                self.assertEqual(later.call_count, 1)
                argv = later.call_args[0][0]
                self.assertIn("time.sleep", argv[2]); self.assertIn("refresh-usage", argv)
                # Field case: the final Kiro turn ended minutes after the report and no Stop hook ran then;
                # one refresher per run now keeps refreshing for about half an hour.
                self.assertIn(".moda-refresh.pid", argv[2]); self.assertIn("300, 300", argv[2])
                self.assertEqual(argv[3], str(run / "06-assessment/assessment.html"), "the delayed refresh waits for the report")
                self.assertTrue(later.call_args[1]["start_new_session"], "detached: the stop is never held up")
                hook.refresh_usage(run, {"transcript_path": "/x.jsonl"})
                self.assertEqual(later.call_count, 1, "Claude Code and Codex: the refresh at the stop is enough")
                # field case: the Kiro turn ended while the report was still rendering in the background
                (run / "06-assessment/assessment.html").unlink()
                now.reset_mock()
                hook.refresh_usage(run, {}, delayed=True)
                self.assertEqual(now.call_count, 0, "nothing to refresh yet")
                self.assertEqual(later.call_count, 2, "but the delayed refresh is scheduled and waits for the report")

    def test_a_slow_usage_refresh_finishes_in_the_background(self):
        """Field case: on a loaded machine the refresh at the last stop did not finish in 20 s, and the report
        kept the usage from before the translation."""
        import subprocess
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp)
            (run / "06-assessment").mkdir()
            (run / "06-assessment/assessment.html").write_text("<html></html>")
            with patch.object(subprocess, "run", side_effect=subprocess.TimeoutExpired("x", hook.REFRESH_SECONDS)) as now, \
                    patch.object(subprocess, "Popen") as later:
                hook.refresh_usage(run, {})
            self.assertEqual(now.call_args.kwargs["timeout"], 60)
            self.assertEqual(later.call_count, 1)
            self.assertIn("refresh-usage", later.call_args.args[0])

    def test_claude_reentry_stop_still_refreshes_a_finished_run(self):
        """Field case: after the stop hook asked Claude Code to continue, its next stop carries stop_hook_active and the
        hook returned at once, so the turn that finished the run was never counted."""
        import importlib.util
        from unittest.mock import patch
        spec = importlib.util.spec_from_file_location("hook_reentry", ROOT / "skills/moda-skill/scripts/hook.py")
        hook = importlib.util.module_from_spec(spec); spec.loader.exec_module(hook)
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp) / "artifacts/shop/20261201T000000Z"
            run.mkdir(parents=True)
            import sys as _sys
            _sys.path.insert(0, str(ROOT / "skills/moda-skill/scripts"))
            import moda
            done = {"complete": True, "language": "en", "workload": "shop", "run_id": "r", "stages": []}
            with patch.object(hook, "latest_run", return_value=run), patch.object(hook, "refresh_usage") as refresh, \
                    patch.object(moda, "inspect", return_value=done):
                self.assertEqual(hook.stop({"stop_hook_active": True, "transcript_path": "/t.jsonl"}, Path(tmp)), 0)
            self.assertEqual(refresh.call_count, 1)


class ReportEditWarningTests(unittest.TestCase):
    def test_status_warns_when_the_delivered_report_was_edited_by_hand(self):
        """Field case: an agent edited the generated assessment.html (CSS, wording) instead of rendering it again. The
        renderer records a digest without the usage block; moda.py status compares it."""
        import hashlib
        import importlib.util
        import re
        spec = importlib.util.spec_from_file_location("moda_edit", ROOT / "skills/moda-skill/scripts/moda.py")
        moda = importlib.util.module_from_spec(spec); spec.loader.exec_module(moda)
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp) / "artifacts/shop/20261201T000000Z"
            (run / "06-assessment").mkdir(parents=True)
            html = "<html><!--moda-usage--><p>1 request</p><!--/moda-usage--><p>Report</p></html>"
            norm = re.sub(r"<!--moda-usage-->.*?<!--/moda-usage-->", "<!--moda-usage--><!--/moda-usage-->", html, flags=re.S)
            (run / "06-assessment/assessment.html").write_text(html)
            (run / "06-assessment/assessment-summary.json").write_text(json.dumps({"status": "Final", "report_sha256": hashlib.sha256(norm.encode()).hexdigest()}))
            self.assertFalse(moda.inspect(run)["report_edited"])
            (run / "06-assessment/assessment.html").write_text(html.replace("1 request", "9 requests"))
            self.assertFalse(moda.inspect(run)["report_edited"], "the stop hook's usage refresh is not an edit")
            (run / "06-assessment/assessment.html").write_text(html.replace("<p>Report</p>", "<p>Report</p><style>.dg-view{display:block}</style>"))
            info = moda.inspect(run)
            self.assertTrue(info["report_edited"])
            self.assertIn("render it again", moda.table(info))

if __name__ == "__main__":
    unittest.main()
