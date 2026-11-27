"""What a match run writes.

  pairs.csv      every candidate pair: ids, score, grade, decision, reason and the level of
                 each field. No data values, so it can be shared and kept.
  review.csv     the pairs a person must decide, with both records' values side by side, any
                 suggestion a rule made, and empty decision, reviewer and notes columns.
                 Holds real data.
  outcomes.csv   one row per record: matched, review, ambiguous, no match or no candidate
  matches.csv    pairs matched automatically
  groups.csv     dedupe only: records matched into one group
  report.md      the summary
  manifest.json  when it ran, and a fingerprint of the config and every input, so a later
                 `apply` can refuse to work from files that have changed since
"""
from __future__ import annotations

import csv
import json
import uuid
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from . import __version__
from dataclasses import dataclass

from .config import Config, Record, field_profile, file_hash
from .engine import Pair, Result, parse_time

REVIEW_TAIL = ["decision", "reviewer", "notes"]


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def write_match(cfg: Config, result: Result, left: list[Record], right: list[Record] | None,
                out: Path) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    fields = list(cfg.fields)
    a_label = cfg.left.label
    b_label = cfg.right.label if cfg.right else cfg.left.label

    with (out / "pairs.csv").open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["a_id", "b_id", "score", "grade", "decision", "reason", "suggestion", "flags"] + fields)
        for p in sorted(result.pairs, key=lambda p: (-p.score, p.key)):
            w.writerow([p.a.id, p.b.id, f"{p.score:g}", p.grade, p.decision, p.reason,
                        p.suggestion, "; ".join(p.flags)] + [p.levels[f] for f in fields])

    review = sorted((p for p in result.pairs if p.decision == "review"), key=lambda p: (-p.score, p.key))
    write_sheet(out / "review.csv", cfg, [
        SheetRow(p.a, p.b, f"{p.score:g}", p.grade, p.reason, p.suggestion, "; ".join(p.flags), p.levels)
        for p in review
    ])
    write_outcomes(cfg, result, left, out / "outcomes.csv")

    matches = [p for p in result.pairs if p.decision == "match"]
    with (out / "matches.csv").open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["a_id", "b_id", "grade", "score", "flags"])
        for p in sorted(matches, key=lambda p: p.key):
            w.writerow([p.a.id, p.b.id, p.grade, f"{p.score:g}", "; ".join(p.flags)])

    if cfg.mode == "dedupe":
        with (out / "groups.csv").open("w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["group", "record_id"])
            for n, members in enumerate(result.clusters, 1):
                for rid in members:
                    w.writerow([n, rid])

    manifest = {
        "tool": f"entityres {__version__}",
        "run": uuid.uuid4().hex[:12],
        "at": now(),
        "mode": cfg.mode,
        "config": {"path": str(cfg.path), "sha256": file_hash(cfg.path)},
        "inputs": {
            s.label: {"path": str(s.file), "sha256": file_hash(s.file)}
            for s in (cfg.left, cfg.right) if s
        },
        "counts": dict(Counter(p.decision for p in result.pairs)),
    }
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    (out / "report.md").write_text(_report(cfg, result, left, right, manifest), encoding="utf-8")
    return manifest


@dataclass
class SheetRow:
    a: Record
    b: Record
    score: str
    grade: str
    reason: str
    suggestion: str
    flags: str
    levels: dict[str, str]


def write_sheet(path: Path, cfg: Config, rows: list[SheetRow]) -> None:
    """A sheet for people to decide pairs: both records side by side, decision columns empty."""
    fields = list(cfg.fields)
    a_label = cfg.left.label
    b_label = cfg.right.label if cfg.right else cfg.left.label
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        head = ["a_id", "b_id", "score", "grade", "reason", "flags"]
        for f in fields:
            head += [f"{f} ({a_label})", f"{f} ({b_label})", f"{f} level"]
        w.writerow(head + ["suggestion"] + REVIEW_TAIL)
        for r in rows:
            row = [r.a.id, r.b.id, r.score, r.grade, r.reason, r.flags]
            for f in fields:
                row += [_raw(cfg, r.a, f), _raw(cfg, r.b, f), r.levels.get(f, "")]
            w.writerow(row + [r.suggestion, "", "", ""])


def outcomes(cfg: Config, result: Result, records: list[Record]) -> list[dict[str, str]]:
    """Where each record stands. Link mode lists the left records; dedupe lists every record."""
    by_id: dict[str, list[Pair]] = {}
    for p in result.pairs:
        by_id.setdefault(p.a.id, []).append(p)
        if cfg.mode == "dedupe":
            by_id.setdefault(p.b.id, []).append(p)
    group_of = {rid: n for n, members in enumerate(result.clusters, 1) for rid in members}
    rows = []
    for rec in records:
        ps = by_id.get(rec.id, [])
        others = lambda d: sorted({(p.b.id if p.a.id == rec.id else p.a.id) for p in ps if p.decision == d})
        matched, review = others("match"), others("review")
        if matched:
            outcome = "matched"
        elif any(p.reason.startswith(("ambiguous", "chained")) for p in ps if p.decision == "review"):
            outcome = "ambiguous"
        elif review:
            outcome = "review"
        elif ps:
            outcome = "no_match"
        else:
            outcome = "no_candidate"
        rows.append({
            "id": rec.id, "outcome": outcome, "group": str(group_of.get(rec.id, "")),
            "matched_with": " ".join(matched), "review_with": " ".join(review),
            "grade": " ".join(sorted({p.grade for p in ps if p.decision in ("match", "review") and p.grade})),
        })
    return rows


def write_outcomes(cfg: Config, result: Result, records: list[Record], path: Path) -> None:
    rows = outcomes(cfg, result, records)
    cols = ["id", "outcome"] + (["group"] if cfg.mode == "dedupe" else []) + ["matched_with", "review_with", "grade"]
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def _raw(cfg: Config, rec: Record, fname: str) -> str:
    col = getattr(cfg.fields[fname], rec.side)
    return (rec.row.get(col) or "").strip()


def summary(cfg: Config, result: Result, left, right) -> str:
    c = Counter(p.decision for p in result.pairs)
    if cfg.mode == "link":
        o = Counter(r["outcome"] for r in outcomes(cfg, result, left))
        return (f"{len(left)} {cfg.left.label} records: {o['matched']} matched, "
                f"{o['review'] + o['ambiguous']} to review ({o['ambiguous']} ambiguous), "
                f"{o['no_match'] + o['no_candidate']} with no match in {cfg.right.label}")
    b = baseline(result, len(left))
    return (f"{len(left)} records: {b['groups']} duplicate groups ({b['excess']} extra records, "
            f"{b['rate']:.2%}), {c['review']} pairs to review")


def baseline(result: Result, total: int) -> dict:
    in_groups = sum(len(g) for g in result.clusters)
    excess = sum(len(g) - 1 for g in result.clusters)
    return {"groups": len(result.clusters), "records": in_groups, "excess": excess,
            "rate": excess / total if total else 0.0}


def _report(cfg: Config, result: Result, left, right, manifest) -> str:
    c = Counter(p.decision for p in result.pairs)
    md = [f"# Entity resolution: {cfg.mode}\n",
          f"Run `{manifest['run']}`, {manifest['at']}. Config and inputs are fingerprinted in "
          f"`manifest.json`.\n"]
    md += _coverage(cfg, left, right)
    tally = Counter(r["outcome"] for r in outcomes(cfg, result, left))
    md += ["## Outcomes\n", f"Every {cfg.left.label} record is in exactly one; `outcomes.csv` lists them.\n",
           "| Outcome | Records |", "| --- | ---: |"]
    meaning = {
        "matched": "matched automatically",
        "review": "waiting for a person",
        "ambiguous": "waiting for a person: more than one possible match",
        "no_match": "had candidates, none close enough",
        "no_candidate": "nothing shared a blocking key",
    }
    for o, text in meaning.items():
        md.append(f"| {o}: {text} | {tally.get(o, 0):,} |")
    md.append("")
    if cfg.mode == "link":
        md.append(f"{cfg.right.label} has {len(right):,} records; "
                  f"{len({p.b.id for p in result.pairs if p.decision == 'match'}):,} are matched.\n")
    else:
        b = baseline(result, len(left))
        md += [
            "Duplicate baseline, counting automatic matches only:\n",
            "| | |", "| --- | ---: |",
            f"| Records | {len(left):,} |",
            f"| Duplicate groups | {b['groups']:,} |",
            f"| Records in a group | {b['records']:,} |",
            f"| Extra records (one per group is kept) | {b['excess']:,} |",
            f"| Duplicate rate | {b['rate']:.2%} |",
            f"| Pairs waiting for review | {c['review']:,} |",
            "",
        ]
        flagged = [p for p in result.pairs if p.flags]
        if flagged:
            md.append(f"**{len(flagged)} pair(s) were created within {cfg.double_insert_seconds:g} "
                      f"seconds of each other.** That's usually software inserting twice, not "
                      f"people typing the same record again.")
            if cfg.left.created_by:
                by = Counter(_later(p, cfg).row.get(cfg.left.created_by, "") or "(blank)" for p in flagged)
                md.append(" The later record of each was created by:\n")
                md += ["| Created by | Pairs |", "| --- | ---: |"]
                md += [f"| {who} | {n:,} |" for who, n in by.most_common()]
            md.append("")

    md += ["## Decisions\n", "| Grade | Decision | Pairs |", "| --- | --- | ---: |"]
    by_grade = Counter((p.grade or "-", p.decision) for p in result.pairs)
    for (grade, decision), n in sorted(by_grade.items()):
        md.append(f"| {grade} | {decision} | {n:,} |")
    ambiguous = sum(1 for p in result.pairs if p.reason.startswith("ambiguous"))
    chained = sum(1 for p in result.pairs if p.reason.startswith("chained"))
    if ambiguous:
        md.append(f"\n{ambiguous} pair(s) would have matched but are ambiguous: one record matches "
                  f"several on the other side. They're in review, never decided automatically.")
    if chained:
        md.append(f"\n{chained} pair(s) would have matched but form a chained group, where some "
                  f"members don't match each other directly. They're in review.")
    if result.skipped_blocks:
        md += ["\n## Blocks too big to compare\n",
               f"More than {cfg.max_block} records share these values, so they weren't compared "
               f"with each other. A shared value that common is usually a placeholder or a "
               f"catch-all record: worth looking at, and worth an `ignore` pattern if it's a "
               f"placeholder.\n",
               "| Blocking key | Records sharing one value |", "| --- | ---: |"]
        md += [f"| `{k}` | {n:,} |" for k, n in result.skipped_blocks]
    md.append("\nNext: decide the pairs in `review.csv` (fill in `decision` with `match` or "
              "`no_match`, and `reviewer`), then run `entityres apply`.")
    return "\n".join(md) + "\n"


def _coverage(cfg: Config, left: list[Record], right: list[Record] | None) -> list[str]:
    md = ["## Field coverage\n",
          "How many records have a usable value in each field. A rule can only match on what's "
          "filled, so this is the ceiling on what each rule can find.\n"]
    for label, recs in ((cfg.left.label, left), (cfg.right.label if cfg.right else None, right)):
        if not recs:
            continue
        prof = field_profile(cfg, recs)
        md += [f"{label} ({len(recs):,} records):\n",
               "| Field | Filled | Blank | Ignored | Unreadable |", "| --- | ---: | ---: | ---: | ---: |"]
        for fname, c in prof.items():
            flag = " **check**" if c["unreadable"] else ""
            md.append(f"| `{fname}` | {c['filled']:,} ({c['filled'] / len(recs):.0%}) | {c['blank']:,} | "
                      f"{c['ignored']:,} | {c['unreadable']:,}{flag} |")
        md.append("")
    if any(c["unreadable"] for recs in (left, right) if recs for c in field_profile(cfg, recs).values()):
        md.append("Unreadable values count as missing when matching, so evidence in them is lost. "
                  "Fix them at the source, or set the field's `format` if it's a date.\n")
    return md


def _later(p: Pair, cfg: Config) -> Record:
    col = cfg.left.created
    ta, tb = parse_time(p.a.row.get(col)), parse_time(p.b.row.get(col))
    return p.a if ta and tb and ta > tb else p.b
