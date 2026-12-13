"""Defense-in-depth redaction before tool data enters model/UI history.

This is a conservative teaching redactor, not a complete PII detection system.
Restrict warehouse publication/roles too; arbitrary names in prose are not detectable.
"""

import re

PRIVATE_KEYS = {
    "full_name", "customer_name", "first_name", "last_name", "email", "email_address",
    "phone", "phone_number", "mobile", "mobile_number", "address", "street_address",
    "password", "api_key", "access_token", "refresh_token", "authorization",
}
EMAIL = re.compile(r"[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}", re.I)
# Avoid treating every large monetary value, ID or ISO date as a phone number.
PHONE = re.compile(r"(?<!\w)(?:\+\d[\d ()-]{8,}\d|98\d{8}|\(\d{3}\) \d{3}-\d{4})(?!\w)")
TOKEN = re.compile(r"\b(?:sk-ant-|sk-proj-)[A-Za-z0-9_-]+")


def redact_text(text: str) -> str:
    return TOKEN.sub("[SECRET]", PHONE.sub("[PHONE]", EMAIL.sub("[EMAIL]", text)))


def sanitize(value):
    if isinstance(value, dict):
        return {
            key: "[PRIVATE]" if str(key).lower() in PRIVATE_KEYS else sanitize(item)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [sanitize(item) for item in value]
    if isinstance(value, str):
        return redact_text(value)
    return value
