import unittest

from entityres.config import ConfigError, load_config, load_records
from entityres.engine import resolve

from .helpers import EXAMPLES, project


def run(path):
    cfg = load_config(path)
    left = load_records(cfg, "left")
    right = load_records(cfg, "right") if cfg.right else None
    return cfg, resolve(cfg, left, right)


def decisions(result):
    return {p.key: (p.grade, p.decision) for p in result.pairs}


class PeopleExampleTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfg, cls.r = run(EXAMPLES / "people" / "config.json")
        cls.d = decisions(cls.r)

    def test_clear_matches(self):
        self.assertEqual(self.d[("M-01", "0035g00000A0001AAA")], ("A", "match"))   # same email
        self.assertEqual(self.d[("M-02", "0035g00000A0002AAA")], ("B", "match"))   # Bill, new email
        self.assertEqual(self.d[("M-03", "0035g00000A0003AAA")], ("B", "match"))   # Mariam / Miriam
        self.assertEqual(self.d[("M-07", "0035g00000A0008AAA")], ("B", "match"))   # day/month swapped

    def test_a_duplicate_on_the_other_side_is_never_resolved_automatically(self):
        for b in ("0035g00000A0005AAA", "0035g00000A0006AAA"):
            grade, decision = self.d[("M-05", b)]
            self.assertEqual(decision, "review")

    def test_shared_email_different_person(self):
        self.assertEqual(self.d[("M-06", "0035g00000A0007AAA")], ("X", "no_match"))

    def test_placeholder_email_is_ignored(self):
        p = next(p for p in self.r.pairs if p.key == ("M-08", "0035g00000A0009AAA"))
        self.assertEqual(p.levels["email"], "missing")
        self.assertEqual(p.decision, "review")

    def test_no_candidate(self):
        self.assertFalse([p for p in self.r.pairs if p.a.id == "M-10"])


class ProductExampleTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfg, cls.r = run(EXAMPLES / "products" / "config.json")
        cls.d = decisions(cls.r)

    def test_matches_and_double_insert(self):
        self.assertEqual(self.d[("PR-001", "PR-002")], ("A", "match"))
        self.assertEqual(self.d[("PR-003", "PR-004")], ("A", "match"))
        p = next(p for p in self.r.pairs if p.key == ("PR-003", "PR-004"))
        self.assertEqual(p.flags, ["created 1s apart"])
        self.assertEqual(self.r.clusters, [["PR-001", "PR-002"], ["PR-003", "PR-004"]])

    def test_chained_group_goes_to_review(self):
        for key in [("PR-005", "PR-006"), ("PR-006", "PR-007"), ("PR-005", "PR-007")]:
            self.assertEqual(self.d[key][1], "review", key)

    def test_same_code_different_product(self):
        self.assertEqual(self.d[("PR-008", "PR-009")], ("D", "review"))

    def test_ignored_placeholder_codes_are_not_compared_on_code(self):
        self.assertFalse([p for p in self.r.pairs if {p.a.id, p.b.id} <= {"PR-012", "PR-013", "PR-014"}])


ROWS = [{"id": str(i), "name": "Same Name", "code": f"C{i}"} for i in range(1, 6)]


class RulesTest(unittest.TestCase):
    def cfg(self, **extra):
        return {"left": {"file": "a.csv", "id": "id"},
                "fields": {"name": {"compare": "text", "column": "name"},
                           "code": {"compare": "code", "column": "code"}},
                "blocking": ["name"], **extra}

    def test_oversized_block_is_skipped_and_reported(self):
        _, r = run(project(self.cfg(max_block=3, thresholds={"match": 1, "review": 0}), {"a.csv": ROWS}))
        self.assertEqual(r.pairs, [])
        self.assertEqual(r.skipped_blocks, [("name", 5)])

    def test_thresholds_without_rules(self):
        _, r = run(project(self.cfg(thresholds={"match": 10, "review": 0}), {"a.csv": ROWS[:2]}))
        self.assertEqual(r.pairs[0].decision, "review")   # name exact +3, code different -2

    def test_rule_needs_known_fields_and_levels(self):
        with self.assertRaises(ConfigError):
            load_config(project(self.cfg(rules=[{"decision": "match", "all": {"nope": "exact"}}]), {"a.csv": ROWS}))
        with self.assertRaises(ConfigError):
            load_config(project(self.cfg(rules=[{"decision": "match", "all": {"name": "same"}}]), {"a.csv": ROWS}))

    def test_needs_blocking(self):
        with self.assertRaises(ConfigError):
            load_config(project(self.cfg(blocking=[], thresholds={"match": 1, "review": 0}), {"a.csv": ROWS}))

    def test_duplicate_ids_are_refused(self):
        path = project(self.cfg(thresholds={"match": 1, "review": 0}), {"a.csv": ROWS + [ROWS[0]]})
        with self.assertRaises(ConfigError):
            run(path)


if __name__ == "__main__":
    unittest.main()
