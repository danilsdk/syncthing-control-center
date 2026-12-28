"""The two development queues must remain independently deliverable."""

import importlib.util
import itertools
from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("parallel_harness", ROOT / "scripts/harness.py")
h = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(h)

BASELINE = "d8dc5e49355f4ed4932b05f1b3554c72e53766e1"  # PR #146
QUEUES = {
    "A": ("A37", "A38", "A39", "A40"),
    "B": ("B25", "B28", "B27", "B26"),
}


def root_path(pattern):
    """Fail closed for globs other than the literal paths and subtrees used here."""
    path = pattern.removesuffix("/**")
    if not path or "*" in path or "?" in path:
        raise ValueError(f"Unverified path pattern: {pattern}")
    return path.casefold()


def intersects(left, right):
    return (h.path_matches(root_path(left), right.casefold())
            or h.path_matches(root_path(right), left.casefold()))


class ParallelTasks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cards = h.tasks(ROOT)

    def test_requirements_can_be_met_in_order_without_peer_tasks(self):
        for role, ids in QUEUES.items():
            completed = set()
            for task_id in ids:
                card = self.cards[task_id]
                with self.subTest(task=task_id):
                    self.assertEqual(card["role"], role)
                    self.assertEqual(card["baseline"], BASELINE)
                    self.assertLessEqual(set(card["depends_on"]), completed)
                    self.assertTrue(h.allowed(card, f"docs/agent-log/{role.lower()}/{task_id}.md"))
                    self.assertIn(BASELINE, h.prompt(ROOT, card))
                completed.add(task_id)
        self.assertCountEqual(self.cards["A26"]["depends_on"], QUEUES["A"])
        for task_id in ("A37", "A40", "B25", "B26", "B27"):
            self.assertEqual(self.cards[task_id]["depends_on"], [], task_id)

    def test_no_shared_write_targets_including_future_files(self):
        for a, b in itertools.product(QUEUES["A"], QUEUES["B"]):
            for left, right in itertools.product(self.cards[a]["allow"], self.cards[b]["allow"]):
                self.assertFalse(intersects(left, right), f"{a} {left} / {b} {right}")

    def test_path_comparison(self):
        self.assertTrue(intersects("deploy/installer/**", "deploy/Installer/new.py"))
        self.assertTrue(intersects("tests/ui/setup/**", "tests/ui/**"))
        self.assertTrue(intersects("file", "file"))
        self.assertFalse(intersects("frontend/src/setup/**", "frontend/src/setup2/**"))
        with self.assertRaises(ValueError):
            intersects("frontend/*.js", "frontend/file.js")
