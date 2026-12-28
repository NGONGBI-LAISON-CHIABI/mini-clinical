"""Turn a prescription description into generic ingredient names."""

import re

STRENGTH = re.compile(
    r"\b\d[\d.,]*\s*(?:MG|MCG|UNT|ML|HR|ACTUAT|MEQ|G|%)(?:/(?:\d*\s*)?(?:ML|ACTUAT|HR|MG))?(?![A-Za-z]).*$", re.I
)
LEADING = re.compile(r"^(?:NDA\d+\s+|Abuse-Deterrent\s+|\d[\d.]*\s*(?:ML|HR|ACTUAT)\s+)+", re.I)
FORM = re.compile(
    r"\b(?:transdermal|patch|oral|tablets?|tabs?|capsules?|caps?|injection|injectable|solution|"
    r"suspension|cream|topical)\b.*$",
    re.I,
)
SALT = re.compile(
    r"\b(?:hydrochloride|hydrocholoride|sodium|potassium|sulfate|succinate|maleate|hydrobromide|bitartrate|"
    r"monohydrate|acetate|propionate|bromide|hcl|hbr)\b",
    re.I,
)
# Extended, sustained and other release types, written after the name: "metformin ER".
RELEASE = re.compile(r"\s+(?:er|xr|sr|ir|dr|xl|la|cr)$", re.I)
KEEP_WHOLE = {"sodium chloride", "calcium carbonate", "ferrous sulfate"}
SAME_DRUG = {
    "alendronic acid": "alendronate",
    "cyclosporine modified": "cyclosporine",
    "nitrofurantoin macrocrystals": "nitrofurantoin",
    "heparin porcine": "heparin",
    "insulin human isophane": "insulin human",
    "regular insulin human": "insulin human",
}


def one_ingredient(text: str) -> str:
    """'Metformin hydrochloride 500 MG' -> 'metformin'."""
    text = LEADING.sub("", text.strip())
    text = re.sub(r"^\d+hr\s+", "", text, flags=re.I)
    text = FORM.sub("", STRENGTH.sub("", text))
    name = " ".join(text.lower().split())
    if name not in KEEP_WHOLE:
        name = RELEASE.sub("", " ".join(SALT.sub("", RELEASE.sub("", name)).split()))
    return SAME_DRUG.get(name, name)


def generic_name(description: str | None, brands: dict[str, str]) -> str | None:
    """'24 HR Metformin hydrochloride 500 MG ... Tablet' -> 'metformin'. Combinations use ' / '."""
    if not description:
        return None
    text = re.sub(r"\[[^\]]*\]", " ", description)  # brand in square brackets
    text = " ".join(re.sub(r"\([^)]*\)", " ", text).split())
    for brand, generic in brands.items():
        if re.match(re.escape(brand) + r"\b", text, re.I):
            return generic
    # Split on slashes between ingredients, not on those inside units such as MG/ML.
    parts = re.split(r"\s+/\s+|(?<=[a-z]{4})/(?=[A-Z][a-z]{3})", text)
    names = sorted({n for n in map(one_ingredient, parts) if n})
    return " / ".join(names) or None
