"""Tests for AuthentikClient and zero-admin-escalation guardrails."""

from __future__ import annotations

import httpx
import pytest
import respx

from onboarder.clients.authentik import AuthentikClient, SecurityGuardError
from onboarder.config import AuthentikConfig


@pytest.fixture
def ak_config() -> AuthentikConfig:
    return AuthentikConfig(
        base_url="http://authentik:9000",
        public_url="https://auth.example.com",
        invitation_flow_slug="discord-onboarding-enrollment",
    )


@respx.mock
async def test_validate_allowed_groups_passes_for_user_groups(ak_config: AuthentikConfig) -> None:
    respx.get("http://authentik:9000/api/v3/core/groups/grp-1/").mock(
        return_value=httpx.Response(
            200, json={"pk": "grp-1", "name": "Nateflix Users", "is_superuser": False}
        )
    )
    client = AuthentikClient(ak_config, "tok", {"grp-1"})
    try:
        names = await client.validate_allowed_groups()
        assert names == {"grp-1": "Nateflix Users"}
    finally:
        await client.close()


@respx.mock
async def test_validate_allowed_groups_rejects_superuser_group(ak_config: AuthentikConfig) -> None:
    respx.get("http://authentik:9000/api/v3/core/groups/grp-admin/").mock(
        return_value=httpx.Response(
            200, json={"pk": "grp-admin", "name": "Ops Team", "is_superuser": True}
        )
    )
    client = AuthentikClient(ak_config, "tok", {"grp-admin"})
    try:
        with pytest.raises(SecurityGuardError, match="is_superuser=True"):
            await client.validate_allowed_groups()
    finally:
        await client.close()


@respx.mock
async def test_validate_allowed_groups_rejects_admin_name_pattern(
    ak_config: AuthentikConfig,
) -> None:
    respx.get("http://authentik:9000/api/v3/core/groups/grp-adm/").mock(
        return_value=httpx.Response(
            200, json={"pk": "grp-adm", "name": "Mealie Admins", "is_superuser": False}
        )
    )
    client = AuthentikClient(ak_config, "tok", {"grp-adm"})
    try:
        with pytest.raises(SecurityGuardError, match="forbidden pattern"):
            await client.validate_allowed_groups()
    finally:
        await client.close()


async def test_add_user_refuses_non_allowlisted_group(ak_config: AuthentikConfig) -> None:
    client = AuthentikClient(ak_config, "tok", {"grp-user"})
    try:
        with pytest.raises(SecurityGuardError, match="non-allowlisted"):
            await client.add_user_to_groups(42, ["grp-admin"])
    finally:
        await client.close()


@respx.mock
async def test_create_invitation_binds_email_groups_and_discord_id(
    ak_config: AuthentikConfig,
) -> None:
    route = respx.post("http://authentik:9000/api/v3/stages/invitation/invitations/").mock(
        return_value=httpx.Response(201, json={"pk": "inv-abc"})
    )
    client = AuthentikClient(ak_config, "tok", {"grp-user"})
    try:
        url = await client.create_invitation("alice@example.com", 999, ["grp-user"])
        assert url == "https://auth.example.com/if/flow/discord-onboarding-enrollment/?itoken=inv-abc"
        sent = route.calls[0].request.content.decode()
        assert '"email":"alice@example.com"' in sent or '"email": "alice@example.com"' in sent
        assert '"discord_id"' in sent
    finally:
        await client.close()
