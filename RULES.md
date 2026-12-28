# Rules, and why

Row counts are for the hackathon data. Rules at zero are there for other folders and are shown by `bad-inputs`.

## Removed rows

| Rule | Rows | Why |
|---|---:|---|
| Exact repeat | 1,249 | Every column is equal, so it adds nothing. All are in observations |
| Unknown or missing patient | 0 | Cannot be linked to a person |
| Same patient ID, different details | 0 | First row kept, because both cannot be true |
| Missing, impossible or future date; date before birth | 0 | "Before" and "after" would be wrong |
| Missing code | 0 | We cannot tell what was recorded |
| Missing or non-numeric result | 0 | Nothing to compare |
| Missing or unknown unit | 0 | Guessing a unit can turn a normal result into a high one |
| Implausible value | 0 | For example, an HbA1c of 48 % is really 48 mmol/mol |
| Unreadable line | 0 | Wrong number of columns, broken text or a quote mark that never closes. Only that line is lost |

**Near-repeats are kept.** 8,548 prescriptions share patient, drug and start time with another row but differ
elsewhere. Urine appearance and urine odor share one LOINC code, so removing repeats by code would delete real results.

## Changed values

| Rule | Rows | Why |
|---|---:|---|
| Timestamp cut to calendar date | 1,850,370 | The brief says to use dates as written, so no time zone conversion |
| Generic drug name | 371,210 | Brand, strength, form and salt removed. Combinations keep every ingredient |
| Unit label corrected | 40,186 | See below |
| Description standardized | 15,556 | One name per code |
| Unit spelling | 59 | Such as `[iU]/L` and `U/L`. Capital letters do not matter |
| The word "null" as a unit | 1,539 | Treated as blank |
| Rare text hidden | 2,233 | See Privacy |

**Unit labels that are wrong**
- **Globulin:** 12,773 rows say g/L but hold values of 2.0 to 3.5, which only make sense in g/dL. The label is
  corrected, not the value. A true g/L value (10 or more) would be divided by 10.
- **Total protein:** 12,773 rows say g/dL but hold values near 60 to 80, which only make sense in g/L. Divided by 10.
- **eGFR:** 14,640 rows say mL/min. LOINC 33914-3 is defined per 1.73 m², so only the label changes.

## Kept, but flagged

| Rule | Rows | Why |
|---|---:|---|
| Stop date before start | 70 | The start is still useful, so only the stop date is blanked |
| Dated after death | 2,222 | 1,502 are causes of death, which are normally filed later |
| Creatinine above 25 mg/dL | 119 | Suspicious, but we cannot prove the true unit |
| No visit ID | 69,531 | Not needed for any question |

Blank stop dates mean "still going on". A blank ZIP, maiden name or passport is normal.

## Privacy

- **IDs:** patient, visit, payer, name, address, SSN, licence and passport become keyed codes (HMAC-SHA256).
  A plain hash could be reversed by anyone who can list the original IDs. A keyed one cannot without the key.
- **Dropped:** birthplace, city, county, ZIP, coordinates, race, ethnicity, marital status and costs. No question needs them.
- **Dates:** each patient moves back by their own fixed 30 to 1,824 days in all four files.
- **Age** is calculated before shifting, because leap days could move someone across a birthday.
- **Age 90 and over** is stored as 90, with no birth date.
- **Rare text** shared by fewer than 10 patients is hidden, since notes and heart tracings can identify someone.
- **`removed_rows.csv`** has no patient ID. A line number next to a made-up ID would link the two.

## Several queries that together reveal one person

The danger is subtraction. Ask for tests "after" the first metformin date, then "on or after" it. Both counts can be
large enough to allow, yet the difference may be a handful of people. This is **not coded**. We would add, in this order:

1. **Named users and a query log**, so related questions can be seen together.
2. **An overlap check.** Before answering, compare the matching patients with that user's earlier answers. Refuse if
   the difference in either direction is 1 to 9 people. Compare with the whole population too, which stops "everyone except".
3. **Coarser questions:** fixed age bands and lab limits, so nobody can move a limit in tiny steps.
4. **Consistent noise with a privacy budget** (differential privacy). Checks 1 to 3 fail if two users team up; noise
   does not depend on spotting the pattern. Repeating a question returns the same noisy answer, so averaging does not help.

The cost is that answers become approximate and some honest questions are refused.
