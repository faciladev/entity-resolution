# Examples

Both datasets are made up. Every name, email, phone number and product is invented.

## people: link a legacy membership list to a CRM (link mode)

`legacy.csv` (11 members) against `crm.csv` (11 contacts), with no shared id.

| Legacy | What's going on | Result |
| --- | --- | --- |
| M-01 | Same email, different case; ZIP+4 on one side | match, grade A |
| M-02 | William became Bill; email changed; same phone and birth date | match, grade B |
| M-03 | Mariam typed as Miriam; same phone and birth date | match, grade B |
| M-04 | John Smith, same ZIP, nothing else to go on, and a second John Smith (M-11) in the same ZIP | review, grade D, no suggestion |
| M-05 | The CRM holds David Kim twice | review: ambiguous, both candidates |
| M-06 | Shares an email with her husband in the CRM | no match, grade X |
| M-07 | Birth date with day and month swapped; same phone | match, grade B |
| M-08 | Both sides carry a placeholder email, which is ignored; the name is unique on both sides | review, grade C, suggested match |
| M-09 | Same email | match, grade A |
| M-10 | Not in the CRM; birth date "Spring 1970" can't be read (shown in the coverage table) | no candidate |
| M-11 | The second John Smith | review, grade D, no suggestion |

```
entityres match -c examples/people/config.json -o run-people
```

## products: find duplicates in a catalog (dedupe mode)

| Records | What's going on | Result |
| --- | --- | --- |
| PR-001, PR-002 | Same SKU written differently; name in another word order, "750 ml" against "750ml" | match, grade A |
| PR-003, PR-004 | Identical, created one second apart by an import job | match, flagged as a double insert |
| PR-005, PR-006, PR-007 | 005 matches 006 and 006 matches 007, but 005 and 007 don't match directly. 006's brand is "Hearth and Company", read the same as "Hearth & Co" through an abbreviation. | review: chained group |
| PR-008, PR-009 | One SKU on two different products | review, grade D |
| PR-010, PR-011 | Same lamp, two digits of the SKU swapped | review, grade C |
| PR-012 to PR-014 | SKU "N/A", which is ignored, so they're never matched on it | not compared on SKU |

```
entityres match -c examples/products/config.json -o run-products
```
