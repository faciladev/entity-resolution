"""Field comparisons. Each one cleans a raw value, then rates a pair of values.

A comparison never returns a bare similarity number. It returns one of four levels, because
rules and reviewers both need to say *how* two values agree, not how much:

  exact      the same once formatting is set aside (case, spacing, punctuation, ZIP+4)
  close      probably the same, with a known kind of difference (a typo, a nickname, an
             initial, day and month swapped, the same email name at another domain)
  different  not the same
  missing    blank on at least one side, so the field says nothing either way
"""
from __future__ import annotations

import re
import unicodedata
from datetime import date, datetime

EXACT, CLOSE, DIFFERENT, MISSING = "exact", "close", "different", "missing"
LEVELS = (EXACT, CLOSE, DIFFERENT, MISSING)


# ---------------------------------------------------------------- string measures

def jaro_winkler(a: str, b: str) -> float:
    if a == b:
        return 1.0
    if not a or not b:
        return 0.0
    window = max(len(a), len(b)) // 2 - 1
    a_hit, b_hit = [False] * len(a), [False] * len(b)
    matches = 0
    for i, ch in enumerate(a):
        for j in range(max(0, i - window), min(len(b), i + window + 1)):
            if not b_hit[j] and b[j] == ch:
                a_hit[i] = b_hit[j] = True
                matches += 1
                break
    if not matches:
        return 0.0
    a_m = [c for c, h in zip(a, a_hit) if h]
    b_m = [c for c, h in zip(b, b_hit) if h]
    transpositions = sum(x != y for x, y in zip(a_m, b_m)) / 2
    jaro = (matches / len(a) + matches / len(b) + (matches - transpositions) / matches) / 3
    prefix = 0
    for x, y in zip(a[:4], b[:4]):
        if x != y:
            break
        prefix += 1
    return jaro + prefix * 0.1 * (1 - jaro)


def edit_distance(a: str, b: str) -> int:
    """Levenshtein distance, counting a swap of two neighbours as one edit."""
    prev2, prev = None, list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i] + [0] * len(b)
        for j, cb in enumerate(b, 1):
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb))
            if prev2 is not None and i > 1 and j > 1 and ca == b[j - 2] and a[i - 2] == cb:
                cur[j] = min(cur[j], prev2[j - 2] + 1)
        prev2, prev = prev, cur
    return prev[-1]


def fold(s: str) -> str:
    """Lowercase, accents removed."""
    s = unicodedata.normalize("NFKD", s)
    return "".join(c for c in s if not unicodedata.combining(c)).casefold()


def words(s: str) -> str:
    s = fold(s).replace("&", " and ")
    return " ".join(re.sub(r"[^\w\s]", " ", s).replace("_", " ").split())


def soundex(s: str) -> str:
    s = re.sub(r"[^a-z]", "", fold(s))
    if not s:
        return ""
    codes = {c: d for d, letters in
             {"1": "bfpv", "2": "cgjkqsxz", "3": "dt", "4": "l", "5": "mn", "6": "r"}.items()
             for c in letters}
    out, last = s[0].upper(), codes.get(s[0], "")
    for c in s[1:]:
        code = codes.get(c, "")
        if code and code != last:
            out += code
        if c not in "hw":
            last = code
    return (out + "000")[:4]


# ---------------------------------------------------------------- comparators

class Comparator:
    """Base: exact comparison of cleaned text."""
    kind = "exact"

    def __init__(self, options: dict | None = None):
        self.options = options or {}

    def prepare(self, raw: str | None) -> str | None:
        if raw is None:
            return None
        s = " ".join(fold(str(raw)).split())
        return s or None

    def compare(self, a: str, b: str) -> str:
        return EXACT if a == b else DIFFERENT

    def rate(self, a: str | None, b: str | None) -> str:
        if a is None or b is None:
            return MISSING
        return self.compare(a, b)


NICKNAMES = [
    {"william", "bill", "will", "billy", "liam"}, {"robert", "bob", "rob", "bobby", "bert"},
    {"richard", "rick", "dick", "rich"}, {"elizabeth", "liz", "beth", "betty", "eliza", "lisa"},
    {"margaret", "maggie", "peggy", "meg", "marge"}, {"katherine", "catherine", "kate", "kathy", "cathy", "katie"},
    {"james", "jim", "jimmy", "jamie"}, {"john", "jack", "johnny"}, {"joseph", "joe", "joey"},
    {"michael", "mike", "mick"}, {"thomas", "tom", "tommy"}, {"charles", "charlie", "chuck"},
    {"edward", "ed", "eddie", "ted", "ned"}, {"anthony", "tony"}, {"daniel", "dan", "danny"},
    {"david", "dave"}, {"steven", "stephen", "steve"}, {"christopher", "chris"},
    {"patricia", "pat", "patty", "trish"}, {"jennifer", "jen", "jenny"},
    {"deborah", "debra", "deb", "debbie"}, {"susan", "sue", "susie"}, {"rebecca", "becky"},
    {"samuel", "sam"}, {"samantha", "sam"}, {"benjamin", "ben"}, {"alexander", "alex"},
    {"alexandra", "alex", "sandra"}, {"andrew", "andy", "drew"}, {"nicholas", "nick"},
    {"matthew", "matt"}, {"timothy", "tim"}, {"gregory", "greg"}, {"jonathan", "jon"},
    {"abigail", "abby"}, {"victoria", "vicky", "tori"}, {"theodore", "theo", "ted"},
]
_NICK = {}
for group in NICKNAMES:
    for n in group:
        _NICK.setdefault(n, set()).update(group)


class Name(Comparator):
    """A person's given or family name. Close: nickname, initial, a typo (one letter in a name
    of five or more), or one name inside the other ("Mary Ann" and "Mary"). Set "nicknames": false to turn the nickname list off."""
    kind = "name"

    def prepare(self, raw):
        if raw is None:
            return None
        return words(str(raw)).replace("-", " ") or None

    def compare(self, a, b):
        if a == b:
            return EXACT
        ta, tb = set(a.split()), set(b.split())
        if ta <= tb or tb <= ta:
            return CLOSE
        if self.options.get("nicknames", True) and (_NICK.get(a, set()) & {b}):
            return CLOSE
        if (len(a) == 1 and b.startswith(a)) or (len(b) == 1 and a.startswith(b)):
            return CLOSE
        if min(len(a), len(b)) >= 4 and jaro_winkler(a, b) >= self.options.get("close_at", 0.92):
            return CLOSE
        if min(len(a), len(b)) >= 5 and edit_distance(a, b) <= 1:
            return CLOSE
        return DIFFERENT


class Text(Comparator):
    """Free text: organization names, product names, addresses. Word order and punctuation
    don't matter. Close: most words shared, or a small typo. Options: "stopwords" (words to
    ignore, such as "inc" or "the"), "abbreviations" (words to read as another, such as
    {"st": "saint", "univ": "university"}), "close_at" (share of words in common, default 0.75)."""
    kind = "text"

    def prepare(self, raw):
        if raw is None:
            return None
        stop = {fold(w) for w in self.options.get("stopwords", [])}
        abbr = {fold(k): words(v) for k, v in self.options.get("abbreviations", {}).items()}
        text = " ".join(abbr.get(t, t) for t in words(str(raw)).split())
        # "750 ml" and "750ml" are the same size.
        text = re.sub(r"\b(\d+(?:\.\d+)?) (ml|l|g|kg|oz|lb|lbs|cm|mm|m|in|ft|pack|pk|ct)\b", r"\1\2", text)
        tokens = [t for t in text.split() if t not in stop]
        return " ".join(sorted(tokens)) or None

    def compare(self, a, b):
        if a == b:
            return EXACT
        ta, tb = set(a.split()), set(b.split())
        overlap = len(ta & tb) / len(ta | tb)
        if overlap >= self.options.get("close_at", 0.75):
            return CLOSE
        if jaro_winkler(a, b) >= 0.95:
            return CLOSE
        return DIFFERENT


class Email(Comparator):
    """Close: the same name before the @ at another domain, or one typo with the same domain."""
    kind = "email"

    def prepare(self, raw):
        if raw is None:
            return None
        s = str(raw).strip().lower()
        return s if "@" in s else None

    def compare(self, a, b):
        if a == b:
            return EXACT
        (la, _, da), (lb, _, db) = a.partition("@"), b.partition("@")
        if la == lb and len(la) >= self.options.get("min_name", 5):
            return CLOSE
        if da == db and edit_distance(la, lb) <= 1:
            return CLOSE
        return DIFFERENT


class Phone(Comparator):
    """Digits only; a leading country code 1 on an 11-digit number is dropped. Close: the last
    seven digits agree (same line, different or missing area code)."""
    kind = "phone"

    def prepare(self, raw):
        if raw is None:
            return None
        d = re.sub(r"\D", "", str(raw))
        if len(d) == 11 and d.startswith("1"):
            d = d[1:]
        return d if len(d) >= 7 else None

    def compare(self, a, b):
        if a == b:
            return EXACT
        return CLOSE if a[-7:] == b[-7:] else DIFFERENT


class Date(Comparator):
    """Dates in ISO or US month-first form, or "format". Close: day and month swapped, or
    two of year, month and day agree (a typo in one)."""
    kind = "date"
    FORMATS = ("%Y-%m-%d", "%m/%d/%Y", "%Y/%m/%d", "%m-%d-%Y", "%d-%b-%Y", "%b %d, %Y")

    def prepare(self, raw):
        if raw is None or not str(raw).strip():
            return None
        s = str(raw).strip()
        # ISO dates are unambiguous, so they're read even when a "format" is given.
        formats = [self.options["format"], "%Y-%m-%d"] if "format" in self.options else self.FORMATS
        if re.match(r"^\d{4}-\d{2}-\d{2}[T ]", s):
            s = s[:10]
        for f in formats:
            try:
                return datetime.strptime(s, f).date().isoformat()
            except ValueError:
                continue
        return None

    def compare(self, a, b):
        if a == b:
            return EXACT
        da, db = date.fromisoformat(a), date.fromisoformat(b)
        if (da.year, da.month, da.day) == (db.year, db.day, db.month):
            return CLOSE
        same = (da.year == db.year) + (da.month == db.month) + (da.day == db.day)
        return CLOSE if same == 2 else DIFFERENT


class Postal(Comparator):
    """Postal codes. US ZIP and ZIP+4 compare on the first five digits. Close: same first three
    characters (the same area)."""
    kind = "postal"

    def prepare(self, raw):
        if raw is None:
            return None
        s = re.sub(r"[^0-9A-Za-z]", "", str(raw)).upper()
        if s.isdigit() and len(s) in (5, 9):
            s = s[:5]
        return s or None

    def compare(self, a, b):
        if a == b:
            return EXACT
        return CLOSE if len(a) >= 3 and a[:3] == b[:3] else DIFFERENT


class Code(Comparator):
    """Identifiers: SKUs, part numbers, registration or tax numbers. Letters and digits only,
    case ignored. Close: one typo or swapped pair in a code of four or more characters."""
    kind = "code"

    def prepare(self, raw):
        if raw is None:
            return None
        return re.sub(r"[^0-9A-Za-z]", "", str(raw)).upper() or None

    def compare(self, a, b):
        if a == b:
            return EXACT
        if min(len(a), len(b)) >= 4 and edit_distance(a, b) <= 1:
            return CLOSE
        return DIFFERENT


class Number(Comparator):
    """Numbers such as prices or sizes. Close: within "tolerance" of each other, as a share of
    the larger (default 0.02, two percent)."""
    kind = "number"

    def prepare(self, raw):
        if raw is None:
            return None
        try:
            return repr(float(re.sub(r"[,$£€\s]", "", str(raw))))
        except ValueError:
            return None

    def compare(self, a, b):
        x, y = float(a), float(b)
        if x == y:
            return EXACT
        if abs(x - y) <= self.options.get("tolerance", 0.02) * max(abs(x), abs(y)):
            return CLOSE
        return DIFFERENT


COMPARATORS = {c.kind: c for c in (Comparator, Name, Text, Email, Phone, Date, Postal, Code, Number)}
