"""Structured response returned by the SQL writer."""

from pydantic import BaseModel


class SqlReply(BaseModel):
    sql: str | None = None
    explanation: str | None = None
    reply: str | None = None

