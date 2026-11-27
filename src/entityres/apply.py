"""After review: settle every decision, plan the merges, and log who decided what.

`apply` reads a match run's folder (pairs.csv, review.csv, manifest.json) and writes:

  final-matches.csv  every match, automatic or reviewed, with who decided it
  groups.csv         records that belong together (a pair when linking, a group when deduping)
  merge-plan.csv     for each group and field, which record's value survives and by which rule
  audit.jsonl        one line per decision, appended on every run, never rewritten

It refuses to run if the config or an input file has changed since the match run, because
the decisions were made about the records as they were then.
"""
from __future__ import annotations

import csv
import json
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path

from datetime import date, datetime, timezone

from .config import Config, ConfigError, Record, file_hash
from .engine import parse_time
from .output import now

SURVIVORSHIP_RULES = ("master", "most_complete", "most_recent", "most_frequent", "left", "right")
MASTER_RULES = ("left", "right", "oldest", "newest", "most_complete")


@dataclass
class Decision:
    a: str
    b: str
    decision: str
    decided_by: str
    notes: str = ""


@dataclass
class Applied:
    decisions: list[Decision]
    groups: list[list[str]]
    pending: int
    warnings: list[str]


def check_manifest(cfg: Config, run_dir: Path, force: bool) -> dict:
    try:
        manifest = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ConfigError(f"no manifest.json in {run_dir}: run `entityres match` first") from None
    changed = []
    if file_hash(cfg.path) != manifest["config"]["sha256"]:
        changed.append(str(cfg.path))
    for side in (cfg.left, cfg.right):
        if side and file_hash(side.file) != manifest["inputs"].get(side.label, {}).get("sha256"):
            changed.append(str(side.file))
    if changed and not force:
        raise ConfigError(
            "changed since the match run: " + ", ".join(changed)
            + ". Run `entityres match` again, or pass --force if the change can't affect matching."
        )
    return manifest


def read_decisions(cfg: Config, run_dir: Path, review_path: Path) -> tuple[list[Decision], int]:
    decisions: list[Decision] = []
    with (run_dir / "pairs.csv").open(newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            if row["decision"] == "match":
                decisions.append(Decision(row["a_id"], row["b_id"], "match",
                                          f"rule {row['grade']}" if row["grade"] else row["reason"]))
    pending = 0
    with review_path.open(newline="", encoding="utf-8-sig") as fh:
        for i, row in enumerate(csv.DictReader(fh), start=2):
            d = (row.get("decision") or "").strip().lower().replace(" ", "_")
            who = (row.get("reviewer") or "").strip()
            if not d:
                pending += 1
                continue
            if d not in ("match", "no_match"):
                raise ConfigError(f"{review_path} line {i}: decision must be match or no_match, not {d!r}")
            if not who:
                raise ConfigError(f"{review_path} line {i}: a decision needs the reviewer's name")
            decisions.append(Decision(row["a_id"], row["b_id"], d, f"reviewer: {who}",
                                      (row.get("notes") or "").strip()))
    return decisions, pending


def settle(cfg: Config, decisions: list[Decision]) -> tuple[list[list[str]], list[str]]:
    matches = [d for d in decisions if d.decision == "match"]
    warnings = []
    if cfg.mode == "link":
        per_a, per_b = defaultdict(list), defaultdict(list)
        for d in matches:
            per_a[d.a].append(d)
            per_b[d.b].append(d)
        clashes = [f"{cfg.left.label} {k} matched to {', '.join(x.b for x in v)}" for k, v in per_a.items() if len(v) > 1]
        clashes += [f"{cfg.right.label} {k} matched to {', '.join(x.a for x in v)}" for k, v in per_b.items() if len(v) > 1]
        if clashes:
            raise ConfigError("a record can match only one record on the other side: "
                              + "; ".join(clashes) + ". Correct the review sheet and run apply again.")
        return sorted([d.a, d.b] for d in matches), warnings

    parent: dict[str, str] = {}

    def find(x):
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for d in matches:
        parent[find(d.a)] = find(d.b)
    groups = defaultdict(list)
    for x in list(parent):
        groups[find(x)].append(x)
    direct = {frozenset((d.a, d.b)) for d in matches}
    rejected = {frozenset((d.a, d.b)) for d in decisions if d.decision == "no_match"}
    out = []
    for members in groups.values():
        members.sort()
        for i, x in enumerate(members):
            for y in members[i + 1:]:
                pair = frozenset((x, y))
                if pair in rejected:
                    warnings.append(f"{x} and {y} were judged not to match, but other decisions "
                                    f"put them in one group")
                elif pair not in direct and len(members) > 2:
                    warnings.append(f"{x} and {y} are in one group without a direct decision")
        out.append(members)
    return sorted(out), warnings


# ---------------------------------------------------------------- survivorship

def merge_plan(cfg: Config, groups: list[list[str]], records: dict[tuple[str, str], Record]) -> list[dict]:
    surv = cfg.survivorship
    master_rule = surv.get("master", "right" if cfg.mode == "link" else
                           ("oldest" if cfg.left.created else "most_complete"))
    if master_rule not in MASTER_RULES:
        raise ConfigError(f"survivorship master must be one of {MASTER_RULES}")
    if master_rule in ("left", "right") and cfg.mode != "link":
        raise ConfigError(f"survivorship master {master_rule!r} only applies when linking")
    if master_rule in ("oldest", "newest") and not cfg.left.created:
        raise ConfigError(f"survivorship master {master_rule!r} needs a 'created' column")
    default = surv.get("default", "master")
    field_rules = {f: surv.get("fields", {}).get(f, default) for f in cfg.fields}
    for f, rule in field_rules.items():
        if rule not in SURVIVORSHIP_RULES:
            raise ConfigError(f"survivorship for {f}: rule must be one of {SURVIVORSHIP_RULES}")
        if rule in ("left", "right") and cfg.mode != "link":
            raise ConfigError(f"survivorship for {f}: {rule!r} only applies when linking")

    plan = []
    for n, ids in enumerate(groups, 1):
        recs = [records[("left", ids[0])], records[("right", ids[1])]] if cfg.mode == "link" \
            else [records[("left", i)] for i in ids]
        master = _master(cfg, master_rule, recs)
        for fname, rule in field_rules.items():
            winner = _survivor(cfg, rule, fname, recs, master)
            distinct = {r.values[fname] for r in recs if r.values[fname] is not None}
            plan.append({
                "group": n, "master_id": master.id, "field": fname,
                "winner_id": winner.id if winner else "", "winner_side": winner.side if winner else "",
                "rule": rule, "distinct_values": len(distinct),
                "conflict": "yes" if len(distinct) > 1 else "",
                "value": _raw(cfg, winner, fname) if winner else "",
            })
    return plan


def _raw(cfg: Config, rec: Record, fname: str) -> str:
    return (rec.row.get(getattr(cfg.fields[fname], rec.side)) or "").strip()


def _filled(rec: Record) -> int:
    return sum(v is not None for v in rec.values.values())


def _side_col(cfg: Config, rec: Record, attr: str) -> str | None:
    side = cfg.left if rec.side == "left" else cfg.right
    return getattr(side, attr)


def _master(cfg: Config, rule: str, recs: list[Record]) -> Record:
    if rule in ("left", "right"):
        return next(r for r in recs if r.side == rule)
    if rule == "most_complete":
        return max(recs, key=lambda r: (_filled(r), -recs.index(r)))
    stamped = sorted(recs, key=lambda r: _when(r.row.get(_side_col(cfg, r, "created"))))
    return stamped[0] if rule == "oldest" else stamped[-1]


def _when(raw: str | None) -> datetime:
    """A sortable time from a date or datetime in either system's format; blanks sort first."""
    t = parse_time(raw)
    if t is None and raw:
        try:
            t = datetime.combine(date.fromisoformat(raw.strip()[:10]), datetime.min.time(), timezone.utc)
        except ValueError:
            t = None
    return t or datetime.min.replace(tzinfo=timezone.utc)


def _survivor(cfg: Config, rule: str, fname: str, recs: list[Record], master: Record) -> Record | None:
    have = [r for r in recs if r.values[fname] is not None]
    if not have:
        return None
    if rule == "master":
        return master if master in have else _survivor(cfg, "most_complete", fname, recs, master)
    if rule in ("left", "right"):
        preferred = [r for r in have if r.side == rule]
        return preferred[0] if preferred else have[0]
    if rule == "most_complete":
        return max(have, key=lambda r: (len(_raw(cfg, r, fname)), r is master))
    if rule == "most_frequent":
        counts = Counter(r.values[fname] for r in have)
        top = max(counts.values())
        tied = [r for r in have if counts[r.values[fname]] == top]
        return master if master in tied else tied[0]
    if rule == "most_recent":
        dated = [r for r in have if _side_col(cfg, r, "updated")]
        if not dated:
            return master if master in have else have[0]
        return max(dated, key=lambda r: _when(r.row.get(_side_col(cfg, r, "updated"))))
    raise AssertionError(rule)


# ---------------------------------------------------------------- writing

def write_applied(cfg: Config, run_dir: Path, manifest: dict, applied: Applied, plan: list[dict],
                  show_values: bool) -> None:
    with (run_dir / "final-matches.csv").open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["a_id", "b_id", "decided_by", "notes"])
        for d in sorted((d for d in applied.decisions if d.decision == "match"), key=lambda d: (d.a, d.b)):
            w.writerow([d.a, d.b, d.decided_by, d.notes])

    with (run_dir / "groups.csv").open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["group", "record_id", "side", "master"])
        masters = {row["group"]: (row["master_id"]) for row in plan}
        for n, ids in enumerate(applied.groups, 1):
            sides = ["left", "right"] if cfg.mode == "link" else ["left"] * len(ids)
            for rid, side in zip(ids, sides):
                w.writerow([n, rid, side, "yes" if masters.get(n) == rid else ""])

    cols = ["group", "master_id", "field", "winner_id", "winner_side", "rule", "distinct_values", "conflict"]
    with (run_dir / "merge-plan.csv").open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=cols + (["value"] if show_values else []), extrasaction="ignore")
        w.writeheader()
        w.writerows(plan)

    at = now()
    with (run_dir / "audit.jsonl").open("a", encoding="utf-8") as fh:
        for d in applied.decisions:
            fh.write(json.dumps({
                "at": at, "run": manifest["run"], "a": d.a, "b": d.b,
                "decision": d.decision, "decided_by": d.decided_by, "notes": d.notes,
            }) + "\n")
