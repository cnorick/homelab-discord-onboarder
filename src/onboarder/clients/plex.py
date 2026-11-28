"""Plex.tv API client for inviting, verifying, and revoking server shares."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from typing import Any

import httpx

from onboarder.config import PlexConfig


@dataclass
class PlexShareStatus:
    """Represents a shared_servers record on plex.tv."""

    share_id: int
    email: str
    username: str
    accepted: bool
    library_section_ids: list[int] = field(default_factory=list)


class PlexClient:
    """Async client for plex.tv shared_servers API."""

    BASE_URL = "https://plex.tv"

    def __init__(
        self,
        config: PlexConfig,
        plex_token: str,
        client_identifier: str = "homelab-discord-onboarder",
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self.config = config
        self._owns_client = http_client is None
        self._client = http_client or httpx.AsyncClient(
            base_url=self.BASE_URL,
            headers={
                "X-Plex-Token": plex_token,
                "X-Plex-Client-Identifier": client_identifier,
                "X-Plex-Product": "homelab-discord-onboarder",
                "Accept": "application/json",
                "Content-Type": "application/json",
            },
            timeout=15.0,
        )

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def list_shared_servers(self) -> list[PlexShareStatus]:
        """List all current and pending server shares for the configured Plex server."""
        resp = await self._client.get(
            f"/api/servers/{self.config.machine_identifier}/shared_servers",
            headers={"Accept": "application/xml"},
        )
        resp.raise_for_status()
        root = ET.fromstring(resp.text)
        shares: list[PlexShareStatus] = []
        for elem in root.findall("SharedServer"):
            section_ids = [
                int(sec.attrib["key"])
                for sec in elem.findall("Section")
                if sec.attrib.get("shared") == "1" and "key" in sec.attrib
            ]
            accepted_at = (elem.attrib.get("acceptedAt") or "").strip()
            shares.append(
                PlexShareStatus(
                    share_id=int(elem.attrib["id"]),
                    email=elem.attrib.get("email", ""),
                    username=elem.attrib.get("username", ""),
                    accepted=bool(accepted_at),
                    library_section_ids=section_ids,
                )
            )
        return shares

    async def find_share(self, identifier: str) -> PlexShareStatus | None:
        """Find a Plex share by email or username (case-insensitive)."""
        target = identifier.strip().lower()
        for share in await self.list_shared_servers():
            if share.email.lower() == target or share.username.lower() == target:
                return share
        return None

    async def invite_user(self, email_or_username: str) -> PlexShareStatus:
        """Invite a plex.tv user to only the configured allowed_library_ids."""
        payload = {
            "machineIdentifier": self.config.machine_identifier,
            "librarySectionIds": list(self.config.allowed_library_ids),
            "invitedEmail": email_or_username.strip(),
            "settings": {
                "allowSync": False,
                "allowChannels": False,
                "allowSubtitleAdmin": False,
                "allowTuners": False,
            },
        }
        resp = await self._client.post("/api/v2/shared_servers", json=payload)
        resp.raise_for_status()
        return self._parse_share(resp.json())

    async def revoke_share(self, share_id: int) -> None:
        """Revoke a Plex server share by its share ID."""
        resp = await self._client.delete(f"/api/v2/shared_servers/{share_id}")
        resp.raise_for_status()

    @staticmethod
    def _parse_share(item: dict[str, Any]) -> PlexShareStatus:
        invited = item.get("invited") or {}
        email = str(item.get("invitedEmail") or invited.get("email") or "")
        username = str(item.get("username") or invited.get("username") or "")
        accepted_at = item.get("acceptedAt")
        accepted = bool(item.get("accepted", False) or accepted_at is not None)
        sections = [
            int(s["id"]) if isinstance(s, dict) else int(s)
            for s in (item.get("librarySectionIds") or item.get("libraries") or [])
        ]
        return PlexShareStatus(
            share_id=int(item["id"]),
            email=email,
            username=username,
            accepted=accepted,
            library_section_ids=sections,
        )
