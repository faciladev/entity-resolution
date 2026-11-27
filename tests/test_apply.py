import json
import shutil
import tempfile
import unittest
from pathlib import Path

from entityres.cli import main

from .helpers import EXAMPLES, decide_review, read_csv


def quiet(argv):
    import contextlib
    import io
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as err:
        return main(argv), err.getvalue()


class ApplyTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="entityres-apply-"))
        shutil.copytree(EXAMPLES, self.tmp / "examples")
        self.people = self.tmp / "examples" / "people" / "config.json"
        self.products = self.tmp / "examples" / "products" / "config.json"
        self.run_dir = self.tmp / "run"

    def match(self, config):
        return quiet(["match", "-c", str(config), "-o", str(self.run_dir)])

    def apply(self, config, *extra):
        return quiet(["apply", "-c", str(config), "-o", str(self.run_dir), *extra])

    def test_match_exits_1_while_pairs_wait_for_review(self):
        code, _ = self.match(self.people)
        self.assertEqual(code, 1)
        code, _ = self.apply(self.people)
        self.assertEqual(code, 1)   # nothing reviewed yet

    def test_reviewed_link_run(self):
        self.match(self.people)
        decide_review(self.run_dir / "review.csv", {
            ("M-05", "0035g00000A0005AAA"): "match", ("M-05", "0035g00000A0006AAA"): "no_match",
            ("M-04", "0035g00000A0004AAA"): "match", ("M-08", "0035g00000A0009AAA"): "no_match",
            ("M-11", "0035g00000A0004AAA"): "no_match",
        })
        code, _ = self.apply(self.people)
        self.assertEqual(code, 0)
        final = {(r["a_id"], r["b_id"]): r["decided_by"] for r in read_csv(self.run_dir / "final-matches.csv")}
        self.assertEqual(final[("M-05", "0035g00000A0005AAA")], "reviewer: Tester")
        self.assertEqual(final[("M-01", "0035g00000A0001AAA")], "rule A")
        self.assertNotIn(("M-08", "0035g00000A0009AAA"), final)

        plan = read_csv(self.run_dir / "merge-plan.csv")
        self.assertNotIn("value", plan[0])   # values only with --show-values
        okafor_email = next(r for r in plan if r["master_id"] == "0035g00000A0002AAA" and r["field"] == "email")
        self.assertEqual(okafor_email["winner_id"], "0035g00000A0002AAA")   # the later update, across formats
        self.assertEqual(okafor_email["conflict"], "yes")

    def test_audit_is_appended_not_rewritten(self):
        self.match(self.people)
        decide_review(self.run_dir / "review.csv", {("M-04", "0035g00000A0004AAA"): "match"})
        self.apply(self.people)
        first = (self.run_dir / "audit.jsonl").read_text().splitlines()
        self.apply(self.people)
        second = (self.run_dir / "audit.jsonl").read_text().splitlines()
        self.assertEqual(len(second), 2 * len(first))
        entry = json.loads(first[-1])
        self.assertEqual(set(entry), {"at", "run", "a", "b", "decision", "decided_by", "notes"})

    def test_reviewer_name_is_required(self):
        self.match(self.people)
        decide_review(self.run_dir / "review.csv", {("M-04", "0035g00000A0004AAA"): "match"}, reviewer="")
        code, err = self.apply(self.people)
        self.assertEqual(code, 2)
        self.assertIn("reviewer", err)

    def test_one_record_cannot_match_two(self):
        self.match(self.people)
        decide_review(self.run_dir / "review.csv", {
            ("M-05", "0035g00000A0005AAA"): "match", ("M-05", "0035g00000A0006AAA"): "match",
        })
        code, err = self.apply(self.people)
        self.assertEqual(code, 2)
        self.assertIn("only one record", err)

    def test_refuses_changed_inputs(self):
        self.match(self.people)
        crm = self.people.parent / "crm.csv"
        crm.write_text(crm.read_text() + "\n", encoding="utf-8")
        code, err = self.apply(self.people)
        self.assertEqual(code, 2)
        self.assertIn("changed since the match run", err)

    def test_dedupe_groups_and_master(self):
        self.match(self.products)
        decide_review(self.run_dir / "review.csv", {
            ("PR-005", "PR-006"): "match", ("PR-006", "PR-007"): "match", ("PR-005", "PR-007"): "match",
            ("PR-008", "PR-009"): "no_match", ("PR-010", "PR-011"): "match",
        })
        code, _ = self.apply(self.products, "--show-values")
        self.assertEqual(code, 0)
        groups = read_csv(self.run_dir / "groups.csv")
        mug = [g for g in groups if g["record_id"] in ("PR-005", "PR-006", "PR-007")]
        self.assertEqual(len({g["group"] for g in mug}), 1)
        self.assertEqual([g["record_id"] for g in mug if g["master"]], ["PR-005"])   # oldest
        plan = read_csv(self.run_dir / "merge-plan.csv")
        self.assertIn("value", plan[0])

    def test_dedupe_warns_when_a_rejected_pair_ends_up_grouped(self):
        self.match(self.products)
        decide_review(self.run_dir / "review.csv", {
            ("PR-005", "PR-006"): "match", ("PR-006", "PR-007"): "match", ("PR-005", "PR-007"): "no_match",
            ("PR-008", "PR-009"): "no_match", ("PR-010", "PR-011"): "match",
        })
        _, err = self.apply(self.products)
        self.assertIn("PR-005 and PR-007 were judged not to match", err)


if __name__ == "__main__":
    unittest.main()
