"""Turn a prescription description into generic ingredient names."""
import re

STRENGTH = re.compile(
    r"\b\d[\d.,]*\s*(?:MG|MCG|UNT|ML|HR|ACTUAT|MEQ|G|%)(?:/(?:\d*\s*)?(?:ML|ACTUAT|HR|MG))?(?![A-Za-z]).*$", re.I)
LEADING = re.compile(r"^(?:NDA\d+\s+|Abuse-Deterrent\s+|\d[\d.]*\s*(?:ML|HR|ACTUAT)\s+)+", re.I)
FORM = re.compile(
    r"\b(?:transdermal|patch|oral|tablet|capsule|injection|injectable|solution|suspension|cream|topical)\b.*$", re.I)
SALT = re.compile(
    r"\b(?:hydrochloride|hydrocholoride|sodium|potassium|sulfate|succinate|maleate|hydrobromide|bitartrate|"
    r"monohydrate|acetate|propionate|bromide|maleate)\b", re.I)
KEEP_WHOLE = {"sodium chloride", "calcium carbonate", "ferrous sulfate"}
SAME_DRUG = {"albuterol": "albuterol", "alendronic acid": "alendronate", "clavulanate": "clavulanate",
             "penicillin v": "penicillin v", "cyclosporine modified": "cyclosporine",
             "nitrofurantoin macrocrystals": "nitrofurantoin", "heparin porcine": "heparin",
             "insulin human isophane": "insulin human", "regular insulin human": "insulin human"}


def one_ingredient(text):
    text = LEADING.sub("", text.strip())
    text = re.sub(r"^\d+hr\s+", "", text, flags=re.I)
    text = FORM.sub("", STRENGTH.sub("", text))
    name = " ".join(text.lower().split())
    if name not in KEEP_WHOLE:
        name = " ".join(SALT.sub("", name).split())
    return SAME_DRUG.get(name, name)


def generic_name(description, brands):
    """'24 HR Metformin hydrochloride 500 MG ... Tablet' -> 'metformin'. Combinations use ' / '."""
    if not description:
        return None
    text = re.sub(r"\[[^\]]*\]", " ", description)              # brand in square brackets
    text = " ".join(re.sub(r"\([^)]*\)", " ", text).split())
    for brand, generic in brands.items():
        if re.match(re.escape(brand) + r"\b", text, re.I):
            return generic
    # Split on slashes between ingredients, not on those inside units such as MG/ML.
    parts = re.split(r"\s+/\s+|(?<=[a-z]{4})/(?=[A-Z][a-z]{3})", text)
    names = sorted({n for n in map(one_ingredient, parts) if n})
    return " / ".join(names) or None
