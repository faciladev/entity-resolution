"""Measure how often a grade is right before trusting it.

A rule that sends pairs to review costs a person's time on every pair. A rule that matches
automatically costs a wrong merge whenever it's wrong. Moving a grade from one to the other
should rest on a measurement, not on how plausible the rule sounds:

    entityres sample    -c config.json -o run --grade C --size 30
    # a person checks run/sample-C.csv: match, no_match or unsure, and their name
    entityres precision -c config.json -o run --sheet run/sample-C.csv

`precision` reports how many of the checked pairs were the same record, with a 95% range:
with 30 pairs, "18 of 19" is encouraging but not proof. Unsure answers are counted but left
out of the rate, and their share matters as much as the rate does: a grade where reviewers
often can't tell is a grade the data can't settle.
"""
from __future__ import annotations

import csv
import math
import random
from collections import Counter
from pathlib import Path

from .config import Config, ConfigError, Record
from .output import SheetRow, write_sheet

ANSWERS = ("match", "no_match", "unsure")


def sample(cfg: Config, run_dir: Path, records: dict[tuple[str, str], Record], grade: str,
           size: int, seed: int) -> tuple[Path, int, int]:
    fields = list(cfg.fields)
    with (run_dir / "pairs.csv").open(newline="", encoding="utf-8") as fh:
        rows = [r for r in csv.DictReader(fh) if r["grade"] == grade]
    if not rows:
        raise ConfigError(f"no pairs with grade {grade!r} in {run_dir / 'pairs.csv'}")
    picked = random.Random(seed).sample(rows, min(size, len(rows)))
    b_side = "right" if cfg.mode == "link" else "left"
    sheet = [
        SheetRow(records[("left", r["a_id"])], records[(b_side, r["b_id"])], r["score"], r["grade"],
                 f"{r['reason']} (decided: {r['decision']})", "", r["flags"], {f: r[f] for f in fields})
        for r in picked
    ]
    path = run_dir / f"sample-{grade}.csv"
    write_sheet(path, cfg, sheet)
    return path, len(picked), len(rows)


def wilson(successes: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n == 0:
        return 0.0, 1.0
    p = successes / n
    centre = (p + z * z / (2 * n)) / (1 + z * z / n)
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return max(0.0, centre - half), min(1.0, centre + half)


def precision(sheet: Path) -> dict:
    try:
        with sheet.open(newline="", encoding="utf-8-sig") as fh:
            rows = list(csv.DictReader(fh))
    except FileNotFoundError:
        raise ConfigError(f"no sheet at {sheet}") from None
    answers: Counter = Counter()
    grades = set()
    for i, r in enumerate(rows, start=2):
        d = (r.get("decision") or "").strip().lower().replace(" ", "_")
        if not d:
            answers["unchecked"] += 1
            continue
        if d not in ANSWERS:
            raise ConfigError(f"{sheet} line {i}: answer match, no_match or unsure, not {d!r}")
        if not (r.get("reviewer") or "").strip():
            raise ConfigError(f"{sheet} line {i}: an answer needs the reviewer's name")
        answers[d] += 1
        grades.add(r.get("grade", ""))
    decided = answers["match"] + answers["no_match"]
    low, high = wilson(answers["match"], decided)
    return {
        "grade": ", ".join(sorted(grades)) or "?", "checked": decided + answers["unsure"],
        "match": answers["match"], "no_match": answers["no_match"], "unsure": answers["unsure"],
        "unchecked": answers["unchecked"],
        "precision": answers["match"] / decided if decided else None, "low": low, "high": high,
    }


def describe(r: dict) -> str:
    lines = [f"Grade {r['grade']}: {r['checked']} pairs checked by hand"]
    if r["precision"] is None:
        lines.append("  No pair was answered match or no_match, so there's nothing to measure yet.")
    else:
        lines.append(f"  same record:      {r['match']}")
        lines.append(f"  different record: {r['no_match']}")
        lines.append(f"  can't tell:       {r['unsure']}")
        lines.append(f"  precision {r['precision']:.0%} of those decided "
                     f"(95% range {r['low']:.0%} to {r['high']:.0%})")
        if r["unsure"]:
            lines.append(f"  {r['unsure'] / r['checked']:.0%} couldn't be told apart: the data may not "
                         f"settle this grade either way.")
    if r["unchecked"]:
        lines.append(f"  {r['unchecked']} rows not answered yet.")
    return "\n".join(lines)
