# entity-resolution

[![tests](https://github.com/faciladev/entity-resolution/actions/workflows/test.yml/badge.svg)](https://github.com/faciladev/entity-resolution/actions/workflows/test.yml)

Match records that share no common id: a legacy system against Salesforce, two CRMs after a
merger, or one product catalog against itself.

Most matching tools give you a similarity score and a threshold. That's hard to explain to the
person who has to sign off on a merge, and it decides ambiguous cases by picking the highest
number. This tool works differently:

- **Every decision has a reason you can read.** Each field comparison comes out as `exact`,
  `close`, `different` or `missing`. Ordered rules turn those into a grade and a decision:
  "grade B: same last name, close first name, same phone, birth date doesn't disagree". A
  score ranks the candidates, but the rules decide.
- **Nothing ambiguous is decided automatically.** If a record would match two records on the
  other side, both pairs go to a person. Same for a chained group, where A matches B and B
  matches C but A and C don't match each other.
- **Review is part of the process.** Uncertain pairs come out as a sheet with both records
  side by side, plus a suggestion where a rule has one. A person fills in `match` or
  `no_match` and their name. A suggestion is never applied on its own.
- **Grades are measured, not assumed.** Sample a grade, have a person check the pairs, and
  get its precision with a confidence range before letting that grade match automatically.
- **Survivorship rules decide which value wins** when records are merged: the master record's,
  the most recent, the most complete, or the most common.
- **Every decision is logged**, whether a rule or a reviewer made it, in an append-only audit
  file. The run refuses to continue if the input files changed after the review started.

I built the first version of this while moving about 9,000 member profiles into a Salesforce
org that already held some of the same people, with no shared id between the two. Email
matching settled most of them; graded name rules and a person's review settled the rest. The
same approach found duplicates that an integration created in pairs a second apart. This repo
is a clean rewrite for any data, with no client code or data in it. The examples are people
and a product catalog.

## Try it

Python 3.10 or later. No dependencies.

```
git clone https://github.com/faciladev/entity-resolution && cd entity-resolution
pip install .

entityres match -c examples/people/config.json   -o run-people
entityres match -c examples/products/config.json -o run-products
```

```
11 legacy records: 5 matched, 4 to review (1 ambiguous), 2 with no match in Salesforce
14 records: 2 duplicate groups (2 extra records, 14.29%), 5 pairs to review
```

[`examples/README.md`](examples/README.md) explains every record in both examples and what
the tool should do with it.

## The flow

```
entityres match -c config.json -o run      # candidates, grades, decisions, review sheet
# a person fills in run/review.csv: decision (match / no_match) and reviewer
entityres apply -c config.json -o run      # final matches, groups, merge plan, audit log
```

`match` writes:

| File | |
| --- | --- |
| `pairs.csv` | Every pair compared: ids, score, grade, decision, reason, and each field's level. No data values. |
| `review.csv` | The pairs a person must decide, both records' values side by side, with any suggestion. Holds real data. |
| `outcomes.csv` | One row per record: `matched`, `review`, `ambiguous`, `no_match` (had candidates, none close enough) or `no_candidate` |
| `matches.csv` | Pairs matched automatically |
| `groups.csv` | Dedupe only: records matched into one group |
| `report.md` | Field coverage, outcomes, counts by grade and decision, the duplicate baseline, double inserts, skipped blocks |
| `manifest.json` | When it ran, and a SHA-256 fingerprint of the config and each input |

`apply` writes `final-matches.csv` (with who decided each match), `groups.csv`,
`merge-plan.csv`, and appends to `audit.jsonl`. Both commands exit with 1 while pairs are still
waiting for review, so a pipeline can wait for a person.

## Configuration

Link two datasets with `left` and `right`. Find duplicates in one by giving only `left`, with
`column` instead of `left` and `right` on each field.

```json
{
  "left":  {"file": "legacy.csv", "id": "member_id", "label": "legacy", "updated": "updated_at"},
  "right": {"file": "crm.csv", "id": "Id", "label": "Salesforce", "updated": "LastModifiedDate"},
  "fields": {
    "first": {"compare": "name",  "left": "first_name", "right": "FirstName"},
    "last":  {"compare": "name",  "left": "last_name",  "right": "LastName"},
    "email": {"compare": "email", "left": "email",      "right": "Email",
              "ignore": ["@placeholder\\.example$"]},
    "phone": {"compare": "phone", "left": "phone",      "right": "Phone"}
  },
  "blocking": ["email", "phone", "last~soundex+first~first3"],
  "rules": [
    {"grade": "X", "decision": "no_match", "all": {"email": "exact", "first": "different"}},
    {"grade": "A", "decision": "match", "all": {"email": "exact", "first": ["exact", "close"]}},
    {"grade": "B", "decision": "match",
     "all": {"last": ["exact", "close"], "first": ["exact", "close"]}, "any": {"phone": "exact"}}
  ],
  "survivorship": {"master": "right", "default": "master", "fields": {"email": "most_recent"}}
}
```

### Comparisons

| `compare` | For | Close means |
| --- | --- | --- |
| `name` | Given and family names | A nickname (Bill and William), an initial, one typo in a name of five letters or more, or one name inside the other (Mary Ann and Mary). `"nicknames": false` turns the nickname list off. |
| `text` | Organization names, product names, addresses | Most words shared (`close_at`, default 0.75), in any order. Punctuation is ignored, and "750 ml" equals "750ml". `stopwords` lists words to ignore, such as "inc". `abbreviations` reads one word as another, such as `{"st": "saint", "co": "company"}`. |
| `email` | Email addresses | The same name before the @ at another domain, or one typo at the same domain |
| `phone` | Phone numbers | Same last seven digits |
| `date` | Dates (ISO, US month-first, or `format`) | Day and month swapped, or two of year, month and day agree |
| `postal` | Postal codes | Same first three characters. ZIP+4 equals ZIP. |
| `code` | SKUs, part numbers, registration numbers | One typo or one swapped pair |
| `number` | Prices, sizes, amounts | Within `tolerance` (default 0.02, two percent) |
| `exact` | Anything else | Never close |

`ignore` takes regular expressions for values that mean nothing, such as placeholder emails or
"N/A". An ignored value counts as missing.

The report opens with **field coverage** for each side: how many records have a usable value
in each field, and why the rest don't (blank, ignored, or unreadable). An unreadable value,
such as a date in a format the comparison doesn't know, counts as missing when matching, so
any evidence in it is lost. Coverage is also the ceiling on what each rule can find: a rule on
name and postal code can't match records where only a third have both filled.

### Blocking

Comparing every record with every other doesn't scale, so only records sharing a blocking key
are compared. Join fields with `+`, and transform a field with `~first3` (first three
characters), `~soundex` (sounds alike), or `~tokens` (each word separately, for names in any
order). A value shared by more than `max_block` records (default 200) is skipped and listed in
the report. A thousand records with the same email address usually point to a placeholder or a
catch-all record, not a thousand matches.

### Rules

Rules are checked in order, and the first that holds decides. `all` needs every condition,
`any` at least one, and `none` none of them. `min_score` sets a floor. A pair no rule covers is
`no_match`. Without rules, give `thresholds` with `match` and `review` scores instead.

`unique` lists fields whose combined values must appear only once on each side (when
deduping: on no third record). Two records both named John Smith in the same ZIP code are
weaker evidence when a second John Smith lives there too:

```json
{"grade": "C", "decision": "review", "suggest": "match",
 "all": {"last": "exact", "first": ["exact", "close"], "zip": "exact"}, "unique": ["first", "last"]},
{"grade": "D", "decision": "review",
 "all": {"last": "exact", "first": ["exact", "close"], "zip": "exact"}}
```

`suggest` (`match` or `no_match`, on review rules only) pre-fills the reviewer's suggestion
column. The reviewer still decides.

Each field's levels carry weights (default exact 3, close 1, different -2, missing 0, changed
with `weights`). The sum is the score, which orders the review sheet.

### Survivorship

`master` picks the record that survives each group: `right` or `left` when linking, or
`oldest`, `newest` (by the side's `created` column) or `most_complete`. For each field, the
winning value comes from:

| Rule | |
| --- | --- |
| `master` | The master's value, or the most complete if the master's is blank (the default) |
| `most_recent` | The record updated last, by each side's `updated` column. Dates in different formats are compared as dates. |
| `most_complete` | The longest value |
| `most_frequent` | The most common value in the group |
| `left`, `right` | That side's value when it has one |

`merge-plan.csv` lists, for each group and field, the winning record, the rule, and whether
the records disagreed. It holds no values unless you pass `--show-values`.

### Duplicates created in pairs

In dedupe mode, give `left` a `created` column (and optionally `created_by`). Matched or
reviewed pairs created within `double_insert_seconds` (default 5) of each other are flagged,
and the report counts them by who created the later record. Duplicates created a second apart
almost always come from software inserting twice, which is fixed in the integration, not by
merging records.

## Measuring a grade

Before moving a grade from review to automatic matching, check how often it's right:

```
entityres sample    -c config.json -o run --grade C --size 30
# a person answers match, no_match or unsure in run/sample-C.csv, with their name
entityres precision -c config.json -o run --sheet run/sample-C.csv
```

```
Grade C: 30 pairs checked by hand
  same record:      18
  different record: 1
  can't tell:       11
  precision 95% of those decided (95% range 75% to 99%)
  37% couldn't be told apart: the data may not settle this grade either way.
```

The range matters: 18 of 19 from a sample of 30 is encouraging, not proof. So does the "can't
tell" share. A grade where checkers often can't decide is one the data can't settle, and a
rule that splits it further, such as one on middle initials, may help more than a larger sample.

## Tests

```
python -m unittest discover -s tests -t .
```

## License

MIT
