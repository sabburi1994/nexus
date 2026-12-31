from typing import Any

import pytest
from pydantic import BaseModel, TypeAdapter

from nexus.tools.base import Tool, tool


class Point(BaseModel):
    x: int
    y: int = 0


def _tool(calls: Any, **kwargs: Any) -> Any:
    def move(steps: int, label: str = "none", extra: Any = None) -> Any:
        """Move it."""
        calls.append((steps, label, extra))
        return steps

    return Tool(fn=move, **kwargs)


BAD = [
    ({"steps": "many"}, "steps"),
    ({"steps": 1, "label": ["a"]}, "label"),
    ({}, "steps"),
    ({"steps": 1, "speed": 2}, "speed"),
]


@pytest.mark.parametrize("how", ["execute", "call"])
@pytest.mark.parametrize(("args", "culprit"), BAD)
def test_bad_arguments_are_refused_before_the_function_runs(args: Any, culprit: Any, how: Any) -> None:
    from nexus.tools.base import ToolArgumentError

    calls: list[Any] = []
    t = _tool(calls, name="mover_tool")
    with pytest.raises(ToolArgumentError) as err:
        t.execute(**args) if how == "execute" else t(**args)
    assert isinstance(err.value, ValueError) and calls == []
    assert "mover_tool" in str(err.value) and culprit in str(err.value)


def test_values_are_converted_as_pydantic_does() -> None:
    calls: list[Any] = []
    t = _tool(calls)
    assert t.execute(steps="7") == 7 and t(steps="8") == 8
    assert calls == [(7, "none", None), (8, "none", None)] and type(calls[0][0]) is int

    def norm(p: Point, many: list[int]) -> Any:
        return p, many

    p, many = Tool(fn=norm).execute(p={"x": "3"}, many=["1", 2])
    assert isinstance(p, Point) and p == Point(x=3) and many == [1, 2]


def test_defaults_and_untyped_parameters() -> None:
    marker = object()
    calls: list[Any] = []
    _tool(calls).execute(steps=1, extra=marker)
    assert calls[0][:2] == (1, "none") and calls[0][2] is marker

    def odd(a: int = None, b: Any = "x") -> Any:  # type: ignore[assignment]  # the default does not fit
        return a, b

    assert Tool(fn=odd).execute() == (None, "x")


def _pydantic_error() -> None:
    TypeAdapter(int).validate_python("no number")


@pytest.mark.parametrize("kind", [ValueError, TypeError, "pydantic"])
def test_errors_of_the_function_are_passed_on(kind: Any) -> None:
    raised = []

    @tool(name="broken")
    def broken(x: int) -> None:
        try:
            if kind == "pydantic":
                _pydantic_error()
            raise kind("my own error")
        except Exception as e:
            raised.append(e)
            raise

    with pytest.raises(Exception) as err:
        broken.execute(x=1)
    assert err.value is raised[0]


def test_schema_is_unchanged() -> None:
    assert _tool([], name="mover").schema == {
        "name": "mover",
        "description": "Move it.",
        "parameters": {
            "type": "object",
            "properties": {
                "steps": {"title": "Steps", "type": "integer"},
                "label": {"default": "none", "title": "Label", "type": "string"},
                "extra": {"default": None, "title": "Extra"},
            },
            "required": ["steps"],
        },
    }
