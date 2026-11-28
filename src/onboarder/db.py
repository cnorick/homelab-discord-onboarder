"""Async SQLite persistence for in-flight onboarding sessions."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from enum import Enum
from pathlib import Path

import aiosqlite


class OnboardingStep(str, Enum):
    """State machine steps for an active user onboarding session."""

    AWAITING_EMAIL = "awaiting_email"
    AWAITING_PLEX_ACCOUNT = "awaiting_plex_account"
    AWAITING_PLEX_ACCEPT = "awaiting_plex_accept"
    AWAITING_AUTHENTIK_CLAIM = "awaiting_authentik_claim"
    COMPLETED = "completed"
    CANCELLED = "cancelled"


@dataclass
class OnboardingSession:
    """Represents a user's current onboarding progress."""

    discord_user_id: int
    service_key: str
    step: OnboardingStep
    initiated_by: int
    email: str | None = None
    plex_identifier: str | None = None
    authentik_user_id: int | None = None
    authentik_invite_url: str | None = None
    updated_at: str = ""


class SessionStore:
    """SQLite-backed store for active onboarding sessions."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self._conn: aiosqlite.Connection | None = None

    async def init(self) -> None:
        """Open the database connection and ensure schema exists."""
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = await aiosqlite.connect(self.db_path)
        self._conn.row_factory = aiosqlite.Row
        await self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS onboarding_sessions (
                discord_user_id INTEGER PRIMARY KEY,
                service_key TEXT NOT NULL,
                step TEXT NOT NULL,
                initiated_by INTEGER NOT NULL,
                email TEXT,
                plex_identifier TEXT,
                authentik_user_id INTEGER,
                authentik_invite_url TEXT,
                updated_at TEXT NOT NULL
            )
            """
        )
        await self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS bot_admins (
                discord_user_id INTEGER PRIMARY KEY,
                added_by INTEGER NOT NULL,
                added_at TEXT NOT NULL
            )
            """
        )
        await self._conn.commit()

    async def close(self) -> None:
        """Close the database connection."""
        if self._conn is not None:
            await self._conn.close()
            self._conn = None

    def _require_conn(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("SessionStore is not initialized; call init() first.")
        return self._conn

    async def upsert(self, session: OnboardingSession) -> OnboardingSession:
        """Insert or update an onboarding session."""
        conn = self._require_conn()
        now = datetime.now(UTC).isoformat()
        session.updated_at = now
        await conn.execute(
            """
            INSERT INTO onboarding_sessions (
                discord_user_id, service_key, step, initiated_by,
                email, plex_identifier, authentik_user_id, authentik_invite_url, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(discord_user_id) DO UPDATE SET
                service_key = excluded.service_key,
                step = excluded.step,
                initiated_by = excluded.initiated_by,
                email = excluded.email,
                plex_identifier = excluded.plex_identifier,
                authentik_user_id = excluded.authentik_user_id,
                authentik_invite_url = excluded.authentik_invite_url,
                updated_at = excluded.updated_at
            """,
            (
                session.discord_user_id,
                session.service_key,
                session.step.value,
                session.initiated_by,
                session.email,
                session.plex_identifier,
                session.authentik_user_id,
                session.authentik_invite_url,
                now,
            ),
        )
        await conn.commit()
        return session

    async def get(self, discord_user_id: int) -> OnboardingSession | None:
        """Fetch an onboarding session by Discord user ID."""
        conn = self._require_conn()
        async with conn.execute(
            "SELECT * FROM onboarding_sessions WHERE discord_user_id = ?",
            (discord_user_id,),
        ) as cursor:
            row = await cursor.fetchone()
        if row is None:
            return None
        return self._row_to_session(row)

    async def delete(self, discord_user_id: int) -> None:
        """Delete an onboarding session."""
        conn = self._require_conn()
        await conn.execute(
            "DELETE FROM onboarding_sessions WHERE discord_user_id = ?",
            (discord_user_id,),
        )
        await conn.commit()

    async def list_active(self) -> list[OnboardingSession]:
        """List all sessions that are not completed or cancelled."""
        conn = self._require_conn()
        async with conn.execute(
            "SELECT * FROM onboarding_sessions WHERE step NOT IN (?, ?) ORDER BY updated_at DESC",
            (OnboardingStep.COMPLETED.value, OnboardingStep.CANCELLED.value),
        ) as cursor:
            rows = await cursor.fetchall()
        return [self._row_to_session(r) for r in rows]

    async def add_bot_admin(self, discord_user_id: int, added_by: int) -> None:
        """Grant bot-admin permission to a Discord user."""
        conn = self._require_conn()
        now = datetime.now(UTC).isoformat()
        await conn.execute(
            """
            INSERT INTO bot_admins (discord_user_id, added_by, added_at)
            VALUES (?, ?, ?)
            ON CONFLICT(discord_user_id) DO UPDATE SET
                added_by = excluded.added_by,
                added_at = excluded.added_at
            """,
            (discord_user_id, added_by, now),
        )
        await conn.commit()

    async def remove_bot_admin(self, discord_user_id: int) -> bool:
        """Revoke dynamic bot-admin permission; returns True if a row was deleted."""
        conn = self._require_conn()
        cursor = await conn.execute(
            "DELETE FROM bot_admins WHERE discord_user_id = ?",
            (discord_user_id,),
        )
        await conn.commit()
        return cursor.rowcount > 0

    async def is_bot_admin(self, discord_user_id: int) -> bool:
        """Check if a Discord user has dynamic bot-admin permission."""
        conn = self._require_conn()
        async with conn.execute(
            "SELECT 1 FROM bot_admins WHERE discord_user_id = ?",
            (discord_user_id,),
        ) as cursor:
            return (await cursor.fetchone()) is not None

    async def list_bot_admins(self) -> list[tuple[int, int, str]]:
        """List all dynamic bot admins as (discord_user_id, added_by, added_at)."""
        conn = self._require_conn()
        async with conn.execute(
            "SELECT discord_user_id, added_by, added_at FROM bot_admins ORDER BY added_at ASC"
        ) as cursor:
            rows = await cursor.fetchall()
        return [(int(r["discord_user_id"]), int(r["added_by"]), str(r["added_at"])) for r in rows]

    @staticmethod
    def _row_to_session(row: aiosqlite.Row) -> OnboardingSession:
        return OnboardingSession(
            discord_user_id=row["discord_user_id"],
            service_key=row["service_key"],
            step=OnboardingStep(row["step"]),
            initiated_by=row["initiated_by"],
            email=row["email"],
            plex_identifier=row["plex_identifier"],
            authentik_user_id=row["authentik_user_id"],
            authentik_invite_url=row["authentik_invite_url"],
            updated_at=row["updated_at"],
        )
