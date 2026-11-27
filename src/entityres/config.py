"""The config file, and the records it describes.

Link two datasets (each record of `left` against the records of `right`):

    {
      "left":  {"file": "legacy.csv", "id": "member_id", "label": "legacy"},
      "right": {"file": "crm.csv",    "id": "Id",        "label": "Salesforce"},
      "fields": {
        "email": {"compare": "email", "left": "email",      "right": "Email"},
        "first": {"compare": "name",  "left": "first_name", "right": "FirstName"},
        "last":  {"compare": "name",  "left": "last_name",  "right": "LastName"}
      },
      "blocking": ["email", "last+first~first3"],
      "rules": [
        {"grade": "A", "decision": "match", "all": {"email": "exact", "first": ["exact", "close"]}}
      ]
    }

Find duplicates within one dataset: give only `left`, and `column` for each field.

Paths are relative to the config file.
"""
from __future__ import annotations

import csv
import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from .compare import COMPARATORS, LEVELS, Comparator

DEFAULT_WEIGHTS = {"exact": 3, "close": 1, "different": -2, "missing": 0}
DECISIONS = ("match", "review", "no_match")
BLOCK_TRANSFORMS = ("first3", "soundex", "tokens")


class ConfigError(Exception):
    """The config or the input files don't fit together. Nothing was matched."""


@dataclass
class FieldSpec:
    name: str
    comparator: Comparator
    left: str
    right: str | None
    weights: dict[str, float]
    ignore: list[re.Pattern]


@dataclass
class Side:
    label: str
    file: Path
    id: str
    created: str | None = None
    created_by: str | None = None
    updated: str | None = None


@dataclass
class Rule:
    grade: str
    decision: str
    all: dict[str, set[str]] = field(default_factory=dict)
    any: dict[str, set[str]] = field(default_factory=dict)
    none: dict[str, set[str]] = field(default_factory=dict)
    min_score: float | None = None
    unique: list[str] = field(default_factory=list)
    suggest: str | None = None


@dataclass
class Config:
    path: Path
    left: Side
    right: Side | None
    fields: dict[str, FieldSpec]
    blocking: list[list[tuple[str, str | None]]]
    rules: list[Rule]
    thresholds: dict[str, float]
    max_block: int
    double_insert_seconds: float
    survivorship: dict

    @property
    def mode(self) -> str:
        return "link" if self.right else "dedupe"


@dataclass
class Record:
    id: str
    side: str                       # "left" or "right"
    row: dict[str, str]
    values: dict[str, str | None]   # field -> cleaned value, None when blank or ignored


def load_config(path: str | Path) -> Config:
    path = Path(path)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ConfigError(f"no config file at {path}") from None
    except json.JSONDecodeError as e:
        raise ConfigError(f"{path} is not valid JSON: {e}") from None
    base = path.parent

    def side(key: str) -> Side | None:
        s = data.get(key)
        if s is None:
            return None
        for k in ("file", "id"):
            if k not in s:
                raise ConfigError(f"{key}: missing {k!r}")
        return Side(
            label=s.get("label", key), file=base / s["file"], id=s["id"],
            created=s.get("created"), created_by=s.get("created_by"), updated=s.get("updated"),
        )

    left, right = side("left"), side("right")
    if left is None:
        raise ConfigError("the config needs 'left' (and 'right' to link two datasets)")

    fields = {}
    for name, spec in (data.get("fields") or {}).items():
        kind = spec.get("compare", "exact")
        if kind not in COMPARATORS:
            raise ConfigError(f"field {name}: unknown compare {kind!r}; use one of {sorted(COMPARATORS)}")
        lcol = spec.get("left", spec.get("column"))
        rcol = spec.get("right", spec.get("column")) if right else None
        if not lcol or (right and not rcol):
            raise ConfigError(f"field {name}: give 'column', or 'left' and 'right'")
        weights = {**DEFAULT_WEIGHTS, **spec.get("weights", {})}
        if set(weights) - set(LEVELS):
            raise ConfigError(f"field {name}: weights take {', '.join(LEVELS)}")
        try:
            ignore = [re.compile(p, re.I) for p in spec.get("ignore", [])]
        except re.error as e:
            raise ConfigError(f"field {name}: bad ignore pattern: {e}") from None
        options = {k: v for k, v in spec.items()
                   if k not in ("compare", "left", "right", "column", "weights", "ignore")}
        fields[name] = FieldSpec(name, COMPARATORS[kind](options), lcol, rcol, weights, ignore)
    if not fields:
        raise ConfigError("the config has no fields")

    blocking = []
    for key in data.get("blocking") or []:
        parts = []
        for part in key.split("+"):
            fname, _, transform = part.strip().partition("~")
            if fname not in fields:
                raise ConfigError(f"blocking key {key!r}: no field {fname!r}")
            if transform and transform not in BLOCK_TRANSFORMS:
                raise ConfigError(f"blocking key {key!r}: transform must be one of {BLOCK_TRANSFORMS}")
            parts.append((fname, transform or None))
        blocking.append(parts)
    if not blocking:
        raise ConfigError("the config needs at least one blocking key: comparing every record "
                          "with every other doesn't scale")

    rules = []
    for i, r in enumerate(data.get("rules") or [], 1):
        if r.get("decision") not in DECISIONS:
            raise ConfigError(f"rule {i}: decision must be one of {DECISIONS}")
        rule = Rule(grade=str(r.get("grade", i)), decision=r["decision"], min_score=r.get("min_score"))
        unique = r.get("unique") or []
        unique = [unique] if isinstance(unique, str) else list(unique)
        for fname in unique:
            if fname not in fields:
                raise ConfigError(f"rule {rule.grade}: unique names no field {fname!r}")
        rule.unique = unique
        if "suggest" in r:
            if r["suggest"] not in ("match", "no_match"):
                raise ConfigError(f"rule {rule.grade}: suggest must be match or no_match")
            if rule.decision != "review":
                raise ConfigError(f"rule {rule.grade}: only a review rule can suggest")
            rule.suggest = r["suggest"]
        for clause in ("all", "any", "none"):
            conds = {}
            for fname, levels in (r.get(clause) or {}).items():
                if fname not in fields:
                    raise ConfigError(f"rule {rule.grade}: no field {fname!r}")
                levels = {levels} if isinstance(levels, str) else set(levels)
                if levels - set(LEVELS):
                    raise ConfigError(f"rule {rule.grade}: levels are {', '.join(LEVELS)}")
                conds[fname] = levels
            setattr(rule, clause, conds)
        rules.append(rule)

    thresholds = data.get("thresholds") or {}
    if not rules and not {"match", "review"} <= set(thresholds):
        raise ConfigError("give either 'rules', or 'thresholds' with 'match' and 'review' scores")

    return Config(
        path=path, left=left, right=right, fields=fields, blocking=blocking, rules=rules,
        thresholds=thresholds, max_block=int(data.get("max_block", 200)),
        double_insert_seconds=float(data.get("double_insert_seconds", 5)),
        survivorship=data.get("survivorship") or {},
    )


def read_rows(side: Side) -> list[dict[str, str]]:
    try:
        with side.file.open(newline="", encoding="utf-8-sig") as fh:
            return list(csv.DictReader(fh))
    except FileNotFoundError:
        raise ConfigError(f"no CSV at {side.file}") from None


def load_records(cfg: Config, which: str) -> list[Record]:
    side = cfg.left if which == "left" else cfg.right
    rows = read_rows(side)
    header = set(rows[0]) if rows else set()
    needed = {side.id} | {getattr(f, which) for f in cfg.fields.values()}
    needed |= {c for c in (side.created, side.created_by, side.updated) if c}
    missing = needed - header
    if rows and missing:
        raise ConfigError(f"{side.file} is missing column(s): {', '.join(sorted(missing))}")

    records, seen = [], set()
    for i, row in enumerate(rows, start=2):
        rid = (row.get(side.id) or "").strip()
        if not rid:
            raise ConfigError(f"{side.file} line {i}: no {side.id}")
        if rid in seen:
            raise ConfigError(f"{side.file}: id {rid} appears twice; ids must be unique")
        seen.add(rid)
        values = {}
        for f in cfg.fields.values():
            raw = row.get(getattr(f, which))
            if raw is not None and any(p.search(raw.strip()) for p in f.ignore):
                raw = None
            values[f.name] = f.comparator.prepare(raw)
        records.append(Record(rid, which, row, values))
    return records


def field_profile(cfg: Config, records: list[Record]) -> dict[str, dict[str, int]]:
    """Per field: how many records have a usable value, and why the rest don't.

      filled      usable for matching
      blank       empty in the source
      ignored     matched an `ignore` pattern (a placeholder, "N/A")
      unreadable  has a value the comparison can't read, such as a date in an unknown format.
                  It counts as missing in matching, so it's worth fixing at the source.
    """
    out = {}
    for f in cfg.fields.values():
        counts = {"filled": 0, "blank": 0, "ignored": 0, "unreadable": 0}
        for rec in records:
            raw = (rec.row.get(getattr(f, rec.side)) or "").strip()
            if rec.values[f.name] is not None:
                counts["filled"] += 1
            elif not raw:
                counts["blank"] += 1
            elif any(p.search(raw) for p in f.ignore):
                counts["ignored"] += 1
            else:
                counts["unreadable"] += 1
        out[f.name] = counts
    return out


def file_hash(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()
