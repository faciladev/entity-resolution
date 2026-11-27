"""entityres: match records that share no common id, and decide what to do with them.

  entityres match -c CONFIG -o RUN      find candidates, grade them, write a review sheet
  entityres apply -c CONFIG -o RUN      after review: final matches, merge plan, audit log
  entityres sample -c CONFIG -o RUN --grade G     pairs of one grade for a person to check
  entityres precision -c CONFIG -o RUN --sheet S  how often that grade was right

Exit codes: 0 done, 1 pairs still waiting for review, 2 the inputs don't fit together.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import __version__
from .config import ConfigError, load_config, load_records


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="entityres", description=__doc__.split("\n")[0])
    p.add_argument("--version", action="version", version=f"entityres {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    m = sub.add_parser("match", help="find, grade and decide candidate pairs")
    m.add_argument("--config", "-c", required=True, type=Path)
    m.add_argument("--out", "-o", type=Path, default=Path("entityres-run"), help="run folder (default entityres-run)")

    a = sub.add_parser("apply", help="settle decisions after review and plan the merges")
    a.add_argument("--config", "-c", required=True, type=Path)
    a.add_argument("--out", "-o", type=Path, default=Path("entityres-run"), help="the match run's folder")
    a.add_argument("--review", type=Path, help="the reviewed sheet (default: review.csv in the run folder)")
    a.add_argument("--show-values", action="store_true", help="include surviving values in merge-plan.csv")
    a.add_argument("--force", action="store_true", help="apply even though inputs changed since the match run")

    s = sub.add_parser("sample", help="pick pairs of one grade for a person to check by hand")
    s.add_argument("--config", "-c", required=True, type=Path)
    s.add_argument("--out", "-o", type=Path, default=Path("entityres-run"), help="the match run's folder")
    s.add_argument("--grade", required=True)
    s.add_argument("--size", type=int, default=30, help="pairs to sample (default 30)")
    s.add_argument("--seed", type=int, default=0)

    pr = sub.add_parser("precision", help="measure a grade from a checked sample sheet")
    pr.add_argument("--config", "-c", required=True, type=Path)
    pr.add_argument("--out", "-o", type=Path, default=Path("entityres-run"), help="the match run's folder")
    pr.add_argument("--sheet", required=True, type=Path, help="the checked sample sheet")

    args = p.parse_args(argv)
    try:
        return _run(args)
    except ConfigError as exc:
        print(f"entityres: {exc}", file=sys.stderr)
        return 2


def _run(args) -> int:
    cfg = load_config(args.config)
    if args.command == "precision":
        from .calibrate import describe, precision

        print(describe(precision(args.sheet)))
        return 0

    left = load_records(cfg, "left")
    right = load_records(cfg, "right") if cfg.right else None

    if args.command == "match":
        from .engine import resolve
        from .output import summary, write_match

        result = resolve(cfg, left, right)
        write_match(cfg, result, left, right, args.out)
        print(summary(cfg, result, left, right))
        print(f"report: {args.out / 'report.md'}")
        pending = sum(1 for p in result.pairs if p.decision == "review")
        if pending:
            print(f"review: {args.out / 'review.csv'} ({pending} pairs; it holds real data)")
        return 1 if pending else 0

    if args.command == "apply":
        from .apply import Applied, check_manifest, merge_plan, read_decisions, settle, write_applied

        manifest = check_manifest(cfg, args.out, args.force)
        decisions, pending = read_decisions(cfg, args.out, args.review or args.out / "review.csv")
        groups, warnings = settle(cfg, decisions)
        records = {(r.side, r.id): r for r in left + (right or [])}
        plan = merge_plan(cfg, groups, records)
        applied = Applied(decisions, groups, pending, warnings)
        write_applied(cfg, args.out, manifest, applied, plan, args.show_values)
        for w in warnings:
            print(f"warning: {w}", file=sys.stderr)
        matched = sum(1 for d in decisions if d.decision == "match")
        reviewed = sum(1 for d in decisions if d.decided_by.startswith("reviewer"))
        print(f"{matched} matches ({reviewed} decisions by reviewers), {len(groups)} groups, "
              f"{pending} pairs still waiting for review")
        print(f"merge plan: {args.out / 'merge-plan.csv'}; decisions logged in {args.out / 'audit.jsonl'}")
        return 1 if pending else 0

    if args.command == "sample":
        from .apply import check_manifest
        from .calibrate import sample

        if args.size < 1:
            raise ConfigError("--size must be at least 1")
        check_manifest(cfg, args.out, force=False)
        records = {(r.side, r.id): r for r in left + (right or [])}
        path, n, total = sample(cfg, args.out, records, args.grade, args.size, args.seed)
        print(f"{n} of {total} grade {args.grade} pairs sampled (seed {args.seed})")
        print(f"sheet: {path} (holds real data)")
        print("Answer each with match, no_match or unsure, add your name in reviewer, "
              "then run `entityres precision`.")
        return 0

    raise AssertionError(args.command)
