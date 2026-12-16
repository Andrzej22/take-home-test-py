from typing import Any

import pytest
from pydantic import ValidationError

from app.schemas import ProblemDetails

VALID: dict[str, Any] = {
    "type": "about:blank",
    "title": "Not Found",
    "status": 404,
    "detail": "No data.",
    "code": "geolocation_not_found",
}


def test_valid_problem_serializes_every_member() -> None:
    problem = ProblemDetails(**{k: v for k, v in VALID.items() if k != "type"})
    assert problem.model_dump() == VALID


@pytest.mark.parametrize("member", ["title", "status", "detail", "code"])
def test_missing_member_is_rejected(member: str) -> None:
    data = {k: v for k, v in VALID.items() if k != member}
    with pytest.raises(ValidationError):
        ProblemDetails(**data)


@pytest.mark.parametrize(
    "override",
    [
        {"extra": "x"},
        {"type": "https://example.com/problem"},
        {"title": ""},
        {"detail": ""},
        {"status": 99},
        {"status": 600},
    ],
)
def test_invalid_member_is_rejected(override: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        ProblemDetails(**{**VALID, **override})


@pytest.mark.parametrize("status", [100, 599])
def test_status_bounds_are_inclusive(status: int) -> None:
    assert ProblemDetails(**{**VALID, "status": status}).status == status
