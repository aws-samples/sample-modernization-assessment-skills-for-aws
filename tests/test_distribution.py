"""Distribution: release packaging, install.sh, the moda-skill CLI and the rendered entry skill. No network, no AWS."""
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
import unittest
from harness import run_python, run_sh, run_pwsh

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "scripts/moda_skill_cli.py"
PACKAGE = ROOT / "scripts/package_release.py"
INSTALL = ROOT / "scripts/install.sh"


def load(name, relative):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


cli = load("moda_skill_cli", "scripts/moda_skill_cli.py")


class EntrySkillRendering(unittest.TestCase):
    def test_each_harness_gets_its_invoke_prefix_and_paths(self):
        for harness, invoke, skills_dir in (("kiro", "/", ".kiro/skills"), ("claude", "/", ".claude/skills"), ("codex", "$", ".agents/skills")):
            text = cli.render_entry(harness, "project")
            self.assertNotIn("{{", text, harness)
            self.assertIn(f"{invoke}moda-skill start [opts]", text)
            self.assertIn(f'"{skills_dir}/moda-skill/scripts/moda.py" version', text)
            self.assertIn(f"--targets {harness}", text)
        user = cli.render_entry("kiro", "user")
        self.assertIn("~/.kiro/skills/moda-skill", user)

    def test_codex_sub_agents_start_without_the_parent_conversation(self):
        """Field case: Codex sub-agents forked the whole parent conversation (fork_turns defaults to all), so every
        specialist and translator request carried 150,000 to 215,000 tokens of it: half of the run's input."""
        codex = cli.render_entry("codex", "project")
        self.assertEqual(codex.count('fork_turns: "none"'), 3, "the specialists, the ARA repositories and the translators")
        for harness in ("claude", "kiro"):
            self.assertNotIn("fork_turns", cli.render_entry(harness, "project"))
        for rel in ("skills/aws-modernization-pathway/references/specialists.md", "skills/aws-mcp-setup/references/output-language.md"):
            self.assertIn('fork_turns: "none"', (ROOT / rel).read_text(encoding="utf-8"), rel)

    def test_frontmatter_is_valid_for_each_client(self):
        for harness in cli.HARNESSES:
            text = cli.render_entry(harness, "project")
            header = re.match(r"^---\n(.*?)\n---\n", text, re.S).group(1)
            self.assertIn("name: moda-skill", header)
            description = re.search(r'^description: (.+)$', header, re.M).group(1)
            self.assertTrue(description.startswith('"') and description.endswith('"'),
                            "Kiro drops a skill whose unquoted description contains ': '")
            self.assertLessEqual(len(description), 1024)
            if harness == "claude":
                self.assertIn("user-invocable: true", header)
                self.assertIn("argument-hint:", header)
            else:
                self.assertNotIn("user-invocable", header)
        self.assertIn("$ARGUMENTS", cli.render_entry("kiro", "project"))
        self.assertNotIn("$ARGUMENTS", cli.render_entry("codex", "project"), "Codex has no placeholder substitution")

    def test_template_and_agents_metadata_exist(self):
        self.assertTrue((ROOT / "skills/moda-skill/SKILL.template.md").is_file())
        self.assertIn("unrendered", (ROOT / "skills/moda-skill/SKILL.md").read_text(), "source SKILL.md is a stand-in; config renders the real one")
        self.assertIn("$moda-skill", (ROOT / "skills/moda-skill/agents/openai.yaml").read_text())


class PackageInstallConfig(unittest.TestCase):
    def run_cli(self, home, *args, cwd=None):
        env = dict(os.environ, HOME=str(home), XDG_DATA_HOME=str(home / ".local/share"))
        return run_python(str(CLI), *args, capture_output=True, text=True, env=env, cwd=cwd or home)

    def test_release_install_config_doctor_in_clean_home(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            dist, home, project = tmp / "dist", tmp / "home", tmp / "project"
            home.mkdir(); project.mkdir()
            built = json.loads(run_python(str(PACKAGE), "--output", str(dist), capture_output=True, text=True, check=True).stdout)
            self.assertEqual(built["version"], (ROOT / "VERSION").read_text().strip())
            for name in ("SHA256SUMS", "VERSION", "install.sh", "install.ps1", f"moda-skill-{built['version']}.zip"):
                self.assertTrue((dist / name).is_file(), name)
            env = dict(os.environ, HOME=str(home), XDG_DATA_HOME=str(home / ".local/share"))
            env.pop("MODA_SKILL_INSTALL_ROOT", None); env.pop("MODA_SKILL_BIN_DIR", None)
            run = run_sh(str(INSTALL), "--from", str(dist / f"moda-skill-{built['version']}.zip"), capture_output=True, text=True, env=env)
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertIn("Checksum verified", run.stderr)
            launcher = home / ".local/bin/moda-skill"
            self.assertTrue(launcher.is_file() and os.access(launcher, os.X_OK))
            self.assertEqual((home / ".local/share/moda-skill/current").read_text().strip(), built["version"])
            version = run_sh(launcher, "version", capture_output=True, text=True, env=env)
            self.assertEqual(version.stdout.strip(), f"moda-skill {built['version']}")
            # Tampered zip is refused.
            bad = dist / "tampered"; bad.mkdir()
            shutil.copy2(dist / "SHA256SUMS", bad / "SHA256SUMS")
            (bad / f"moda-skill-{built['version']}.zip").write_bytes((dist / f"moda-skill-{built['version']}.zip").read_bytes() + b"x")
            refused = run_sh(str(INSTALL), "--from", str(bad / f"moda-skill-{built['version']}.zip"), capture_output=True, text=True, env=env)
            self.assertNotEqual(refused.returncode, 0)
            self.assertIn("checksum mismatch", refused.stderr)
            # Configure every harness in a project from the installed launcher.
            for harness, skills_dir, mcp in (("kiro", ".kiro/skills", ".kiro/settings/mcp.json"), ("claude", ".claude/skills", ".mcp.json"), ("codex", ".agents/skills", ".codex/config.toml")):
                out = run_sh(launcher, "config", "--harness", harness, "--skip-companions", capture_output=True, text=True, env=env, cwd=project)
                self.assertEqual(out.returncode, 0, out.stderr)
                result = json.loads(out.stdout)
                self.assertEqual({a["action"] for a in result["actions"]}, {"install", "merge-mcp"})
                if harness == "kiro":
                    # Doctor checks only the clients configured here, not all three.
                    only = run_sh(launcher, "doctor", "--no-probe", capture_output=True, text=True, env=env, cwd=project)
                    self.assertEqual(list(json.loads(only.stdout.strip().splitlines()[-1])["entry_skill_installed"]), ["kiro"])
                    self.assertNotIn("claude", json.loads(only.stdout.strip().splitlines()[0])["next_actions"].__str__())
                for name in cli.STAGE_SKILLS + ("moda-skill",):
                    self.assertTrue((project / skills_dir / name / "SKILL.md").is_file(), f"{harness}:{name}")
                stamp = json.loads((project / skills_dir / "moda-skill/.moda-install.json").read_text())
                self.assertEqual(stamp["version"], built["version"])
                self.assertIn("knowledge-mcp.global.api.aws", (project / mcp).read_text())
                # The read-only guard and the stop gate are registered by default (--no-hooks leaves them out).
                self.assertIn(result["hooks"]["action"], {"install", "update"}, harness)
                self.assertIn("moda-skill/scripts/hook.py", Path(result["hooks"]["path"]).read_text())
            again = json.loads(run_sh(launcher, "config", "--harness", "kiro", "--skip-companions", capture_output=True, text=True, env=env, cwd=project).stdout)
            self.assertTrue(all(a["action"] == "unchanged" for a in again["actions"]), "second config is idempotent")
            doctor = run_sh(launcher, "doctor", "--no-probe", capture_output=True, text=True, env=env, cwd=project)
            last = json.loads(doctor.stdout.strip().splitlines()[-1])
            self.assertEqual(last["entry_skill_installed"], {"claude": True, "codex": True, "kiro": True})
            first = json.loads(doctor.stdout.strip().splitlines()[0])
            self.assertFalse(any("core skills missing" in a for a in first["next_actions"]))
            # Version management.
            listing = run_sh(launcher, "list", capture_output=True, text=True, env=env)
            self.assertIn(f"* {built['version']}", listing.stdout)
            rollback = run_sh(launcher, "rollback", capture_output=True, text=True, env=env)
            self.assertEqual(rollback.returncode, 1)
            self.assertIn("no earlier version", rollback.stderr)
            # Preflight: a configured project has all five stage skills; a bootstrap-only folder (zip or clone) does not.
            moda_py = project / ".kiro/skills/moda-skill/scripts/moda.py"
            # Without a guard heartbeat (the hook did not run for the preflight command) a run does not start ...
            pre = run_python(str(moda_py), "preflight", "--client", "kiro", capture_output=True, text=True, cwd=project)
            self.assertEqual(pre.returncode, 5, pre.stdout)
            self.assertIn("the read-only guard did not run", pre.stdout)
            self.assertIn("trust the workspace", pre.stdout)
            # ... unless the person gives a reason, which is recorded ...
            pre = run_python(str(moda_py), "preflight", "--client", "kiro", "--allow-no-guard", "hooks are disabled by policy here",
                             capture_output=True, text=True, cwd=project)
            self.assertEqual(pre.returncode, 0, pre.stdout)
            self.assertIn("NOT running", pre.stdout)
            self.assertEqual(json.loads((project / ".moda/no-guard.json").read_text())["reason"], "hooks are disabled by policy here")
            # ... and the guard hook running for the preflight command itself is the heartbeat.
            hook_py = project / ".kiro/skills/moda-skill/scripts/hook.py"
            event = json.dumps({"tool_name": "shell", "cwd": str(project), "tool_input": {"command": f'python3 "{moda_py}" preflight --client kiro'}})
            self.assertEqual(run_python(str(hook_py), "guard", "--root", str(project), input=event, capture_output=True, text=True).returncode, 0)
            pre = run_python(str(moda_py), "preflight", "--client", "kiro", capture_output=True, text=True, cwd=project)
            self.assertEqual(pre.returncode, 0, pre.stdout)
            self.assertIn("all five stage skills", pre.stdout)
            self.assertIn("the read-only guard is running", pre.stdout)
            bootstrap = Path(tmp) / "bootstrap-only/.kiro/skills"
            shutil.copytree(project / ".kiro/skills/moda-skill", bootstrap / "moda-skill")
            pre = run_python(str(bootstrap / "moda-skill/scripts/moda.py"), "preflight", "--client", "kiro", "--json", capture_output=True, text=True)
            self.assertEqual(pre.returncode, 4)
            missing = json.loads(pre.stdout)
            self.assertEqual(missing["missing"], ["aws-cli-setup", "aws-mcp-setup", "aws-as-is-analysis", "aws-architecture-review", "aws-modernization-pathway"])
            self.assertEqual(missing["fix"], "moda-skill config --harness kiro")
            self.assertIn("moda-skill config --harness kiro", missing["message"])
            # Status helper in the configured project.
            status = run_python(str(moda_py), "status", capture_output=True, text=True, cwd=project)
            self.assertIn("no run yet", status.stdout)
            run_dir = project / "artifacts/shop/2026-11-09T00-00-00Z"
            (run_dir / "01-setup").mkdir(parents=True)
            (run_dir / "01-setup/access-check.json").write_text("{}"); (run_dir / "scope.json").write_text("{}")
            status = json.loads(run_python(str(project / ".kiro/skills/moda-skill/scripts/moda.py"), "status", "--json", capture_output=True, text=True, cwd=project).stdout)
            self.assertEqual(status["latest"]["next_stage"], "2 aws-mcp-setup")
            self.assertEqual(status["latest"]["stages"][0]["state"], "done")
            # Uninstall needs --yes and then removes launcher and versions.
            self.assertEqual(run_sh(launcher, "uninstall", capture_output=True, text=True, env=env).returncode, 1)
            self.assertEqual(run_sh(launcher, "uninstall", "--yes", capture_output=True, text=True, env=env).returncode, 0)
            self.assertFalse(launcher.exists())

    def test_install_refuses_unverified_local_zip_without_yes(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp); home = tmp / "home"; home.mkdir()
            dist = tmp / "dist"
            run_python(str(PACKAGE), "--output", str(dist), capture_output=True, check=True)
            (dist / "SHA256SUMS").unlink()
            env = dict(os.environ, HOME=str(home), XDG_DATA_HOME=str(home / ".local/share"))
            zip_path = next(dist.glob("moda-skill-*.zip"))
            refused = run_sh(str(INSTALL), "--from", str(zip_path), capture_output=True, text=True, env=env)
            self.assertNotEqual(refused.returncode, 0)
            self.assertIn("--yes", refused.stderr)
            accepted = run_sh(str(INSTALL), "--from", str(zip_path), "--yes", capture_output=True, text=True, env=env)
            self.assertEqual(accepted.returncode, 0, accepted.stderr)


def find_pwsh():
    for name in ("pwsh", "pwsh-preview"):
        found = shutil.which(name)
        if found:
            return found
    for candidate in ("/usr/local/microsoft/powershell/7-preview/pwsh", "/usr/local/microsoft/powershell/7/pwsh"):
        if Path(candidate).is_file():
            return candidate
    return None


@unittest.skipUnless(find_pwsh(), "PowerShell 7 not available")
class LaunchIsolation(unittest.TestCase):
    """`moda-skill launch` gives the agent's commands an AWS config with the run's profile only, and no keys."""
    CONFIG = """[default]
region = us-east-1
[profile run]
role_arn = arn:aws:iam::000000000000:role/ReadOnly
source_profile = base
[profile base]
region = us-west-2
aws_secret_access_key = in-config-secret
[profile other]
region = eu-west-1
[profile sso-run]
sso_session = corp
sso_account_id = 000000000000
sso_role_name = ReadOnly
[sso-session corp]
sso_start_url = https://example.awsapps.com/start
sso_region = us-east-1
"""
    CREDENTIALS = """[base]
aws_access_key_id = AKIABASE
aws_secret_access_key = base-secret
[other]
aws_access_key_id = AKIAOTHER
aws_secret_access_key = other-secret
[static]
aws_access_key_id = AKIASTATIC
aws_secret_access_key = static-secret
aws_session_token = static-token
"""

    def setUp(self):
        from unittest import mock
        self.tmp = Path(tempfile.mkdtemp(prefix="moda-launch-")).resolve()
        files = self.tmp / "machine"; files.mkdir()
        (files / "config").write_text(self.CONFIG)
        (files / "credentials").write_text(self.CREDENTIALS)
        self.project = self.tmp / "project"
        for folder in (".claude/skills", ".agents/skills", ".kiro/skills"):
            scripts = self.project / folder / "moda-skill/scripts"
            scripts.mkdir(parents=True)
            (scripts.parent / "SKILL.md").write_text("---\nname: moda-skill\n---\n")
            shutil.copy2(ROOT / "skills/moda-skill/scripts/export_credentials.py", scripts)
        self.env = mock.patch.dict(os.environ, {"AWS_CONFIG_FILE": str(files / "config"),
                                                "AWS_SHARED_CREDENTIALS_FILE": str(files / "credentials")})
        self.env.start()
        for key in ("CLAUDE_CODE_SHELL_PREFIX", "AWS_ACCESS_KEY_ID", "AWS_PROFILE"):
            os.environ.pop(key, None)

    def tearDown(self):
        self.env.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def read_config(self, path):
        import configparser
        parser = configparser.RawConfigParser()
        parser.read(path)
        return parser

    def no_secrets_in(self, folder):
        for path in folder.rglob("*"):
            if path.is_file():
                text = path.read_text()
                for secret in ("base-secret", "other-secret", "static-secret", "static-token", "in-config-secret", "AKIA"):
                    self.assertNotIn(secret, text, path.name)

    def test_only_the_runs_profile_chain_is_written_and_keys_are_never_copied(self):
        exporter = self.project / ".claude/skills/moda-skill/scripts/export_credentials.py"
        folder = self.project / ".moda/aws"
        config_file, creds_file = cli.isolated_aws("run", folder, exporter)
        config = self.read_config(config_file)
        self.assertEqual(sorted(config.sections()), ["profile base", "profile run"], "the source_profile chain, nothing else")
        self.assertEqual(config["profile run"]["role_arn"], "arn:aws:iam::000000000000:role/ReadOnly")
        self.assertIn("export_credentials.py", config["profile base"]["credential_process"])
        self.assertEqual(creds_file.read_text(), "")
        self.assertEqual(json.loads((folder / "allowed.json").read_text())["profiles"], ["run", "base"])
        self.no_secrets_in(folder)
        if os.name != "nt":
            self.assertEqual(oct(folder.stat().st_mode & 0o777), "0o700")
            self.assertEqual(oct(config_file.stat().st_mode & 0o777), "0o600")
        # The exporter refuses any profile the launch did not allow and lets the AWS CLI answer for an allowed one, with
        # the person's own files and no credential or profile variables; it never reads a key itself (CodeQL
        # py/clear-text-logging-sensitive-data). A stand-in `aws` records how it was called.
        self.assertIn(f"--config {os.environ['AWS_CONFIG_FILE']}", config["profile base"]["credential_process"],
                      "the AWS CLI answers from the person's own config")
        source = (ROOT / "skills/moda-skill/scripts/export_credentials.py").read_text()
        self.assertNotIn("configparser", source)
        self.assertNotIn("aws_secret_access_key", source)
        if os.name != "nt":
            fake = self.tmp / "bin"; fake.mkdir()
            # Field case: the calling CLI sets _AWS_CLI_PROFILE_CHAIN, and the inner CLI then reported a profile cycle.
            (fake / "aws").write_text("#!/bin/sh\nprintf '%s|%s|%s|%s|%s|%s' \"$*\" \"$AWS_SHARED_CREDENTIALS_FILE\" "
                                      "\"$AWS_CONFIG_FILE\" \"${AWS_PROFILE:-none}\" \"${AWS_ACCESS_KEY_ID:-none}\" "
                                      "\"${_AWS_CLI_PROFILE_CHAIN:-none}\"\n")
            os.chmod(fake / "aws", 0o755)
            creds, conf = os.environ["AWS_SHARED_CREDENTIALS_FILE"], os.environ["AWS_CONFIG_FILE"]
            env = dict(os.environ, PATH=f"{fake}{os.pathsep}{os.environ['PATH']}", AWS_PROFILE="other",
                       AWS_ACCESS_KEY_ID="ASIAOTHER", AWS_CONFIG_FILE=str(config_file), _AWS_CLI_PROFILE_CHAIN="base")
            ok = run_python(str(exporter), "--file", creds, "--config", conf, "--profile", "base",
                            "--allowed", str(folder / "allowed.json"), capture_output=True, text=True, env=env)
            self.assertEqual(ok.returncode, 0, ok.stderr)
            self.assertEqual(ok.stdout.split("|"), ["configure export-credentials --profile base --format process", creds, conf,
                                                    "none", "none", "none"])
            no = run_python(str(exporter), "--file", creds, "--config", conf, "--profile", "other",
                            "--allowed", str(folder / "allowed.json"), capture_output=True, text=True, env=env)
            self.assertEqual(no.returncode, 1)
            self.assertIn("not allowed", no.stderr)
            self.assertEqual(no.stdout, "", "the AWS CLI is not called for a profile the launch did not allow")
        # An SSO profile brings its sso-session; a profile kept only in the credentials file still gets an exporter entry.
        config = self.read_config(cli.isolated_aws("sso-run", folder, exporter)[0])
        self.assertEqual(sorted(config.sections()), ["profile sso-run", "sso-session corp"])
        config = self.read_config(cli.isolated_aws("static", folder, exporter)[0])
        self.assertEqual(config.sections(), ["profile static"])
        self.assertEqual(json.loads((folder / "allowed.json").read_text())["profiles"], ["static"],
                         "an earlier launch's profiles are dropped")
        self.no_secrets_in(folder)
        # Environment credentials: an empty config, so no profile on the machine resolves.
        config_file, _ = cli.isolated_aws(None, folder, exporter)
        self.assertEqual(config_file.read_text(), "")
        self.assertEqual(json.loads((folder / "allowed.json").read_text())["profiles"], [])
        with self.assertRaises(ValueError):
            cli.isolated_aws("missing", folder, exporter)

    def test_each_client_gets_the_isolated_files_for_its_commands(self):
        config_path = str(self.project / ".moda/aws/config")
        claude = cli.launch_plan("claude", "run", self.project, ["-p", "hi"])
        self.assertEqual(claude["argv"], ["claude", "-p", "hi"])
        self.assertEqual(set(claude["set"]), {"CLAUDE_CODE_SHELL_PREFIX"}, "the model keeps the person's credentials")
        wrapper = Path(claude["set"]["CLAUDE_CODE_SHELL_PREFIX"])
        if os.name != "nt":
            seen = run_sh(str(wrapper), 'echo "$AWS_CONFIG_FILE|$AWS_SHARED_CREDENTIALS_FILE|$AWS_PROFILE"', capture_output=True, text=True)
            self.assertEqual(seen.stdout.strip(), "|".join([config_path, str(self.project / ".moda/aws/credentials"), "run"]))
        codex = cli.launch_plan("codex", "run", self.project, ["exec", "hi"])
        self.assertEqual(codex["set"], {})
        self.assertEqual(codex["argv"][:2], ["codex", "-c"])
        self.assertIn(f"AWS_CONFIG_FILE = {json.dumps(config_path)}", codex["argv"][2])
        self.assertIn('AWS_PROFILE = "run"', codex["argv"][2])
        self.assertEqual(codex["argv"][3:], ["exec", "hi"])
        kiro = cli.launch_plan("kiro", "run", self.project, ["chat"])
        self.assertEqual(kiro["argv"], ["kiro-cli", "chat"])
        self.assertEqual(kiro["set"]["AWS_PROFILE"], "run")
        self.assertEqual(kiro["set"]["AWS_CONFIG_FILE"], config_path)
        # Environment credentials: the profile variables are removed, and the shell's keys are required.
        with self.assertRaises(ValueError):
            cli.launch_plan("kiro", None, self.project, [])
        os.environ["AWS_ACCESS_KEY_ID"] = "ASIATEST"
        kiro = cli.launch_plan("kiro", None, self.project, [])
        self.assertEqual(kiro["unset"], ["AWS_PROFILE", "AWS_DEFAULT_PROFILE"])
        self.assertNotIn("AWS_PROFILE", kiro["set"])
        codex = cli.launch_plan("codex", None, self.project, [])
        self.assertEqual(codex["argv"][3:5], ["-c", 'shell_environment_policy.exclude=["AWS_PROFILE", "AWS_DEFAULT_PROFILE"]'])
        claude = cli.launch_plan("claude", None, self.project, [])
        self.assertIn("unset AWS_PROFILE AWS_DEFAULT_PROFILE", Path(claude["set"]["CLAUDE_CODE_SHELL_PREFIX"]).read_text())
        # A folder without the entry skill is refused before any file is written.
        with self.assertRaises(ValueError):
            cli.launch_plan("kiro", "run", self.tmp, [])

    def test_print_shows_the_plan_without_starting_the_client(self):
        out = run_python(str(CLI), "launch", "kiro", "--profile", "run", "--print", "--", "chat", "--trust-all-tools",
                         capture_output=True, text=True, cwd=self.project)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(json.loads(out.stdout)["argv"], ["kiro-cli", "chat", "--trust-all-tools"])
        self.no_secrets_in(self.project / ".moda/aws")

    def test_config_no_hooks_leaves_the_hooks_out(self):
        home = self.tmp / "home"; home.mkdir()
        env = dict(os.environ, HOME=str(home), XDG_DATA_HOME=str(home / ".local/share"))
        project = self.tmp / "plain"; project.mkdir()
        out = run_python(str(CLI), "config", "--harness", "kiro", "--skip-mcp", "--skip-companions", "--no-hooks",
                         capture_output=True, text=True, cwd=project, env=env)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIsNone(json.loads(out.stdout)["hooks"])
        self.assertFalse((project / ".kiro/hooks/moda-skill.json").exists())


class WindowsInstaller(unittest.TestCase):
    """install.ps1 under PowerShell 7 on this OS: download/verify/unpack/launcher logic is OS-neutral; the
    administrator check and the user PATH registry edit only run on Windows."""

    def test_install_ps1_verifies_unpacks_and_writes_launchers(self):
        pwsh = find_pwsh()
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp); dist = tmp / "dist"; root = tmp / "moda-skill"; project = tmp / "project"; project.mkdir()
            run_python(str(PACKAGE), "--output", str(dist), capture_output=True, check=True)
            self.assertIn("install.ps1", (dist / "SHA256SUMS").read_text())
            zip_path = next(dist.glob("moda-skill-*.zip"))
            env = dict(os.environ, MODA_SKILL_INSTALL_ROOT=str(root), LOCALAPPDATA=str(tmp))
            run = run_pwsh(pwsh, "-NoProfile", "-File", str(ROOT / "scripts/install.ps1"), "-From", str(zip_path), capture_output=True, text=True, env=env)
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertIn("Checksum verified", run.stdout)
            version = (ROOT / "VERSION").read_text().strip()
            self.assertEqual((root / "current").read_text().strip(), version)
            for launcher in ("moda-skill.cmd", "moda-skill.ps1"):
                self.assertTrue((root / "bin" / launcher).is_file(), launcher)
            cmd = (root / "bin/moda-skill.cmd").read_text()
            self.assertIn("set /p MODA_VERSION=<", cmd)
            self.assertTrue(cmd.endswith("exit /b %ERRORLEVEL%\r\n") or "exit /b %ERRORLEVEL%" in cmd)
            launched = run_pwsh(pwsh, "-NoProfile", "-File", str(root / "bin/moda-skill.ps1"), "config", "--harness", "codex", "--skip-companions",
                                      capture_output=True, text=True, env=env, cwd=project)
            self.assertEqual(launched.returncode, 0, launched.stderr)
            self.assertTrue((project / ".agents/skills/moda-skill/SKILL.md").is_file())
            self.assertIn("$moda-skill", (project / ".agents/skills/moda-skill/SKILL.md").read_text())
            bad = tmp / "bad"; bad.mkdir()
            shutil.copy2(dist / "SHA256SUMS", bad / "SHA256SUMS")
            (bad / zip_path.name).write_bytes(zip_path.read_bytes() + b"x")
            refused = run_pwsh(pwsh, "-NoProfile", "-File", str(ROOT / "scripts/install.ps1"), "-From", str(bad / zip_path.name),
                                     capture_output=True, text=True, env=dict(env, MODA_SKILL_INSTALL_ROOT=str(tmp / "other")))
            self.assertNotEqual(refused.returncode, 0)
            self.assertIn("checksum mismatch", refused.stderr)
            (bad / "SHA256SUMS").unlink()
            refused = run_pwsh(pwsh, "-NoProfile", "-File", str(ROOT / "scripts/install.ps1"), "-From", str(bad / zip_path.name),
                                     capture_output=True, text=True, env=dict(env, MODA_SKILL_INSTALL_ROOT=str(tmp / "other")))
            self.assertIn("-Yes", refused.stderr)


if __name__ == "__main__":
    unittest.main()
