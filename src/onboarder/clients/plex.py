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
    plex_user_id: str | None = None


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
        self._plex_token = plex_token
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

    async def _get_owner_identity(self) -> tuple[str, str, str]:
        """Return (id, email, username) of the Plex server owner."""
        resp = await self._client.get("/api/v2/user")
        resp.raise_for_status()
        data = resp.json()
        return (
            str(data.get("id", "")),
            str(data.get("email", "")),
            str(data.get("username", "")),
        )

    async def resolve_global_library_ids(self) -> list[int]:
        """Map local library keys (e.g. 1, 2) or global IDs to global plex.tv Section IDs."""
        resp = await self._client.get(
            f"/api/servers/{self.config.machine_identifier}",
            headers={"Accept": "application/xml"},
        )
        resp.raise_for_status()
        root = ET.fromstring(resp.text)
        key_to_id: dict[int, int] = {}
        global_ids: set[int] = set()
        for sec in root.findall(".//Section"):
            if "id" in sec.attrib and "key" in sec.attrib:
                gid = int(sec.attrib["id"])
                key = int(sec.attrib["key"])
                key_to_id[key] = gid
                global_ids.add(gid)

        resolved: list[int] = []
        for configured_id in self.config.allowed_library_ids:
            if configured_id in global_ids:
                resolved.append(configured_id)
            elif configured_id in key_to_id:
                resolved.append(key_to_id[configured_id])
            else:
                raise ValueError(
                    f"Configured Plex library ID {configured_id} not found on server."
                )
        return resolved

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
                    plex_user_id=elem.attrib.get("userID") or None,
                )
            )
        return shares

    async def find_share(self, identifier: str) -> PlexShareStatus | None:
        """Find a Plex share by plex_user_id, email, or username (case-insensitive)."""
        target = identifier.strip().lower()
        for share in await self.list_shared_servers():
            if (
                (share.plex_user_id and share.plex_user_id.lower() == target)
                or share.email.lower() == target
                or share.username.lower() == target
            ):
                return share

        owner_id, owner_email, owner_user = await self._get_owner_identity()
        if target and target in {owner_id.lower(), owner_email.lower(), owner_user.lower()}:
            return PlexShareStatus(
                share_id=0,
                email=owner_email,
                username=owner_user,
                accepted=True,
                library_section_ids=list(self.config.allowed_library_ids),
                plex_user_id=owner_id or None,
            )
        return None

    async def invite_user(self, email_or_username: str) -> PlexShareStatus:
        """Invite a plex.tv user to only the configured allowed_library_ids."""
        target = email_or_username.strip()
        owner_id, owner_email, owner_user = await self._get_owner_identity()
        if target.lower() in {owner_id.lower(), owner_email.lower(), owner_user.lower()}:
            return PlexShareStatus(
                share_id=0,
                email=owner_email,
                username=owner_user,
                accepted=True,
                library_section_ids=list(self.config.allowed_library_ids),
                plex_user_id=owner_id or None,
            )

        global_section_ids = await self.resolve_global_library_ids()
        payload = {
            "machineIdentifier": self.config.machine_identifier,
            "librarySectionIds": global_section_ids,
            "invitedEmail": target,
            "settings": {
                "allowSync": False,
                "allowChannels": False,
                "allowSubtitleAdmin": False,
            },
        }
        resp = await self._client.post("/api/v2/shared_servers", json=payload)
        resp.raise_for_status()
        return self._parse_share(resp.json())

    async def revoke_share(self, share_id: int) -> None:
        """Revoke a Plex server share by its share ID."""
        if share_id == 0:
            return
        resp = await self._client.delete(f"/api/v2/shared_servers/{share_id}")
        resp.raise_for_status()

    async def get_last_watched(self, plex_user_id: str | None) -> tuple[int, str] | None:
        """Return (viewed_at_unix, title) for a user's most recent Plex watch, if available."""
        if not self.config.server_url:
            return None
        account_id = plex_user_id or "1"
        resp = await self._client.get(
            f"{self.config.server_url}/status/sessions/history/all",
            params={
                "accountID": account_id,
                "sort": "viewedAt:desc",
                "X-Plex-Container-Start": 0,
                "X-Plex-Container-Size": 1,
            },
            headers={
                "X-Plex-Token": self._plex_token,
                "Accept": "application/json",
            },
        )
        resp.raise_for_status()
        items = resp.json().get("MediaContainer", {}).get("Metadata", [])
        if not items:
            return None
        first = items[0]
        viewed_at = first.get("viewedAt")
        if viewed_at is None:
            return None
        return int(viewed_at), str(first.get("title", "Unknown"))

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
        uid = item.get("invitedId") or invited.get("id")
        return PlexShareStatus(
            share_id=int(item["id"]),
            email=email,
            username=username,
            accepted=accepted,
            library_section_ids=sections,
            plex_user_id=str(uid) if uid is not None else None,
        )
