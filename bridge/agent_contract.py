"""Closed Agent 1.0 through 1.2 shapes, shared by both ends of the tool channel."""
from __future__ import annotations

import json
import math
from pathlib import Path
import re

VERSION = "1.2"
WIRE = 2
LIMIT = 65536
SCHEMA = Path(__file__).resolve().parents[1] / "docs/agent/v1.schema.json"
DEFS = json.loads(SCHEMA.read_text(encoding="utf-8"))["$defs"]
TOOLS = tuple(ref["$ref"].split("/")[-1].removesuffix("Call")
              for ref in DEFS["toolCall"]["oneOf"])
WRITES = frozenset(ref["$ref"].split("/")[-1].removesuffix("Call")
                   for ref in DEFS["action"]["oneOf"])


def error(code):
    return {"ok": False, "code": code}


def success(data):
    return {"ok": True, "data": data}


def _object(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate key")
    return obj


def _finite(text):
    value = float(text)
    if not math.isfinite(value):
        raise ValueError("non-finite number")
    return value


def decode(raw):
    try:
        obj = json.loads(raw.decode("utf-8"), object_pairs_hook=_object,
                         parse_float=_finite, parse_constant=_finite)
        if not isinstance(obj, dict):
            raise ValueError("expected object")
        if b"\\u" in raw:
            # json.loads also accepts escaped, unpaired UTF-16 surrogates.
            json.dumps(obj, ensure_ascii=False).encode("utf-8")
        return obj
    except RecursionError:
        raise ValueError("excessive nesting") from None


def line(obj):
    return (json.dumps(obj, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
            + "\n").encode("utf-8")


def _matches(rule, value):
    """Only the keywords in v1. Reject unknown keys and validate optional fields."""
    if "$ref" in rule:
        return valid(rule["$ref"].split("/")[-1], value)
    if "oneOf" in rule:
        return sum(_matches(option, value) for option in rule["oneOf"]) == 1
    if "const" in rule:
        return type(value) is type(rule["const"]) and value == rule["const"]
    if "enum" in rule:
        return isinstance(value, str) and value in rule["enum"]
    kind = rule["type"]
    if kind == "object":
        props = rule["properties"]
        return (isinstance(value, dict) and set(rule["required"]) <= value.keys() <= props.keys()
                and all(_matches(props[key], item) for key, item in value.items()))
    if kind == "array":
        return (isinstance(value, list) and rule["minItems"] <= len(value) <= rule["maxItems"]
                and all(_matches(rule["items"], item) for item in value)
                and (not rule.get("uniqueItems")
                     or all(item not in value[:i] for i, item in enumerate(value))))
    if kind == "string":
        return (isinstance(value, str)
                and rule.get("minLength", 0) <= len(value) <= rule["maxLength"]
                and ("pattern" not in rule or re.fullmatch(rule["pattern"], value) is not None))
    if kind == "boolean":
        return type(value) is bool
    if kind == "null":
        return value is None
    if kind in ("number", "integer"):
        return ((type(value) is int or (kind == "number" and type(value) is float
                                       and math.isfinite(value)))
                and rule.get("minimum", value) <= value <= rule.get("maximum", value))
    raise ValueError("unsupported schema")


def valid(name, value):
    return _matches(DEFS[name], value) and (name != "formation"
            or value["forward_m"] ** 2 + value["right_m"] ** 2 <= 900)


def valid_call(call):
    if not valid("toolCall", call):
        return False
    if call["tool"] == "position":
        plan = call["arguments"]["plan"]
        if plan["mode"] == "scout" and (
                len(call["arguments"]["targets"]) != 1 or call["arguments"]["ttl_ms"] > 8000
                or (plan["forward_m"], plan["right_m"]) not in ((16, 0), (12, -3), (12, 3))
                or (plan["near_m"], plan["far_m"], plan["chase_m"]) != (2, 5, 15)):
            return False
        if (plan["forward_m"] ** 2 + plan["right_m"] ** 2 > 900
                or not plan["near_m"] < plan["far_m"] <= plan["chase_m"]):
            return False
    targets = call["arguments"].get("targets", [])
    return len({t["slot"] for t in targets}) == len(targets)


def inline_schema(rule):
    """Expose self-contained MCP schemas without refs to a document on disk."""
    if isinstance(rule, list):
        return [inline_schema(item) for item in rule]
    if isinstance(rule, dict):
        if "$ref" in rule:
            return inline_schema(DEFS[rule["$ref"].split("/")[-1]])
        expanded = {key: inline_schema(child) for key, child in rule.items()}
        if set(expanded) == {"oneOf"}:
            return _factor_objects(expanded)
        return expanded
    return rule


def _factor_objects(schema):
    """Keep MCP tools/list within one line by sharing identical fields across alternatives."""
    branches = schema["oneOf"]
    # In JSON Schema the numeric and string bounds apply only to those
    # types. A nullable scalar needs no two complete oneOf branches.
    if len(branches) == 2 and {"type": "null"} in branches:
        scalar = branches[1] if branches[0] == {"type": "null"} else branches[0]
        if (scalar.get("type") in ("integer", "number", "string", "boolean")
                and set(scalar) <= {"type", "minimum", "maximum", "minLength", "maxLength", "pattern"}):
            return dict(scalar, type=[scalar["type"], "null"])
    first = branches[0]
    if not all(set(b) == {"type", "properties", "required", "additionalProperties"}
               and b["type"] == "object" and b["additionalProperties"] is False
               and b["required"] == first["required"] for b in branches):
        return schema
    common = {k: v for k, v in first["properties"].items()
              if all(b["properties"][k] == v for b in branches)}
    if not common:
        return schema
    fields = {k: common.get(k, {}) for k in first["properties"]}
    variants = [{"properties": {k: v for k, v in b["properties"].items() if k not in common}}
                for b in branches]
    return dict(first, properties=fields, oneOf=variants)
