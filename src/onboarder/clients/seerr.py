"""Seerr / Overseerr REST API client for importing Plex users and binding Discord IDs."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional

import httpx

from onboarder.config import SeerrConfig


@dataclass
class SeerrUser:
    """Subset of Seerr user fields."""

    id: int
    email: str
    plex_username: Optional[str] = None
    discord_id: Optional[str] = None


class SeerrClient:
    """Async client for Seerr /api/v1 endpoints."""

    def __init__(
        self,
        config: SeerrConfig,
        api_key: str,
        http_client: Optional[httpx.AsyncClient] = None,
    ) -> None:
        self.config = config
        self._owns_client = http_client is None
        self._client = http_client or httpx.AsyncClient(
            base_url=config.base_url,
            headers={
                "X-Api-Key": api_key,
                "Content-Type": "application/json",
            },
            timeout=15.0,
        )

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def import_from_plex(self) -> list[SeerrUser]:
        """Trigger Seerr to import/sync users from the linked Plex server."""
        resp = await self._client.post("/api/v1/user/import-from-plex", json={})
        resp.raise_for_status()
        data = resp.json()
        items = data if isinstance(data, list) else data.get("results", [])
        return [self._parse_user(item) for item in items]

    async def find_user(
        self,
        email: Optional[str] = None,
        plex_username: Optional[str] = None,
    ) -> Optional[SeerrUser]:
        """Find a Seerr user by email or Plex username."""
        resp = await self._client.get("/api/v1/user", params={"take": 100})
        resp.raise_for_status()
        results = resp.json().get("results", [])
        target_email = email.strip().lower() if email else None
        target_plex = plex_username.strip().lower() if plex_username else None

        for item in results:
            u = self._parse_user(item)
            if target_email and u.email.lower() == target_email:
                return u
            if target_plex and u.plex_username and u.plex_username.lower() == target_plex:
                return u
        return None

    async def set_discord_notification_id(
        self,
        seerr_user_id: int,
        discord_user_id: int,
    ) -> None:
        """Bind a user's Discord ID in Seerr so request notifications @mention them."""
        resp = await self._client.post(
            f"/api/v1/user/{seerr_user_id}/settings/notifications",
            json={
                "discordEnabled": True,
                "discordId": str(discord_user_id),
            },
        )
        resp.raise_for_status()

    @staticmethod
    def _parse_user(item: dict[str, Any]) -> SeerrUser:
        settings = item.get("settings") or {}
        return SeerrUser(
            id=int(item["id"]),
            email=str(item.get("email", "")),
            plex_username=item.get("plexUsername"),
            discord_id=settings.get("discordId"),
        )
