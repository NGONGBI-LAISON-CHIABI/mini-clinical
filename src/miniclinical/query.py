"""Count patients. This module can only return a number or a refusal, never a record."""

from typing import Annotated, Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, model_validator

from .database import Connection, fetch_value

SMALLEST_COUNT = 10
REFUSAL = f"Refused: fewer than {SMALLEST_COUNT} patients match, so no number is given."

Code = Annotated[str, Field(min_length=1, max_length=40)]
When = Literal["any", "before", "same_day", "on_or_after", "after"]
SQL_WHEN = {"before": "<", "same_day": "=", "on_or_after": ">=", "after": ">"}


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")  # unknown fields, such as patient_id, are errors


# The three kinds of event a question can be about.


class Diagnosis(Strict):
    type: Literal["diagnosis"]
    code: Code


class Drug(Strict):
    """Give a generic name (matches combination products too) or an RxNorm code."""

    type: Literal["drug"]
    name: Code | None = None
    code: Code | None = None

    @model_validator(mode="after")
    def one_of_the_two(self) -> Self:
        if (self.name is None) == (self.code is None):
            raise ValueError("give either name or code")
        return self


class Lab(Strict):
    """A result above or below a limit. Exact matches are not offered: they single people out."""

    type: Literal["lab"]
    code: Code
    op: Literal[">", ">=", "<", "<="] | None = None
    value: FiniteFloat | None = None

    @model_validator(mode="after")
    def both_or_neither(self) -> Self:
        if (self.op is None) != (self.value is None):
            raise ValueError("give op and value together")
        return self


# An event can be the index (with an age range) or a criterion (with a timing).


class AgeRange(Strict):
    min_age: int | None = Field(None, ge=0, le=90)
    max_age: int | None = Field(None, ge=0, le=89)


class Timing(Strict):
    when: When = "any"
    exclude: bool = False


class DiagnosisIndex(Diagnosis, AgeRange): ...


class DrugIndex(Drug, AgeRange): ...


class LabIndex(Lab, AgeRange): ...


class DiagnosisCriterion(Diagnosis, Timing): ...


class DrugCriterion(Drug, Timing): ...


class LabCriterion(Lab, Timing): ...


Index = Annotated[DiagnosisIndex | DrugIndex | LabIndex, Field(discriminator="type")]
Criterion = Annotated[DiagnosisCriterion | DrugCriterion | LabCriterion, Field(discriminator="type")]


class Question(Strict):
    """index: the first time something happened. criteria: what else must be true, and when."""

    index: Index | None = None
    criteria: list[Criterion] = Field(default_factory=list, max_length=6)
    sex: Literal["F", "M"] | None = None

    @model_validator(mode="after")
    def makes_sense(self) -> Self:
        if self.index is None and not self.criteria:
            raise ValueError("ask about at least one diagnosis, drug or lab")
        if self.index is None and any(c.when != "any" for c in self.criteria):
            raise ValueError("before and after need an index event")
        return self


# Each function below returns SQL and adds its values to params, in the order they appear in that SQL.
# A value from the user is never written into the SQL itself.


def event_sql(event: Diagnosis | Drug | Lab, params: list[Any]) -> str:
    """Select patient_id, day and age for every row of one event."""
    if isinstance(event, Diagnosis):
        params.append(event.code)
        return "SELECT patient_id, start_date AS day, age FROM conditions WHERE code = ?"
    if isinstance(event, Drug):
        sql = "SELECT patient_id, start_date AS day, age FROM medications WHERE "
        if event.name is None:
            params.append(event.code)
            return sql + "code = ?"
        # One ingredient, wherever it appears, or the full name of a combination.
        params += [event.name.strip().lower()] * 2
        return sql + "(generic_name = ? OR list_contains(string_split(generic_name, ' / '), ?))"
    params.append(event.code)
    sql = "SELECT patient_id, date AS day, age FROM observations WHERE code = ?"
    if event.op:
        params.append(event.value)
        sql += f" AND value {event.op} ?"
    return sql


def index_sql(index: DiagnosisIndex | DrugIndex | LabIndex, params: list[Any]) -> str:
    """Select patients p with the first day of the index event, idx.first_day, within the age range."""
    sql = f"""WITH idx AS (SELECT patient_id, min(day) AS first_day, arg_min(age, day) AS age
              FROM ({event_sql(index, params)}) GROUP BY patient_id)
              SELECT count(*) FROM idx JOIN patients p USING (patient_id) WHERE true"""
    for limit, op in ((index.min_age, ">="), (index.max_age, "<=")):
        if limit is not None:
            params.append(limit)
            sql += f" AND idx.age {op} ?"
    return sql


def criterion_sql(criterion: DiagnosisCriterion | DrugCriterion | LabCriterion, params: list[Any]) -> str:
    """Test whether patient p has, or must not have, a matching event at the right time."""
    found = f"SELECT 1 FROM ({event_sql(criterion, params)}) e WHERE e.patient_id = p.patient_id"
    if criterion.when != "any":
        found += f" AND e.day {SQL_WHEN[criterion.when]} idx.first_day"
    return f"{'NOT ' if criterion.exclude else ''}EXISTS ({found})"


def exact_count(con: Connection, question: Question) -> int:
    """The true number. Internal: callers must go through answer()."""
    params: list[Any] = []
    if question.index:
        sql = index_sql(question.index, params)
    else:
        sql = "SELECT count(*) FROM patients p WHERE true"
    if question.sex:
        params.append(question.sex)
        sql += " AND p.sex = ?"
    for criterion in question.criteria:
        sql += f" AND {criterion_sql(criterion, params)}"
    return int(fetch_value(con, sql, params))


def answer(con: Connection, question: Question) -> dict[str, Any]:
    """Refusals look the same for 0, 9 or an unknown code, so they reveal nothing extra."""
    count = exact_count(con, question)
    if count < SMALLEST_COUNT:
        return {"status": "refused", "message": REFUSAL}
    return {"status": "ok", "patients": count}
