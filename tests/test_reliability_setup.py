"""Policy failures must remain visible, without requiring GitHub or hardware."""

import importlib.util
import json
import shlex
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

try:
    import yaml
except ModuleNotFoundError as exc:
    if exc.name != "yaml":
        raise
    raise unittest.SkipTest(
        "Optional PyYAML is unavailable; inside .venv run "
        "python -m pip install -r requirements-reliability.txt "
        "to run reliability policy tests.") from exc


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "reliability_setup", ROOT / "scripts/check_reliability_setup.py")
POLICY = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(POLICY)


class ReliabilityPolicyTests(unittest.TestCase):
    def workflow(self):
        return {
            "on": {"pull_request": None},
            "permissions": {"contents": "read"},
            "jobs": {"test": {
                "runs-on": "ubuntu-latest",
                "steps": [{
                    "uses": "actions/checkout@" + "a" * 40,
                    "with": {"persist-credentials": False},
                }],
            }},
        }

    def test_safe_workflow(self):
        self.assertEqual(POLICY.workflow_errors(self.workflow(), ""), [])

    def host_security_workflow(self):
        data = self.workflow()
        job = data["jobs"].pop("test")
        data["jobs"]["host-security"] = job
        job["steps"].append({"run": (
            "python -m bandit --ini .bandit -r "
            "firmware/circuitpython addons/universe-badge/apps/bm83_remote scripts -ll"
        )})
        return data

    def required_workflows(self, root):
        workflows = root / ".github/workflows"
        workflows.mkdir(parents=True)
        for name, data in (("python-package.yml", self.workflow()),
                           ("host-security.yml", self.host_security_workflow()),
                           ("codacy.yml", self.workflow())):
            (workflows / name).write_text(yaml.safe_dump(data))
        return workflows

    def test_required_workflow_directory_and_empty_directory_are_rejected(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            self.assertEqual(POLICY.check_workflows(root), [
                "required workflow directory is missing: .github/workflows"])
            (root / ".github/workflows").mkdir(parents=True)
            self.assertEqual(set(POLICY.check_workflows(root)), {
                "required workflow is missing: .github/workflows/python-package.yml",
                "required workflow is missing: .github/workflows/host-security.yml",
                "required workflow is missing: .github/workflows/codacy.yml",
            })

    def test_each_required_workflow_filename_is_checked(self):
        for name in ("python-package.yml", "host-security.yml", "codacy.yml"):
            with self.subTest(name=name), TemporaryDirectory() as directory:
                root = Path(directory)
                workflows = self.required_workflows(root)
                self.assertEqual(POLICY.check_workflows(root), [])
                (workflows / name).rename(workflows / "renamed.yml")
                self.assertEqual(POLICY.check_workflows(root), [
                    "required workflow is missing: .github/workflows/" + name])

    def security_task(self):
        return {
            "label": "BM83: security (host only)", "type": "process",
            "command": "${command:python.interpreterPath}",
            "args": ["-m", "bandit", "--ini", ".bandit", "-r", "firmware/circuitpython",
                     "addons/universe-badge/apps/bm83_remote", "scripts", "-ll"],
        }

    def test_editor_security_task_retains_each_production_bandit_target(self):
        self.assertEqual(POLICY.task_errors([self.security_task()]), [])
        for target in ("firmware/circuitpython", "addons/universe-badge/apps/bm83_remote", "scripts"):
            with self.subTest(target=target):
                task = self.security_task()
                task["args"].remove(target)
                self.assertIn("BM83 security task must retain literal production Bandit arguments",
                              "\n".join(POLICY.task_errors([task])))
        task = self.security_task()
        task["args"].append("--exit-zero")
        self.assertIn("BM83 security task must retain literal production Bandit arguments",
                      "\n".join(POLICY.task_errors([task])))

    def test_editor_security_task_must_be_present_once(self):
        for tasks in ([], [self.security_task(), self.security_task()]):
            with self.subTest(count=len(tasks)):
                self.assertIn("expected exactly one BM83 security task", POLICY.task_errors(tasks))

    def test_host_security_requires_each_production_bandit_target(self):
        for target in ("firmware/circuitpython", "addons/universe-badge/apps/bm83_remote", "scripts"):
            with self.subTest(target=target):
                data = self.host_security_workflow()
                step = data["jobs"]["host-security"]["steps"][-1]
                step["run"] = step["run"].replace(target + " ", "")
                self.assertIn("host security must retain literal production Bandit arguments with if/continue-on-error unset",
                              "\n".join(POLICY.workflow_errors(data, yaml.safe_dump(data), "host-security.yml")))

    def test_host_security_rejects_skip_error_flags_and_modified_literal_command(self):
        for field, value, location in (("if", "false", "step"), ("continue-on-error", True, "step"),
                                       ("if", "false", "job"), ("continue-on-error", True, "job")):
            with self.subTest(field=field, location=location):
                data = self.host_security_workflow()
                job = data["jobs"]["host-security"]
                item = job["steps"][-1] if location == "step" else job
                item[field] = value
                self.assertIn("host security must retain literal production Bandit arguments with if/continue-on-error unset",
                              "\n".join(POLICY.workflow_errors(data, yaml.safe_dump(data), "host-security.yml")))
        data = self.host_security_workflow()
        data["jobs"]["host-security"]["steps"][-1]["run"] += " || true"
        self.assertIn("host security must retain literal production Bandit arguments with if/continue-on-error unset",
                      "\n".join(POLICY.workflow_errors(data, yaml.safe_dump(data), "host-security.yml")))

    def test_bandit_diagnostics_include_fixed_order_expected_command_and_task_args(self):
        expected = (
            "python -m bandit --ini .bandit -r "
            "firmware/circuitpython addons/universe-badge/apps/bm83_remote scripts -ll"
        )
        data = self.host_security_workflow()
        data["jobs"]["host-security"]["steps"][-1]["run"] = "python -m bandit -r scripts -ll"
        self.assertEqual(POLICY.production_bandit_errors(data, "host-security.yml"), [
            "host security must retain literal production Bandit arguments with if/continue-on-error unset"
            + ": expected " + expected,
        ])
        task = self.security_task()
        task["args"].remove("scripts")
        self.assertEqual(POLICY.task_errors([task]), [
            "BM83 security task must retain literal production Bandit arguments"
            + ': expected args ["-m", "bandit", "--ini", ".bandit", "-r", '
              '"firmware/circuitpython", "addons/universe-badge/apps/bm83_remote", "scripts", "-ll"]',
        ])

    def test_expected_bandit_command_matches_policy_and_committed_configuration(self):
        expected = POLICY.EXPECTED_PRODUCTION_BANDIT_COMMAND
        self.assertTrue(POLICY.matches_production_bandit_args(shlex.split(expected)))
        workflow = yaml.safe_load((ROOT / ".github/workflows/host-security.yml").read_text(encoding="utf-8"))
        scans = [step["run"] for step in workflow["jobs"]["host-security"]["steps"]
                 if step.get("run", "").startswith("python -m bandit ")]
        self.assertEqual(scans, [expected])
        tasks = json.loads((ROOT / ".vscode/tasks.json").read_text(encoding="utf-8"))["tasks"]
        security = [task for task in tasks if task["label"] == "BM83: security (host only)"]
        self.assertEqual(len(security), 1)
        self.assertEqual(security[0]["args"], shlex.split(expected)[1:])

    def test_host_security_accepts_required_scan_with_reordered_targets(self):
        data = self.host_security_workflow()
        step = data["jobs"]["host-security"]["steps"][-1]
        step["run"] = (
            "python -m bandit --ini .bandit -r scripts "
            "addons/universe-badge/apps/bm83_remote firmware/circuitpython -ll"
        )
        self.assertEqual(POLICY.workflow_errors(data, yaml.safe_dump(data), "host-security.yml"), [])

    def agent(self):
        return {
            "target": "vscode", "tools": ["read", "search"],
            "user-invocable": True, "disable-model-invocation": True,
        }

    def test_agent_uses_picker_without_model_pin(self):
        self.assertEqual(POLICY.agent_errors(self.agent()), [])
        for name in ("runtime", "delivery"):
            path = ROOT / ".github/agents" / ("reliability-" + name + ".agent.md")
            data = yaml.safe_load(path.read_text().split("---", 2)[1])
            self.assertNotIn("model", data)

    def test_agent_policy_does_not_exclude_copilot_model_families(self):
        data = self.agent()
        for model in ("Claude model inside Copilot", "GPT model inside Copilot"):
            with self.subTest(model=model):
                data["model"] = model
                self.assertEqual(POLICY.agent_errors(data), [])
        self.assertEqual(POLICY.workflow_errors(
            self.workflow(), "# A Claude model offered inside Copilot is allowed."), [])

    def test_agent_still_requires_read_only_tools_and_picker_visibility(self):
        for field, value in (
                ("tools", ["read", "search", "execute"]), ("target", "github-copilot"),
                ("user-invocable", False), ("disable-model-invocation", False)):
            with self.subTest(field=field):
                data = self.agent()
                data[field] = value
                self.assertEqual(POLICY.agent_errors(data), [
                    "expected user-invoked VS Code read-only profile"])

    def test_privileged_trigger(self):
        data = self.workflow()
        data["on"] = {"pull_request_target": None}
        self.assertTrue(POLICY.workflow_errors(data, ""))

    def test_secrets_and_cloud_assignment(self):
        for text in ("${{ secrets.TOKEN }}", "${{ secrets['TOKEN'] }}",
                     "${{ toJSON(secrets) }}", "secrets: inherit",
                     "agent_assignment", "anthropics/action", "run: CLAUDE --print",
                     "  claude --print", "npx @anthropic-ai/claude-code"):
            with self.subTest(text=text):
                self.assertTrue(POLICY.workflow_errors(self.workflow(), text))

    def test_yaml_escapes_cannot_hide_secrets_or_agents(self):
        for escaped, expected in (
                (r'env: {TOKEN: "${{ \u0073ecrets.TOKEN }}"}', "secrets"),
                (r'env: {TOKEN: "${{ \x73ecrets.TOKEN }}"}', "secrets"),
                (r'env: {TOKEN: "${{ \U00000073ecrets.TOKEN }}"}', "secrets"),
                (r'with: {a: "\u0061gent_assignment"}', "separate/cloud agent"),
                (r'run: "\u0063laude --print"', "separate Claude command")):
            with self.subTest(escaped=escaped):
                text = "jobs: {test: {runs-on: ubuntu-latest, steps: [{" + escaped + "}]}}\n"
                self.assertIn("forbidden credential/agent reference: " + expected,
                              POLICY.workflow_errors(yaml.safe_load(text), text))
        with TemporaryDirectory() as directory:
            workflows = self.required_workflows(Path(directory))
            text = yaml.safe_dump(self.workflow()) + 'env:\n  TOKEN: "${{ \\u0073ecrets.T }}"\n'
            (workflows / "escaped.yml").write_text(text)
            self.assertEqual(POLICY.check_workflows(Path(directory)), [
                ".github/workflows/escaped.yml: forbidden credential/agent reference: secrets"])

    def test_decoded_step_names_are_not_claude_commands(self):
        data = self.workflow()
        data["jobs"]["test"]["steps"][0]["name"] = "Claude model offered inside Copilot"
        self.assertEqual(POLICY.workflow_errors(data, yaml.safe_dump(data)), [])

    def test_labeled_unrelated_automation_is_preserved_but_not_on_prs(self):
        label = POLICY.OUT_OF_SCOPE + "\nrun: claude --print ${{ secrets.TOKEN }}\n"
        data = self.workflow()
        data["on"] = {"schedule": [{"cron": "0 0 * * 1"}]}
        self.assertEqual(POLICY.workflow_errors(data, label, "codacy.yml"), [])
        for event in POLICY.PR_EVENTS + ("pull_request_review", "issue_comment",
                                         "merge_group", "pull_request_review_comment"):
            with self.subTest(event=event):
                data["on"] = {event: None}
                self.assertEqual(POLICY.workflow_errors(data, label, "codacy.yml"), [
                    "out-of-scope workflow must not run on pull requests"])
        parsed = yaml.safe_load("on: [schedule, issue_comment]\njobs: {}\n")
        self.assertEqual(POLICY.workflow_errors(parsed, label, "codacy.yml"), [
            "out-of-scope workflow must not run on pull requests"])
        data["on"] = {"schedule": None}
        unlabeled = "# out-of-scope\nrun: claude --print\n"
        self.assertIn("forbidden credential/agent reference: separate Claude command",
                      POLICY.workflow_errors(data, unlabeled))

    def test_out_of_scope_label_cannot_exempt_unlisted_workflow(self):
        label = POLICY.OUT_OF_SCOPE + "\nrun: claude --print ${{ secrets.TOKEN }}\n"
        data = self.workflow()
        data["on"] = {"push": None}
        data["jobs"]["test"]["permissions"] = {"contents": "write"}
        self.assertEqual(set(POLICY.workflow_errors(data, label, "new-bypass.yml")), {
            "out-of-scope label is not allowlisted for this workflow",
            "forbidden credential/agent reference: secrets",
            "forbidden credential/agent reference: separate Claude command",
            "job must have only contents: read",
        })
        with TemporaryDirectory() as directory:
            workflows = self.required_workflows(Path(directory))
            (workflows / "new-bypass.yml").write_text(label + yaml.safe_dump(data))
            self.assertIn(
                ".github/workflows/new-bypass.yml: forbidden credential/agent reference: secrets",
                POLICY.check_workflows(Path(directory)))

    def test_retired_workflow_filenames_cannot_bypass_policy(self):
        self.assertEqual(POLICY.OUT_OF_SCOPE_WORKFLOWS, ("codacy.yml",))
        data = self.workflow()
        data["on"] = {"push": None}
        job = data["jobs"]["test"]
        job["permissions"] = {"contents": "write"}
        job["runs-on"] = "self-hosted"
        job["steps"] = [{"uses": "actions/checkout@v7"},
                        {"run": "claude --print ${{ secrets.TOKEN }}"}]
        expected = {
            "out-of-scope label is not allowlisted for this workflow",
            "forbidden credential/agent reference: secrets",
            "forbidden credential/agent reference: separate Claude command",
            "unexpected runner (no hardware/self-hosted runners)",
            "job must have only contents: read",
            "action must be pinned to a full commit: actions/checkout@v7",
            "checkout must not persist credentials",
        }
        for name in ("weekly-claude-audit.yml", "weekly-copilot-review.yml"):
            with self.subTest(name=name), TemporaryDirectory() as directory:
                root = Path(directory)
                workflows = self.required_workflows(root)
                (workflows / name).write_text(POLICY.OUT_OF_SCOPE + "\n" + yaml.safe_dump(data))
                prefix = ".github/workflows/" + name + ": "
                self.assertEqual(set(POLICY.check_workflows(root)), {
                    prefix + message for message in expected})

    def test_mutable_action_and_credentials(self):
        data = self.workflow()
        data["jobs"]["test"]["steps"] = [{"uses": "actions/checkout@v7"}]
        self.assertEqual(set(POLICY.workflow_errors(data, "")), {
            "action must be pinned to a full commit: actions/checkout@v7",
            "checkout must not persist credentials",
        })

    def test_checkout_credentials_check_ignores_repository_case(self):
        for action in ("Actions/checkout", "actions/Checkout", "ACTIONS/CHECKOUT"):
            with self.subTest(action=action):
                data = self.workflow()
                data["jobs"]["test"]["steps"] = [{"uses": action + "@" + "a" * 40}]
                self.assertEqual(POLICY.workflow_errors(data, ""), [
                    "checkout must not persist credentials"])
                data["jobs"]["test"]["steps"][0]["with"] = {"persist-credentials": False}
                self.assertEqual(POLICY.workflow_errors(data, ""), [])

    def test_write_permissions_and_hardware_runner(self):
        data = self.workflow()
        data["jobs"]["test"]["permissions"] = {"contents": "write"}
        data["jobs"]["test"]["runs-on"] = "self-hosted"
        self.assertEqual(set(POLICY.workflow_errors(data, "")), {
            "job must have only contents: read",
            "unexpected runner (no hardware/self-hosted runners)",
        })

    def test_yaml_extension_is_checked(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            workflows = self.required_workflows(root)
            data = self.workflow()
            data["on"] = {"pull_request_target": None}
            (workflows / "unsafe.yaml").write_text(yaml.safe_dump(data))
            self.assertEqual(POLICY.check_workflows(root), [
                ".github/workflows/unsafe.yaml: privileged follow-up trigger"])

    def test_native_hash_writer_has_only_the_narrow_workflow_exception(self):
        path = ROOT / ".github/workflows" / POLICY.NATIVE_HASH_WORKFLOW
        text = path.read_text()
        data = yaml.safe_load(text)
        self.assertEqual(POLICY.workflow_errors(data, text, path.name), [])
        self.assertIn("job must have only contents: read",
                      POLICY.workflow_errors(data, text, "other.yml"))

        mutations = (
            ("PR trigger", lambda workflow, job: workflow[True].update({"pull_request": None})),
            ("job ref", lambda workflow, job: job.pop("if")),
            ("job scopes", lambda workflow, job: job["permissions"].update({"actions": "write"})),
            ("repo checkout", lambda workflow, job: job["steps"][0]["with"].update({
                "repository": "untrusted/repo",
            })),
            ("PR checkout", lambda workflow, job: job["steps"][0]["with"].update({
                "ref": "${{ github.event.pull_request.head.sha }}",
            })),
            ("extra step", lambda workflow, job: job["steps"].append({"run": "make test"})),
        )
        for label, mutate in mutations:
            with self.subTest(label=label):
                data = yaml.safe_load(text)
                mutate(data, data["jobs"][POLICY.NATIVE_HASH_JOB])
                self.assertTrue(POLICY.workflow_errors(data, yaml.safe_dump(data), path.name))

    def test_repository_configuration(self):
        self.assertEqual(POLICY.check(ROOT), [])


if __name__ == "__main__":
    unittest.main()
