"""Guard the assignment of essential Molecule checks to CI groups."""

import pathlib
import re
import unittest

import yaml


ROLE = pathlib.Path(__file__).resolve().parents[1]
REPO = ROLE.parents[2]
ESSENTIAL = ROLE / "molecule" / "essential"
GROUPS = {
    "services-backup",
    "runtime-preflight",
    "provenance-lifecycle",
    "messaging",
    "runtime-contracts",
}


def load_yaml(path):
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def groups_in_condition(task):
    return set(re.findall(r"'([a-z][a-z-]+)'", task["when"])) - {"env", "all", "true"}


class MoleculePartitionTests(unittest.TestCase):
    def test_ci_matrix_contains_every_group(self):
        workflow = load_yaml(REPO / ".github/workflows/hermes-agent.yml")
        matrix = workflow["jobs"]["molecule"]["strategy"]["matrix"]["group"]
        self.assertEqual(len(matrix), len(GROUPS))
        self.assertEqual(set(matrix), GROUPS)
        self.assertEqual(workflow["jobs"]["molecule"]["strategy"]["fail-fast"], False)
        self.assertEqual(set(workflow["jobs"]["lint-and-test"]["needs"]),
                         {"scope", "unit-tests", "molecule"})

    def test_verify_assigns_each_contract_and_keeps_all_mode(self):
        tasks = load_yaml(ESSENTIAL / "verify.yml")[0]["tasks"]
        assigned = {
            task["ansible.builtin.include_tasks"]: groups_in_condition(task)
            for task in tasks
        }
        self.assertEqual(assigned, {
            "tasks/services-backup.yml": {"services-backup"},
            "tasks/preflight-safety.yml": {"runtime-preflight", "provenance-lifecycle"},
            "tasks/mcp-http.yml": {"messaging"},
            "tasks/pm-ownership.yml": {"runtime-contracts"},
            "tasks/tool-catalog.yml": {"runtime-contracts"},
            "tasks/tui-fingerprint.yml": {"runtime-contracts"},
            "tasks/version-git-trust.yml": {"runtime-contracts"},
        })
        for task in tasks:
            self.assertIn("'all'", task["when"])

    def test_preflight_groups_have_shared_setup_and_distinct_cases(self):
        tasks = load_yaml(ESSENTIAL / "tasks/preflight-safety.yml")
        self.assertEqual(tasks[0]["ansible.builtin.include_tasks"], "preflight-setup.yml")
        self.assertEqual(groups_in_condition(tasks[1]), {"runtime-preflight"})
        self.assertEqual(groups_in_condition(tasks[2]), {"provenance-lifecycle"})
        self.assertEqual(tasks[1]["ansible.builtin.include_tasks"], "runtime-preflight.yml")
        self.assertEqual(tasks[2]["ansible.builtin.include_tasks"], "provenance-lifecycle.yml")


if __name__ == "__main__":
    unittest.main()
