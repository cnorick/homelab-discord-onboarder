"""Seerr / Overseerr REST API client for importing Plex users and binding Discord IDs."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import httpx

from onboarder.config import SeerrConfig


@dataclass
class SeerrUser:
    """Subset of Seerr user fields."""

    id: int
    email: str
    plex_username: str | None = None
    discord_id: str | None = None
    request_count: int = 0
    updated_at: str | None = None


class SeerrClient:
    """Async client for Seerr /api/v1 endpoints."""

    def __init__(
        self,
        config: SeerrConfig,
        api_key: str,
        http_client: httpx.AsyncClient | None = None,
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

    async def import_from_plex(self, plex_ids: list[str] | None = None) -> list[SeerrUser]:
        """Trigger Seerr to import/sync users from the linked Plex server."""
        payload = {"plexIds": [str(pid) for pid in plex_ids]} if plex_ids else {}
        resp = await self._client.post("/api/v1/user/import-from-plex", json=payload)
        resp.raise_for_status()
        data = resp.json()
        if isinstance(data, list):
            items = data
        else:
            items = data.get("createdUsers") or data.get("results") or []
        return [self._parse_user(item) for item in items]

    async def find_user(
        self,
        email: str | None = None,
        plex_username: str | None = None,
    ) -> SeerrUser | None:
        """Find a Seerr user by email or Plex username."""
        resp = await self._client.get("/api/v1/user", params={"take": 100})
        resp.raise_for_status()
        results = resp.json().get("results", [])
        target_email = email.strip().lower() if email else None
        target_plex = plex_username.strip().lower() if plex_username else None

        for item in results:
            u = self._parse_user(item)
            if (target_email and u.email.lower() == target_email) or (
                target_plex and u.plex_username and u.plex_username.lower() == target_plex
            ):
                notif_resp = await self._client.get(f"/api/v1/user/{u.id}/settings/notifications")
                if notif_resp.status_code < 400:
                    ids = [str(d) for d in (notif_resp.json().get("discordIds") or []) if d]
                    u.discord_id = ", ".join(ids) if ids else None
                return u
        return None

    async def set_discord_notification_id(
        self,
        seerr_user_id: int,
        discord_user_id: int,
    ) -> None:
        """Bind a user's Discord ID in Seerr so request notifications @mention them."""
        existing_ids: list[str] = []
        get_resp = await self._client.get(f"/api/v1/user/{seerr_user_id}/settings/notifications")
        if get_resp.status_code < 400:
            existing_ids = [str(d) for d in (get_resp.json().get("discordIds") or []) if d]

        target_id = str(discord_user_id)
        if target_id not in existing_ids:
            existing_ids.append(target_id)

        resp = await self._client.post(
            f"/api/v1/user/{seerr_user_id}/settings/notifications",
            json={
                "discordEnabled": True,
                "discordIds": existing_ids,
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
            request_count=int(item.get("requestCount") or 0),
            updated_at=item.get("updatedAt"),
        )
