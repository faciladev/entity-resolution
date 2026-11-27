"""Find candidate pairs, rate them, decide, and refuse to guess.

1. Blocking: only records that share a blocking key are compared at all. A key shared by
   more than `max_block` records (a placeholder email, a catch-all account) is skipped and
   reported, not compared: thousands of records with one value is a data problem to look
   at, not thousands of matches.
2. Each candidate pair gets a level per field (see compare.py) and a score, the sum of the
   field weights for those levels. The score ranks; it doesn't decide.
3. The first rule whose conditions hold gives the pair its grade and decision. With no
   rules, the score thresholds decide.
4. Nothing ambiguous is resolved automatically. In link mode, a record that would match
   more than one record on the other side sends all those pairs to review. In dedupe mode,
   a group formed by chaining (A matches B, B matches C, A and C don't match) goes to review.
"""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone

from .compare import soundex
from .config import Config, Record, Rule


@dataclass
class Pair:
    a: Record
    b: Record
    levels: dict[str, str]
    score: float
    grade: str = ""
    decision: str = "no_match"
    reason: str = ""
    suggestion: str = ""
    flags: list[str] = field(default_factory=list)

    @property
    def key(self) -> tuple[str, str]:
        return (self.a.id, self.b.id)


@dataclass
class Result:
    pairs: list[Pair]
    skipped_blocks: list[tuple[str, int]]          # (blocking key, records sharing it)
    clusters: list[list[str]] = field(default_factory=list)   # dedupe: auto-matched groups


def block_values(record: Record, key: list[tuple[str, str | None]]) -> list[str]:
    """The values this record files under for one blocking key (none if a part is blank)."""
    options: list[list[str]] = []
    for fname, transform in key:
        v = record.values.get(fname)
        if v is None:
            return []
        if transform == "first3":
            options.append([v[:3]])
        elif transform == "soundex":
            options.append([soundex(v)])
        elif transform == "tokens":
            options.append([t for t in v.split() if len(t) > 2] or [v])
        else:
            options.append([v])
    out = [""]
    for opts in options:
        out = [f"{prefix}\x1f{o}" for prefix in out for o in opts]
    return out


def candidate_pairs(cfg: Config, left: list[Record], right: list[Record] | None):
    pairs: set[tuple[int, int]] = set()
    skipped: list[tuple[str, int]] = []
    other = right if right is not None else left
    for key in cfg.blocking:
        label = "+".join(f + (f"~{t}" if t else "") for f, t in key)
        index: dict[str, list[int]] = defaultdict(list)
        for j, rec in enumerate(other):
            for v in set(block_values(rec, key)):
                index[v].append(j)
        for v, members in index.items():
            if len(members) > cfg.max_block:
                skipped.append((label, len(members)))
        for i, rec in enumerate(left):
            for v in set(block_values(rec, key)):
                members = index.get(v, [])
                if len(members) > cfg.max_block:
                    continue
                for j in members:
                    if right is None:
                        if i < j:
                            pairs.add((i, j))
                    else:
                        pairs.add((i, j))
    return sorted(pairs), skipped


def rate(cfg: Config, a: Record, b: Record) -> Pair:
    levels, score = {}, 0.0
    for f in cfg.fields.values():
        level = f.comparator.rate(a.values[f.name], b.values[f.name])
        levels[f.name] = level
        score += f.weights[level]
    return Pair(a, b, levels, score)


def _holds(conds: dict[str, set[str]], levels: dict[str, str]) -> list[bool]:
    return [levels[f] in allowed for f, allowed in conds.items()]


class Uniqueness:
    """How many records on each side carry each combination of values, for `unique` rules."""

    def __init__(self, cfg: Config, left: list[Record], right: list[Record] | None):
        self.counts: dict[tuple, Counter] = {}
        self.cfg, self.left, self.right = cfg, left, right

    def _count(self, names: tuple, side: str) -> Counter:
        key = (names, side)
        if key not in self.counts:
            recs = self.left if side == "left" or self.right is None else self.right
            self.counts[key] = Counter(_combo(r, names) for r in recs)
        return self.counts[key]

    def holds(self, names: list[str], pair: Pair) -> bool:
        """The combination is unique on each side. When deduping, no third record shares it."""
        names = tuple(names)
        ka, kb = _combo(pair.a, names), _combo(pair.b, names)
        if None in (ka, kb):
            return False
        ca, cb = self._count(names, pair.a.side), self._count(names, pair.b.side)
        if self.right is None:
            return ca[ka] - (ka == kb) == 1 and cb[kb] - (ka == kb) == 1
        return ca[ka] == 1 and cb[kb] == 1


def _combo(rec: Record, names: tuple) -> tuple | None:
    vals = tuple(rec.values[n] for n in names)
    return None if None in vals else vals


def rule_applies(rule: Rule, pair: Pair, uniq: Uniqueness | None = None) -> bool:
    if rule.unique and (uniq is None or not uniq.holds(rule.unique, pair)):
        return False
    if rule.all and not all(_holds(rule.all, pair.levels)):
        return False
    if rule.any and not any(_holds(rule.any, pair.levels)):
        return False
    if rule.none and any(_holds(rule.none, pair.levels)):
        return False
    if rule.min_score is not None and pair.score < rule.min_score:
        return False
    return True


def decide(cfg: Config, pair: Pair, uniq: Uniqueness | None = None) -> None:
    for rule in cfg.rules:
        if rule_applies(rule, pair, uniq):
            pair.grade, pair.decision = rule.grade, rule.decision
            pair.reason = f"rule {rule.grade}"
            pair.suggestion = rule.suggest or ""
            return
    if cfg.rules:
        pair.decision, pair.reason = "no_match", "no rule applies"
        return
    t = cfg.thresholds
    if pair.score >= t["match"]:
        pair.decision, pair.reason = "match", f"score {pair.score:g} >= {t['match']}"
    elif pair.score >= t["review"]:
        pair.decision, pair.reason = "review", f"score {pair.score:g} >= {t['review']}"
    else:
        pair.decision, pair.reason = "no_match", f"score {pair.score:g} below {t['review']}"


def resolve(cfg: Config, left: list[Record], right: list[Record] | None) -> Result:
    idx_pairs, skipped = candidate_pairs(cfg, left, right)
    other = right if right is not None else left
    uniq = Uniqueness(cfg, left, right)
    pairs = []
    for i, j in idx_pairs:
        p = rate(cfg, left[i], other[j])
        decide(cfg, p, uniq)
        pairs.append(p)
    result = Result(pairs=pairs, skipped_blocks=sorted(set(skipped)))
    if cfg.mode == "link":
        _one_to_one(pairs)
    else:
        result.clusters = _clusters(pairs)
        _flag_double_inserts(cfg, pairs)
    return result


def _one_to_one(pairs: list[Pair]) -> None:
    matches = [p for p in pairs if p.decision == "match"]
    per_a, per_b = defaultdict(list), defaultdict(list)
    for p in matches:
        per_a[p.a.id].append(p)
        per_b[p.b.id].append(p)
    for group, side in ((per_a, "left"), (per_b, "right")):
        for rid, ps in group.items():
            if len(ps) > 1:
                for p in ps:
                    p.decision = "review"
                    p.reason = f"ambiguous: {side} {rid} matches {len(ps)} records (was {p.reason})"
    # A weaker candidate for a record that already has one clear match is not worth a reviewer's time.
    settled_a = {p.a.id: p for p in pairs if p.decision == "match"}
    settled_b = {p.b.id: p for p in pairs if p.decision == "match"}
    for p in pairs:
        if p.decision != "review" or p.reason.startswith("ambiguous"):
            continue
        winner = settled_a.get(p.a.id) or settled_b.get(p.b.id)
        if winner:
            p.decision = "no_match"
            p.reason = f"{p.reason}; set aside: {winner.a.id} and {winner.b.id} matched at grade {winner.grade or '-'}"


def _clusters(pairs: list[Pair]) -> list[list[str]]:
    parent: dict[str, str] = {}

    def find(x):
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    matched = [p for p in pairs if p.decision == "match"]
    for p in matched:
        parent[find(p.a.id)] = find(p.b.id)
    groups: dict[str, list[str]] = defaultdict(list)
    for x in list(parent):
        groups[find(x)].append(x)

    direct = {frozenset(p.key) for p in matched}
    clusters = []
    for members in groups.values():
        members.sort()
        chained = [
            (x, y) for i, x in enumerate(members) for y in members[i + 1:]
            if frozenset((x, y)) not in direct
        ]
        if chained:
            x, y = chained[0]
            for p in matched:
                if p.a.id in members:
                    p.decision = "review"
                    p.reason = (f"chained group of {len(members)}: {x} and {y} don't match "
                                f"each other directly (was {p.reason})")
        else:
            clusters.append(members)
    return sorted(clusters)


def _flag_double_inserts(cfg: Config, pairs: list[Pair]) -> None:
    col = cfg.left.created
    if not col:
        return
    for p in pairs:
        if p.decision == "no_match":
            continue
        ta, tb = parse_time(p.a.row.get(col)), parse_time(p.b.row.get(col))
        if ta and tb and abs((ta - tb).total_seconds()) <= cfg.double_insert_seconds:
            p.flags.append(f"created {abs((ta - tb).total_seconds()):g}s apart")


def parse_time(raw: str | None) -> datetime | None:
    if not raw:
        return None
    s = raw.strip().replace("Z", "+00:00")
    s = re.sub(r"([+-]\d{2})(\d{2})$", r"\1:\2", s)   # Salesforce writes +0000
    try:
        t = datetime.fromisoformat(s)
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)
