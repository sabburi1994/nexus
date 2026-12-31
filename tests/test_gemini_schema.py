from __future__ import annotations

import copy
import json
from typing import Any

import pytest
from pydantic import BaseModel, Field

from nexus.ai.client import GeminiClient


class Tag(BaseModel):
    title: str
    default: int = 3


class Item(BaseModel):
    tag: Tag = Field(description="field text")
    tags: list[Tag] = []


class Order(BaseModel):
    """An order."""

    main: Item
    items: list[Item]
    maybe: Item | None = None
    by_name: dict[str, Tag] = {}


class Node(BaseModel):
    value: int
    children: list[Node] = []


class Left(BaseModel):
    right: Right | None = None


class Right(BaseModel):
    left: Left | None = None


Left.model_rebuild()

TAG = {
    "type": "object",
    "properties": {"title": {"type": "string"}, "default": {"type": "integer"}},
    "required": ["title"],
}
ITEM = {
    "type": "object",
    "properties": {"tag": {**TAG, "description": "field text"}, "tags": {"type": "array", "items": TAG}},
    "required": ["tag"],
}


def test_nested_models_are_written_out() -> None:
    assert GeminiClient._sanitize_schema(Order.model_json_schema()) == {
        "description": "An order.",
        "type": "object",
        "properties": {
            "main": ITEM,
            "items": {"type": "array", "items": ITEM},
            "maybe": {"anyOf": [ITEM, {"type": "null"}]},
            "by_name": {"type": "object", "additionalProperties": TAG},
        },
        "required": ["main", "items"],
    }


def test_keys_next_to_a_reference_win() -> None:
    schema = {
        "$schema": "x",
        "$defs": {"A": {"title": "A", "type": "string", "description": "from the definition", "minLength": 1}},
        "properties": {
            "own": {"$ref": "#/$defs/A", "description": "from the field", "default": "q"},
            "plain": {"$ref": "#/$defs/A"},
        },
    }
    assert GeminiClient._sanitize_schema(schema)["properties"] == {
        "own": {"type": "string", "description": "from the field", "minLength": 1},
        "plain": {"type": "string", "description": "from the definition", "minLength": 1},
    }


def test_keywords_go_but_fields_with_those_names_stay() -> None:
    assert GeminiClient._sanitize_schema(Tag.model_json_schema()) == TAG


@pytest.mark.parametrize("model", [Node, Left])
def test_model_that_contains_itself(model: Any) -> None:
    with pytest.raises(ValueError) as err:
        GeminiClient._sanitize_schema(model.model_json_schema())
    assert type(err.value) is not ValueError


def test_input_is_not_changed() -> None:
    schema = Order.model_json_schema()
    before = copy.deepcopy(schema)
    out = GeminiClient._sanitize_schema(schema)
    assert schema == before and type(out) is dict
    assert "$ref" not in json.dumps(out) and "$defs" not in json.dumps(out)
