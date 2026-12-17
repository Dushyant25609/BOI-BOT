from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, field_validator


def _clean_addresses(values: list[str]) -> list[str]:
    cleaned: list[str] = []
    for value in values:
        address = value.strip()
        if not address:
            continue
        if "@" not in address or any(char.isspace() for char in address):
            raise ValueError(f"Invalid email address: {value!r}")
        cleaned.append(address)
    return cleaned


class GmailToolArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SearchEmailsArguments(GmailToolArguments):
    query: str = Field(default="", max_length=2000)
    max_results: int = Field(default=10, ge=1, le=25)

    @field_validator("query")
    @classmethod
    def strip_query(cls, value: str) -> str:
        return value.strip()


class ReadEmailArguments(GmailToolArguments):
    thread_id: str = Field(min_length=1, max_length=512)

    @field_validator("thread_id")
    @classmethod
    def strip_thread_id(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("thread_id must not be empty")
        return value


class ListEmailLabelsArguments(GmailToolArguments):
    pass


class ListEmailDraftsArguments(GmailToolArguments):
    max_results: int = Field(default=10, ge=1, le=25)


class CreateEmailDraftArguments(GmailToolArguments):
    to: list[str] = Field(min_length=1, max_length=50)
    cc: list[str] = Field(default_factory=list, max_length=50)
    bcc: list[str] = Field(default_factory=list, max_length=50)
    subject: str = Field(default="", max_length=500)
    body: str = Field(min_length=1, max_length=50000)

    @field_validator("to")
    @classmethod
    def clean_to(cls, values: list[str]) -> list[str]:
        cleaned = _clean_addresses(values)
        if not cleaned:
            raise ValueError("At least one recipient is required.")
        return cleaned

    @field_validator("cc", "bcc")
    @classmethod
    def clean_optional_recipients(cls, values: list[str]) -> list[str]:
        return _clean_addresses(values)

    @field_validator("subject")
    @classmethod
    def strip_subject(cls, value: str) -> str:
        return value.strip()

    @field_validator("body")
    @classmethod
    def strip_body(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("body must not be empty")
        return value


class SendEmailArguments(CreateEmailDraftArguments):
    pass


class ReplyEmailArguments(GmailToolArguments):
    message_id: str = Field(min_length=1, max_length=512)
    body: str = Field(min_length=1, max_length=50000)
    reply_all: bool = False

    @field_validator("message_id", "body")
    @classmethod
    def strip_required_text(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("value must not be empty")
        return value


class ListEmailFiltersArguments(GmailToolArguments):
    max_results: int = Field(default=20, ge=1, le=50)
