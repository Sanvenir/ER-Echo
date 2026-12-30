"""Small, test-only JSON Schema subset for the M0 agent fixtures."""
import math
import re


_KEYWORDS = set("""
    $schema $id title description $defs $ref type const enum oneOf
    minimum maximum minLength maxLength pattern minItems maxItems
    uniqueItems items properties required additionalProperties
""".split())
_TYPES = {dict: "object", list: "array", str: "string", bool: "boolean",
          int: "integer", float: "number", type(None): "null"}


def _json_key(value, path="$"):
    """JSON equality for const, enum and uniqueItems, including nested true vs 1."""
    if isinstance(value, dict):
        if not all(isinstance(k, str) for k in value):
            raise ValueError(f"{path}: expected string property names")
        return frozenset((k, _json_key(v, f"{path}.{k}")) for k, v in value.items())
    if isinstance(value, list):
        return tuple(_json_key(v, f"{path}[{i}]") for i, v in enumerate(value))
    if type(value) not in _TYPES or (isinstance(value, float) and not math.isfinite(value)):
        raise ValueError(f"{path}: invalid JSON value {value!r}")
    return (bool, value) if isinstance(value, bool) else value


def validate(schema, value):
    """Return None on success. Reject unsupported keywords even in unused branches."""
    if not isinstance(schema, dict):
        raise ValueError("#: expected a schema object")
    refs = {f"#/$defs/{name}": rule for name, rule in schema.get("$defs", {}).items()}

    def inspect(rule, path):
        if not isinstance(rule, dict):
            raise ValueError(f"{path}: expected a schema object")
        unknown = rule.keys() - _KEYWORDS
        if unknown:
            raise ValueError(f"{path}: unsupported keywords {sorted(unknown)}")
        if "type" in rule:
            types = rule["type"] if isinstance(rule["type"], list) else [rule["type"]]
            if not types or any(t not in _TYPES.values() for t in types):
                raise ValueError(f"{path}: invalid type {types!r}")
        if "pattern" in rule:
            try:
                re.compile(rule["pattern"])
            except (re.error, TypeError) as error:
                raise ValueError(f"{path}: invalid pattern {error}") from error
        if "additionalProperties" in rule and rule["additionalProperties"] is not False:
            raise ValueError(f"{path}: only additionalProperties=false is supported")
        if "$ref" in rule and rule["$ref"] not in refs:
            raise ValueError(f"{path}: unknown $ref {rule['$ref']!r}")
        for group in ("$defs", "properties"):
            for name, child in rule.get(group, {}).items():
                inspect(child, f"{path}.{group}.{name}")
        if "items" in rule:
            inspect(rule["items"], f"{path}.items")
        for i, child in enumerate(rule.get("oneOf", [])):
            inspect(child, f"{path}.oneOf[{i}]")

    def check(rule, v, path, trail=()):
        if "$ref" in rule:
            ref = rule["$ref"]
            if ref in trail:
                raise ValueError(f"{path}: circular $ref {ref}")
            check(refs[ref], v, path, trail + (ref,))
        kind = _TYPES[type(v)]
        if "type" in rule:
            types = rule["type"]
            allowed = types if isinstance(types, list) else [types]
            if not (kind in allowed or (kind == "integer" and "number" in allowed)
                    or (kind == "number" and v.is_integer() and "integer" in allowed)):
                raise ValueError(f"{path}: expected {types}, got {kind}")
        if "const" in rule and _json_key(v) != _json_key(rule["const"]):
            raise ValueError(f"{path}: expected {rule['const']!r}")
        if "enum" in rule and _json_key(v) not in map(_json_key, rule["enum"]):
            raise ValueError(f"{path}: expected one of {rule['enum']!r}")
        if "oneOf" in rule:
            errors = []
            for child in rule["oneOf"]:
                try:
                    check(child, v, path, trail)
                except ValueError as error:
                    errors.append(str(error))
            matches = len(rule["oneOf"]) - len(errors)
            if matches != 1:
                details = " | ".join(dict.fromkeys(errors)) if not matches else "ambiguous"
                raise ValueError(f"{path}: oneOf matched {matches} branches ({details})")

        def bounds(n, low, high):
            if low in rule and n < rule[low]:
                raise ValueError(f"{path}: {low} is {rule[low]}, got {n}")
            if high in rule and n > rule[high]:
                raise ValueError(f"{path}: {high} is {rule[high]}, got {n}")

        if kind in ("integer", "number"):
            bounds(v, "minimum", "maximum")
        elif kind == "string":
            bounds(len(v), "minLength", "maxLength")
            if "pattern" in rule and not re.search(rule["pattern"], v):
                raise ValueError(f"{path}: expected pattern {rule['pattern']!r}")
        elif kind == "array":
            bounds(len(v), "minItems", "maxItems")
            if rule.get("uniqueItems") and len(set(map(_json_key, v))) != len(v):
                raise ValueError(f"{path}: expected unique items")
            if "items" in rule:
                for i, item in enumerate(v):
                    check(rule["items"], item, f"{path}[{i}]")
        elif kind == "object":
            props = rule.get("properties", {})
            for name in rule.get("required", []):
                if name not in v:
                    raise ValueError(f"{path}.{name}: required property missing")
            for name, item in v.items():
                if name in props:
                    check(props[name], item, f"{path}.{name}")
                elif rule.get("additionalProperties") is False:
                    raise ValueError(f"{path}.{name}: unexpected property")

    inspect(schema, "#")
    _json_key(value)
    check(schema, value, "$")
