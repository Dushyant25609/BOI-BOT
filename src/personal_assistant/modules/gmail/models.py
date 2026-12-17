from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from personal_assistant.db.base import Base


class GmailOAuthToken(Base):
    """Single-owner Gmail OAuth token.

    The bot is intentionally single-owner, so there is exactly one row keyed by
    the provider name. Tokens are refreshed in place.
    """

    __tablename__ = "gmail_oauth_tokens"

    provider: Mapped[str] = mapped_column(String(32), primary_key=True, default="gmail")
    account_email: Mapped[str | None] = mapped_column(String(320), nullable=True)
    refresh_token: Mapped[str] = mapped_column(Text, nullable=False)
    access_token: Mapped[str] = mapped_column(Text, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    scopes: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )
