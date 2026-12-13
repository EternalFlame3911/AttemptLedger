"""Two synthetic versions of a multiple-choice exercise."""

from dataclasses import dataclass
from hashlib import sha256
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

Choice = Literal["A", "B", "C", "D"]
Mode = Literal["study", "exam"]


@dataclass(frozen=True)
class Exercise:
    prompt: str
    hint: str
    solution: frozenset[str]


VALUES = {"A": 12, "B": 15, "C": 20, "D": 27}
FORMS = {
    "grid-v1": Exercise(
        "Select all multiples of four.",
        "Divide each value by four and check its remainder.",
        frozenset({"A", "C"}),
    ),
    "grid-v2": Exercise(
        "Select all multiples of five.",
        "Inspect the last digit of each value.",
        frozenset({"B", "C"}),
    ),
}


class Start(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    form: Literal["grid-v1", "grid-v2"]
    mode: Mode


class Question(BaseModel):
    run_id: str
    form: str
    mode: Mode
    closed: bool
    prompt: str
    choices: dict[str, int]


class Answer(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    choices: list[Choice] = Field(min_length=1, max_length=4)

    @field_validator("choices")
    @classmethod
    def distinct(cls, values: list[Choice]) -> list[Choice]:
        if len(set(values)) != len(values):
            raise ValueError("Each choice must appear once")
        return sorted(values)

    def fingerprint(self) -> str:
        # Scope (run ID and key) is checked separately by the database.
        return sha256(self.model_dump_json().encode("utf-8")).hexdigest()


class Receipt(BaseModel):
    run_id: str
    form: str
    correct: bool
