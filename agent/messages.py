"""Serialize SDK-emitted messages without duplicating locally captured tool steps."""

from dataclasses import fields, is_dataclass


def serialize(value):
    """Keep message/block class names and full tool arguments/results as JSON data."""
    if is_dataclass(value) and not isinstance(value, type):
        return {"type": type(value).__name__} | {
            field.name: serialize(getattr(value, field.name)) for field in fields(value)
        }
    if isinstance(value, dict):
        return {str(key): serialize(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [serialize(item) for item in value]
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)
