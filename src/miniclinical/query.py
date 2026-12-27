"""Count patients. This module can only return a number or a refusal, never a record."""
import math
from typing import Annotated, Literal, Union

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

SMALLEST_COUNT = 10
REFUSAL = f"Refused: fewer than {SMALLEST_COUNT} patients match, so no number is given."

Code = Annotated[str, Field(min_length=1, max_length=40)]
When = Literal["any", "before", "same_day", "on_or_after", "after"]
SQL_WHEN = {"before": "<", "same_day": "=", "on_or_after": ">=", "after": ">"}


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")     # unknown fields, such as patient_id, are errors


class Diagnosis(Strict):
    type: Literal["diagnosis"]
    code: Code


class Drug(Strict):
    """Give a generic name (matches combination products too) or an RxNorm code."""
    type: Literal["drug"]
    name: Code | None = None
    code: Code | None = None

    @model_validator(mode="after")
    def one_of_the_two(self):
        if (self.name is None) == (self.code is None):
            raise ValueError("give either name or code")
        return self


class Lab(Strict):
    """A result above or below a limit. Exact matches are not offered: they single people out."""
    type: Literal["lab"]
    code: Code
    op: Literal[">", ">=", "<", "<="] | None = None
    value: float | None = None

    @field_validator("value")
    @classmethod
    def finite(cls, value):
        if value is not None and not math.isfinite(value):
            raise ValueError("value must be a normal number")
        return value

    @model_validator(mode="after")
    def both_or_neither(self):
        if (self.op is None) != (self.value is None):
            raise ValueError("give op and value together")
        return self


class Timing(Strict):
    when: When = "any"
    exclude: bool = False


class DiagnosisCriterion(Diagnosis, Timing):
    pass


class DrugCriterion(Drug, Timing):
    pass


class LabCriterion(Lab, Timing):
    pass


class AgeRange(Strict):
    min_age: int | None = Field(None, ge=0, le=90)
    max_age: int | None = Field(None, ge=0, le=89)


class DiagnosisIndex(Diagnosis, AgeRange):
    pass


class DrugIndex(Drug, AgeRange):
    pass


class LabIndex(Lab, AgeRange):
    pass


Index = Annotated[Union[DiagnosisIndex, DrugIndex, LabIndex], Field(discriminator="type")]
Criterion = Annotated[Union[DiagnosisCriterion, DrugCriterion, LabCriterion], Field(discriminator="type")]


class Question(Strict):
    """index: the first time something happened. criteria: what else must be true, and when."""
    index: Index | None = None
    criteria: list[Criterion] = Field(default_factory=list, max_length=6)
    sex: Literal["F", "M"] | None = None

    @model_validator(mode="after")
    def makes_sense(self):
        if self.index is None and not self.criteria:
            raise ValueError("ask about at least one diagnosis, drug or lab")
        if self.index is None and any(c.when != "any" for c in self.criteria):
            raise ValueError("before and after need an index event")
        return self


def matching(event, params):
    """SQL for the rows of one event. Values always travel as parameters, never as SQL text."""
    if event.type == "diagnosis":
        params.append(event.code)
        return "SELECT patient_id, start_date AS day, age FROM conditions WHERE code = ?"
    if event.type == "drug":
        params.append(event.code or event.name.strip().lower())
        test = "code = ?" if event.code else "list_contains(string_split(generic_name, ' / '), ?)"
        return f"SELECT patient_id, start_date AS day, age FROM medications WHERE {test}"
    params.append(event.code)
    sql = "SELECT patient_id, date AS day, age FROM observations WHERE code = ?"
    if event.op:
        params.append(event.value)
        sql += f" AND value {event.op} ?"
    return sql


def exact_count(con, question):
    """The true number. Internal: callers must go through answer()."""
    params = []
    if question.index:
        sql = f"""WITH idx AS (SELECT patient_id, min(day) AS first_day, arg_min(age, day) AS age
                  FROM ({matching(question.index, params)}) GROUP BY patient_id)
                  SELECT count(*) FROM idx JOIN patients p USING (patient_id) WHERE true"""
        for limit, op in ((question.index.min_age, ">="), (question.index.max_age, "<=")):
            if limit is not None:
                sql += f" AND idx.age {op} ?"
                params.append(limit)
    else:
        sql = "SELECT count(*) FROM patients p WHERE true"
    if question.sex:
        sql += " AND p.sex = ?"
        params.append(question.sex)
    for criterion in question.criteria:
        found = f"SELECT 1 FROM ({matching(criterion, params)}) e WHERE e.patient_id = p.patient_id"
        if criterion.when != "any":
            found += f" AND e.day {SQL_WHEN[criterion.when]} idx.first_day"
        sql += f" AND {'NOT ' if criterion.exclude else ''}EXISTS ({found})"
    return con.execute(sql, params).fetchone()[0]


def answer(con, question):
    """Refusals look the same for 0, 9 or an unknown code, so they reveal nothing extra."""
    count = exact_count(con, question)
    if count < SMALLEST_COUNT:
        return {"status": "refused", "message": REFUSAL}
    return {"status": "ok", "patients": count}
