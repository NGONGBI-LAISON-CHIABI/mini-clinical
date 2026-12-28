# Design, limits and AI log

**Answer: 66 patients.** A separate plain Python calculation on the raw files, without date shifting, also gives 66.

## Design

Load → clean → replace identities → check → publish. DuckDB does the heavy work, so the 340 MB runs on a laptop with
no server. Three ideas shape it:

1. **Nothing disappears quietly.** Rows are counted while reading the original file, and must equal rows kept plus
   rows removed, or the run stops. A damaged line costs only itself.
2. **Units are judged by size as well as label.** Two lab tests carry the wrong unit label in about 12,800 rows each.
   Trusting the label would make those results ten times too small or too large.
3. **Raw data never reaches the output folder.** It sits in a temporary folder that is deleted. The new dataset
   replaces the old one only after every check passes.

**Query service.** Questions are structured, not free SQL, so a caller cannot request a record. Counts of 0 to 9 and
unknown codes get the same refusal. "Equals" is not offered for lab values, because it singles people out.

**Bonus: date shifting.** Each patient's dates move by their own fixed amount in all four files.

**Bonus: our own feature, a self-audit.** After building the dataset, the pipeline acts as an attacker. It searches
the output for about 246,000 original identifiers and names, and publishes nothing if it finds one. The idea came from
secret scanners that block a code commit containing a password.

## Limits

- Several allowed queries can still be combined to reveal a small group. RULES.md explains the defence.
- Someone who knows a patient's exact gaps between visits could recognise the pattern, so the dataset file should stay
  with the data team. Researchers should only get the query service.
- For someone aged 90 or over, earlier ages and dates in the file still hint at their true age.
- The service has no login and only listens on this computer.
- Unusual drug names in another folder may need a line in `reference/brand_names.csv`.
- A lab test we have no reference for uses the most common unit in that folder, and the report says so.
- Calendar questions ("in 2015") are not offered, because dates are shifted.

## Left out, and why

- **Login, query log and overlap check:** explained in writing, as the brief allows.
- **Charts:** the page shows counts and data quality only. Correctness and privacy carry more points.
- **Merging different codes for the same test** (such as two glucose codes): this needs clinical review.

## AI log

**Used for:** Claude read the brief, profiled the data, wrote the code, tests and documents, and ran the checks.

**What it got wrong**
- It first listed globulin as the only mislabelled unit. Reviewing every test's range later showed total protein too.
- It showed step-by-step patient counts whose difference revealed a group of under 10. The product has no such table.
- Its first self-audit matched single surnames, which could have blocked a safe run. It now looks for full names.
- Its first runs failed on a reserved word in SQL, a missing package and an ambiguous column name.
- Its first loader lost good rows after an unclosed quote mark, and the row check missed it. It also missed names like
  "metformin ER". The real data has neither, so the answer stayed 66. Both are fixed and tested.
- Its web page loaded files from an outside site that blocked them, so it opened blank. The files are now included.

**What I changed or rejected**
- _TO DO before submitting: write this yourself, in your own words._
