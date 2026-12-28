"""Load the editable tables in reference/: units, conversions, limits and brand names."""

import csv
from importlib.resources import files

from .database import Connection

REFERENCE = files("miniclinical") / "reference"


def read_reference(name: str) -> list[dict[str, str]]:
    """Read one table from the reference folder, given its name without .csv."""
    with (REFERENCE / f"{name}.csv").open(encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def load_reference(con: Connection) -> None:
    """Create ref_<name> for each table used in SQL, and unit_lookup for reading unit spellings."""
    for name in ("unit_conversions", "plausible_values", "lab_units"):
        rows = read_reference(name)
        columns = list(rows[0])
        con.execute(f"CREATE TABLE ref_{name} ({', '.join(c + ' VARCHAR' for c in columns)})")
        con.executemany(
            f"INSERT INTO ref_{name} VALUES ({', '.join('?' * len(columns))})",
            [[r[c] or None for c in columns] for r in rows],
        )
    con.execute("CREATE TABLE unit_lookup (spelling VARCHAR, standard VARCHAR)")
    con.executemany("INSERT INTO unit_lookup VALUES (?, ?)", list(unit_spellings().items()))


def unit_spellings() -> dict[str, str]:
    """{lower-case spelling: standard unit}, so mmol/Mol is read as mmol/mol. Listed synonyms win."""
    conversions = read_reference("unit_conversions")
    known = {r["unit"] for r in read_reference("lab_units")}
    known |= {r[column] for r in conversions for column in ("from_unit", "to_unit")}
    spellings = {unit.lower(): unit for unit in sorted(known)}
    return spellings | {r["written_as"].lower(): r["standard"] for r in read_reference("unit_synonyms")}
