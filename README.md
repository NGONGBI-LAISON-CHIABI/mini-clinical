# Mini Clinical Data Platform

Turns four raw patient CSV files into one clean, private dataset that only answers with counts.

## Set up (tested on Linux)

1. Install [uv](https://docs.astral.sh/uv/getting-started/installation/). It also fetches Python if you need it.
2. Unzip the data somewhere **outside** this folder.

## Run it

```bash
uv run miniclinical run --data /path/to/coherent-clinical-data-csv
```

This one command installs what it needs, builds the dataset and answers the research question.
It works on any folder with the same four files. Results go to `output/`:

| File | What it is |
|---|---|
| `clinical.duckdb` | The private dataset |
| `report.md`, `report.json` | Rows in, kept, removed, and how many rows each rule affected |
| `removed_rows.csv` | Every removed row: file, line number and reason |

A secret key is created once at `~/.config/miniclinical/pseudonym.key`. The same key always gives the same
made-up IDs. **Never share it or commit it.** Use `--key-file` to keep it elsewhere.

## Ask questions

```bash
uv run miniclinical serve          # then open http://127.0.0.1:8000
uv run miniclinical ask examples/women_with_prediabetes_without_metformin.json
```

If port 8000 is already in use, add `--port 8001` and open that port instead. The web page needs no internet.

A question has an optional `index` (the first time something happened) and up to six `criteria`:

```json
{
  "index": {"type": "drug", "name": "metformin", "min_age": 18},
  "criteria": [
    {"type": "diagnosis", "code": "44054006", "when": "any"},
    {"type": "lab", "code": "4548-4", "op": ">", "value": 5.7, "when": "after"}
  ]
}
```

- `type`: `diagnosis`, `drug` or `lab`
- `when`: `any`, `before`, `same_day`, `on_or_after` or `after` the index
- `exclude: true`: patients must **not** match
- `sex`: `F` or `M`; the index also takes `min_age` and `max_age`

`GET /catalog` lists the codes, drugs and labs you can use.

## See the bad inputs, and run the tests

```bash
uv run miniclinical bad-inputs
uv run pytest
```

Both use invented patients only, so they need no data.

## Where things are

| File in `src/miniclinical/` | Job |
|---|---|
| `ingest.py` | Load the files, log unreadable lines |
| `normalize.py` | Cleaning rules |
| `drugs.py` | Generic drug names |
| `privacy.py` | Made-up IDs, date shifting, self-audit |
| `query.py`, `api.py` | Counting, refusing, web service |
| `pipeline.py`, `cli.py` | Run the steps in order; the commands |
| `badinputs.py` | The bad input demo |
| `reference/*.csv` | Units, conversions, limits and brand names, editable without touching code |
| `static/` | Swagger UI 5.36.0 (Apache-2.0), the files behind the web page |

See [DESIGN.md](DESIGN.md) for the one-page design and AI log, and [RULES.md](RULES.md) for each rule and why.

Data: Coherent Data Set, MITRE, CC BY 4.0. The data is not included here.
