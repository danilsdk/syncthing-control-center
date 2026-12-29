"""Source-of-truth checks for the native desktop milestone, #163."""

import importlib.util
import itertools
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("desktop_harness", ROOT / "scripts/harness.py")
h = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(h)

BASE = "c59924e0a59153adc0ffeac7cf07d0b51d011c7c"
QUEUES = {
    "A": tuple(f"A{i}" for i in range(41, 50)),
    "B": tuple(f"B{i}" for i in range(29, 36)),
}


def literal(pattern):
    root = pattern.removesuffix("/**").casefold()
    if not root or any(c in root for c in "*?"):
        raise ValueError(pattern)
    return root


class DesktopTasks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cards = h.tasks(ROOT)
        cls.project = h.load_json(ROOT, ".harness/project.json")

    def test_registration_and_dependencies(self):
        description = (ROOT / "docs/agent-tasks.md").read_text(encoding="utf-8")
        for role, ids in QUEUES.items():
            ready = {"B26"} if role == "B" else set()
            for key in ids:
                card = self.cards[key]
                with self.subTest(key=key):
                    self.assertEqual(card["role"], role)
                    self.assertEqual(card["baseline"], BASE)
                    self.assertEqual(card["spec"], "docs/agent-tasks.md#" + key.lower())
                    self.assertEqual(description.count(f'<a id="{key.lower()}"></a>'), 1)
                    self.assertLessEqual(set(card["depends_on"]), ready)
                    self.assertIn(BASE, h.prompt(ROOT, card))
                    self.assertTrue(h.allowed(card, f"docs/agent-log/{role.lower()}/{key}.md"))
                    for rule in card["allow"]:
                        self.assertEqual(h.owner(self.project, rule.removesuffix("/**")), role)
                ready.add(key)

    def test_no_shared_write_targets(self):
        def paths(role):
            for key in QUEUES[role]:
                for pattern in self.cards[key]["allow"]:
                    yield key, pattern.casefold()

        for (a, x), (b, y) in itertools.product(paths("A"), paths("B")):
            self.assertFalse(h.path_matches(literal(x), y) or h.path_matches(literal(y), x),
                             f"{a} {x} / {b} {y}")
