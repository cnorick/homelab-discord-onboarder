"""Tests for PlexClient (library isolation) and SeerrClient."""

from __future__ import annotations

import json

import httpx
import respx

from onboarder.clients.plex import PlexClient
from onboarder.clients.seerr import SeerrClient
from onboarder.config import PlexConfig, SeerrConfig


@respx.mock
async def test_plex_invite_only_shares_allowed_libraries() -> None:
    cfg = PlexConfig(
        server_name="TestPlex",
        machine_identifier="machine-123",
        allowed_library_ids=[1, 2],
        watch_url="https://plex.example.com",
    )
    route = respx.post("https://plex.tv/api/v2/shared_servers").mock(
        return_value=httpx.Response(
            200,
            json={
                "id": 77,
                "invitedEmail": "bob@example.com",
                "accepted": False,
                "librarySectionIds": [1, 2],
            },
        )
    )
    client = PlexClient(cfg, "plex-tok")
    try:
        share = await client.invite_user("bob@example.com")
        assert share.share_id == 77
        assert not share.accepted
        payload = json.loads(route.calls[0].request.content)
        assert payload["librarySectionIds"] == [1, 2]
        assert 3 not in payload["librarySectionIds"]  # Home Videos never included
    finally:
        await client.close()


@respx.mock
async def test_seerr_import_and_discord_binding() -> None:
    cfg = SeerrConfig(base_url="http://seerr:5055", public_url="https://requests.example.com")
    respx.post("http://seerr:5055/api/v1/user/import-from-plex").mock(
        return_value=httpx.Response(200, json=[])
    )
    respx.get("http://seerr:5055/api/v1/user").mock(
        return_value=httpx.Response(
            200,
            json={
                "results": [
                    {
                        "id": 12,
                        "email": "bob@example.com",
                        "plexUsername": "bobplex",
                        "settings": {},
                    }
                ]
            },
        )
    )
    notif_route = respx.post("http://seerr:5055/api/v1/user/12/settings/notifications").mock(
        return_value=httpx.Response(200, json={"discordId": "5555"})
    )
    client = SeerrClient(cfg, "seerr-key")
    try:
        await client.import_from_plex()
        user = await client.find_user(plex_username="bobplex")
        assert user is not None and user.id == 12
        await client.set_discord_notification_id(user.id, 5555)
        body = json.loads(notif_route.calls[0].request.content)
        assert body["discordEnabled"] is True
        assert body["discordId"] == "5555"
    finally:
        await client.close()
