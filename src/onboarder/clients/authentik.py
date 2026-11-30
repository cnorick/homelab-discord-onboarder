"""Authentik REST API v3 client with strict non-admin group allowlist enforcement."""

from __future__ import annotations

import fnmatch
import json
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx

from onboarder.config import AuthentikConfig


class SecurityGuardError(Exception):
    """Raised when an operation attempts to touch a forbidden or non-allowlisted group."""


@dataclass
class AuthentikUser:
    """Subset of Authentik user fields used by the onboarding bot."""

    pk: int
    username: str
    email: str
    name: str
    groups: list[str] = field(default_factory=list)
    attributes: dict[str, Any] = field(default_factory=dict)
    is_active: bool = True
    last_login: str | None = None
    date_joined: str | None = None
    user_type: str = "internal"


class AuthentikClient:
    """Async client for Authentik v3 REST API."""

    def __init__(
        self,
        config: AuthentikConfig,
        api_token: str,
        allowed_group_ids: set[str],
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self.config = config
        self.allowed_group_ids = set(allowed_group_ids)
        self._owns_client = http_client is None
        self._client = http_client or httpx.AsyncClient(
            base_url=config.base_url,
            headers={
                "Authorization": f"Bearer {api_token}",
                "Content-Type": "application/json",
            },
            timeout=15.0,
        )

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    def _assert_groups_allowed(self, group_ids: list[str]) -> None:
        """Verify every target group UUID is explicitly in the non-admin allowlist."""
        disallowed = [gid for gid in group_ids if gid not in self.allowed_group_ids]
        if disallowed:
            raise SecurityGuardError(
                f"Refusing to modify non-allowlisted Authentik group(s): {disallowed}"
            )

    def _assert_group_safe(self, group_data: dict[str, Any]) -> None:
        """Verify an Authentik group object is not a superuser or admin group."""
        name = str(group_data.get("name", ""))
        if group_data.get("is_superuser"):
            raise SecurityGuardError(
                f"Authentik group '{name}' ({group_data.get('pk')}) has is_superuser=True."
            )
        for pattern in self.config.forbidden_group_patterns:
            if fnmatch.fnmatch(name.lower(), pattern.lower()):
                raise SecurityGuardError(
                    f"Authentik group '{name}' matches forbidden pattern '{pattern}'."
                )

    async def validate_allowed_groups(self) -> dict[str, str]:
        """Fetch all allowlisted groups from Authentik and verify none are admin/superuser."""
        group_names: dict[str, str] = {}
        for gid in sorted(self.allowed_group_ids):
            resp = await self._client.get(f"/api/v3/core/groups/{gid}/")
            resp.raise_for_status()
            data = resp.json()
            self._assert_group_safe(data)
            group_names[gid] = str(data.get("name", gid))
        return group_names

    async def find_user_by_discord_id(self, discord_user_id: int) -> AuthentikUser | None:
        """Look up an Authentik user by their stored Discord ID attribute."""
        attr_key = self.config.discord_id_attribute
        target = str(discord_user_id)
        resp = await self._client.get(
            "/api/v3/core/users/",
            params={"attributes": json.dumps({attr_key: target}), "page_size": 50},
        )
        resp.raise_for_status()
        for item in resp.json().get("results", []):
            attrs = item.get("attributes") or {}
            if str(attrs.get(attr_key, "")) == target:
                return self._parse_user(item)
        return None

    async def find_user_by_email(self, email: str) -> AuthentikUser | None:
        """Look up an Authentik user by exact (case-insensitive) email."""
        resp = await self._client.get(
            "/api/v3/core/users/",
            params={"email": email.strip(), "page_size": 50},
        )
        resp.raise_for_status()
        target = email.strip().lower()
        for item in resp.json().get("results", []):
            if str(item.get("email", "")).strip().lower() == target:
                return self._parse_user(item)
        return None

    async def find_user_by_username(self, username: str) -> AuthentikUser | None:
        """Look up an Authentik user by exact (case-insensitive) username."""
        resp = await self._client.get(
            "/api/v3/core/users/",
            params={"username": username.strip(), "page_size": 50},
        )
        resp.raise_for_status()
        target = username.strip().lower()
        for item in resp.json().get("results", []):
            if str(item.get("username", "")).strip().lower() == target:
                return self._parse_user(item)
        return None

    async def list_users(self) -> list[AuthentikUser]:
        """List all Authentik users (handles pagination)."""
        users: list[AuthentikUser] = []
        page = 1
        while True:
            resp = await self._client.get(
                "/api/v3/core/users/",
                params={"page": page, "page_size": 200},
            )
            resp.raise_for_status()
            payload = resp.json()
            for item in payload.get("results", []):
                users.append(self._parse_user(item))
            pagination = payload.get("pagination") or {}
            if not pagination.get("next"):
                break
            page += 1
        return users

    async def set_user_attributes(
        self,
        user_id: int,
        updates: dict[str, Any],
        existing_attributes: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Merge and persist attributes on an Authentik user."""
        merged = dict(existing_attributes or {})
        merged.update(updates)
        resp = await self._client.patch(
            f"/api/v3/core/users/{user_id}/",
            json={"attributes": merged},
        )
        resp.raise_for_status()
        return merged

    async def set_discord_id(
        self,
        user_id: int,
        discord_user_id: int,
        existing_attributes: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Persist the user's Discord ID in Authentik user attributes."""
        return await self.set_user_attributes(
            user_id,
            {self.config.discord_id_attribute: str(discord_user_id)},
            existing_attributes,
        )

    async def set_plex_user_id(
        self,
        user_id: int,
        plex_user_id: str,
        existing_attributes: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Persist the user's Plex user ID in Authentik user attributes."""
        return await self.set_user_attributes(
            user_id,
            {self.config.plex_user_id_attribute: str(plex_user_id)},
            existing_attributes,
        )

    async def create_user(
        self,
        username: str,
        name: str,
        email: str,
        discord_user_id: int,
    ) -> AuthentikUser:
        """Create an internal Authentik user pre-linked to their Discord ID."""
        sanitized = re.sub(r"[^a-z0-9_.-]", "", username.strip().lower())
        base = sanitized or f"user_{discord_user_id}"
        candidate = base[:100]
        if await self.find_user_by_username(candidate) is not None:
            candidate = f"{base[:85]}_{discord_user_id % 10000}"
            if await self.find_user_by_username(candidate) is not None:
                candidate = f"user_{discord_user_id}"

        payload = {
            "username": candidate,
            "name": (name or candidate).strip()[:150],
            "email": email.strip(),
            "type": "internal",
            "is_active": True,
            "attributes": {
                self.config.discord_id_attribute: str(discord_user_id),
            },
        }
        resp = await self._client.post("/api/v3/core/users/", json=payload)
        resp.raise_for_status()
        return self._parse_user(resp.json())

    async def create_recovery_link(self, user_id: int) -> str | None:
        """Create a single-use password-setup link for a user (fallback when no Plex/Google)."""
        resp = await self._client.post(f"/api/v3/core/users/{user_id}/recovery/", json={})
        if resp.status_code >= 400:
            return None
        link = str(resp.json().get("link", ""))
        if not link:
            return None
        if link.startswith(self.config.base_url):
            return self.config.public_url + link[len(self.config.base_url) :]
        if link.startswith("/"):
            return f"{self.config.public_url}{link}"
        return link

    async def add_user_to_groups(self, user_id: int, group_ids: list[str]) -> None:
        """Add an Authentik user to one or more allowlisted non-admin groups."""
        self._assert_groups_allowed(group_ids)
        for gid in group_ids:
            resp = await self._client.post(
                f"/api/v3/core/groups/{gid}/add_user/",
                json={"pk": user_id},
            )
            resp.raise_for_status()

    async def remove_user_from_groups(self, user_id: int, group_ids: list[str]) -> None:
        """Remove an Authentik user from one or more allowlisted non-admin groups."""
        self._assert_groups_allowed(group_ids)
        for gid in group_ids:
            resp = await self._client.post(
                f"/api/v3/core/groups/{gid}/remove_user/",
                json={"pk": user_id},
            )
            resp.raise_for_status()

    async def create_invitation(
        self,
        email: str,
        discord_user_id: int,
        group_ids: list[str],
    ) -> str:
        """Create a single-use Authentik invitation pre-bound with email, discord_id, and groups."""
        self._assert_groups_allowed(group_ids)
        expires = (
            datetime.now(UTC) + timedelta(hours=self.config.invite_ttl_hours)
        ).isoformat()
        payload = {
            "name": f"discord-{discord_user_id}-{int(datetime.now(UTC).timestamp())}",
            "expires": expires,
            "single_use": True,
            "fixed_data": {
                "email": email.strip(),
                "groups": group_ids,
                "attributes": {
                    self.config.discord_id_attribute: str(discord_user_id),
                },
            },
        }
        resp = await self._client.post(
            "/api/v3/stages/invitation/invitations/",
            json=payload,
        )
        resp.raise_for_status()
        invite_pk = resp.json()["pk"]
        return f"{self.config.public_url}/if/flow/{self.config.invitation_flow_slug}/?itoken={invite_pk}"

    @staticmethod
    def _parse_user(item: dict[str, Any]) -> AuthentikUser:
        return AuthentikUser(
            pk=int(item["pk"]),
            username=str(item.get("username", "")),
            email=str(item.get("email", "")),
            name=str(item.get("name", "")),
            groups=[str(g) for g in (item.get("groups") or [])],
            attributes=dict(item.get("attributes") or {}),
            is_active=bool(item.get("is_active", True)),
            last_login=item.get("last_login"),
            date_joined=item.get("date_joined"),
            user_type=str(item.get("type", "internal")),
        )
