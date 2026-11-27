"""Outcomes, field coverage, unique rules, suggestions, abbreviations and grade precision."""
import csv
import shutil
import tempfile
import unittest
from pathlib import Path

from entityres.calibrate import precision, wilson
from entityres.compare import EXACT, Text
from entityres.config import ConfigError, field_profile, load_config, load_records
from entityres.engine import resolve
from entityres.output import outcomes

from .helpers import EXAMPLES, project, read_csv, write_csv
from .test_apply import quiet


def run(path):
    cfg = load_config(path)
    left = load_records(cfg, "left")
    right = load_records(cfg, "right") if cfg.right else None
    return cfg, left, right, resolve(cfg, left, right)


class PeopleTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfg, cls.left, cls.right, cls.r = run(EXAMPLES / "people" / "config.json")

    def test_every_record_has_one_outcome(self):
        o = {row["id"]: row["outcome"] for row in outcomes(self.cfg, self.r, self.left)}
        self.assertEqual(len(o), len(self.left))
        self.assertEqual(o["M-01"], "matched")
        self.assertEqual(o["M-04"], "review")
        self.assertEqual(o["M-05"], "ambiguous")
        self.assertEqual(o["M-06"], "no_match")
        self.assertEqual(o["M-10"], "no_candidate")

    def test_coverage_counts_unreadable_and_ignored(self):
        prof = field_profile(self.cfg, self.left)
        self.assertEqual(prof["birth"]["unreadable"], 1)    # "Spring 1970"
        self.assertEqual(prof["email"]["ignored"], 1)       # placeholder
        self.assertEqual(sum(prof["email"].values()), len(self.left))

    def test_unique_rule_and_suggestion(self):
        by_key = {p.key: p for p in self.r.pairs}
        grace = by_key[("M-08", "0035g00000A0009AAA")]
        self.assertEqual((grace.grade, grace.decision, grace.suggestion), ("C", "review", "match"))
        for left_id in ("M-04", "M-11"):   # two John Smiths on the legacy side: not unique
            p = by_key[(left_id, "0035g00000A0004AAA")]
            self.assertEqual((p.grade, p.suggestion), ("D", ""))

    def test_suggestion_is_shown_but_never_applied(self):
        tmp = Path(tempfile.mkdtemp())
        code, _ = quiet(["match", "-c", str(EXAMPLES / "people" / "config.json"), "-o", str(tmp)])
        rows = {(r["a_id"], r["b_id"]): r for r in read_csv(tmp / "review.csv")}
        self.assertEqual(rows[("M-08", "0035g00000A0009AAA")]["suggestion"], "match")
        self.assertEqual(rows[("M-08", "0035g00000A0009AAA")]["decision"], "")
        code, _ = quiet(["apply", "-c", str(EXAMPLES / "people" / "config.json"), "-o", str(tmp)])
        final = read_csv(tmp / "final-matches.csv")
        self.assertNotIn("M-08", {r["a_id"] for r in final})


class UniqueDedupeTest(unittest.TestCase):
    def test_a_third_record_with_the_same_value_breaks_uniqueness(self):
        rows = [{"id": "1", "name": "Blue Mug"}, {"id": "2", "name": "Blue Mug"}, {"id": "3", "name": "Red Mug"}]
        cfg = {"left": {"file": "a.csv", "id": "id"},
               "fields": {"name": {"compare": "text", "column": "name"}},
               "blocking": ["name~tokens"],
               "rules": [{"grade": "U", "decision": "match", "all": {"name": "exact"}, "unique": ["name"]}]}
        _, _, _, r = run(project(cfg, {"a.csv": rows}))
        self.assertEqual({p.key: p.decision for p in r.pairs}[("1", "2")], "match")
        _, _, _, r = run(project(cfg, {"a.csv": rows + [{"id": "4", "name": "Mug Blue"}]}))
        self.assertTrue(all(p.decision == "no_match" for p in r.pairs))

    def test_only_review_rules_can_suggest(self):
        cfg = {"left": {"file": "a.csv", "id": "id"},
               "fields": {"name": {"compare": "text", "column": "name"}}, "blocking": ["name"],
               "rules": [{"decision": "match", "suggest": "match", "all": {"name": "exact"}}]}
        with self.assertRaises(ConfigError):
            load_config(project(cfg, {"a.csv": [{"id": "1", "name": "x"}]}))


class AbbreviationTest(unittest.TestCase):
    def test_abbreviations(self):
        t = Text({"abbreviations": {"st": "saint", "co": "company"}})
        self.assertEqual(t.rate(t.prepare("St. Mark's Clinic"), t.prepare("Saint Mark's Clinic")), EXACT)
        self.assertEqual(t.rate(t.prepare("Hearth & Co"), t.prepare("Hearth and Company")), EXACT)


class PrecisionTest(unittest.TestCase):
    def test_wilson_range(self):
        low, high = wilson(18, 19)
        self.assertAlmostEqual(low, 0.754, places=2)
        self.assertAlmostEqual(high, 0.991, places=2)
        self.assertEqual(wilson(0, 0), (0.0, 1.0))

    def test_sample_then_precision(self):
        tmp = Path(tempfile.mkdtemp())
        shutil.copytree(EXAMPLES, tmp / "examples")
        config = tmp / "examples" / "people" / "config.json"
        quiet(["match", "-c", str(config), "-o", str(tmp / "run")])
        code, _ = quiet(["sample", "-c", str(config), "-o", str(tmp / "run"), "--grade", "B", "--size", "3"])
        self.assertEqual(code, 0)
        sheet = tmp / "run" / "sample-B.csv"
        rows = read_csv(sheet)
        self.assertEqual(len(rows), 3)
        self.assertTrue(all(r["grade"] == "B" for r in rows))
        for r, answer in zip(rows, ["match", "no_match", "unsure"]):
            r["decision"], r["reviewer"] = answer, "Tester"
        write_csv(sheet, rows)
        result = precision(sheet)
        self.assertEqual((result["match"], result["no_match"], result["unsure"]), (1, 1, 1))
        self.assertEqual(result["precision"], 0.5)

    def test_answers_need_a_reviewer(self):
        tmp = Path(tempfile.mkdtemp())
        write_csv(tmp / "s.csv", [{"grade": "B", "decision": "match", "reviewer": ""}])
        with self.assertRaises(ConfigError):
            precision(tmp / "s.csv")

    def test_unknown_grade(self):
        tmp = Path(tempfile.mkdtemp())
        quiet(["match", "-c", str(EXAMPLES / "people" / "config.json"), "-o", str(tmp)])
        code, err = quiet(["sample", "-c", str(EXAMPLES / "people" / "config.json"), "-o", str(tmp), "--grade", "Q"])
        self.assertEqual(code, 2)
        self.assertIn("no pairs with grade", err)


if __name__ == "__main__":
    unittest.main()
