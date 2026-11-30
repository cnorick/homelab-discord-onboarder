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
    respx.get("https://plex.tv/api/v2/user").mock(
        return_value=httpx.Response(200, json={"email": "owner@example.com", "username": "owner"})
    )
    respx.get("https://plex.tv/api/servers/machine-123").mock(
        return_value=httpx.Response(
            200,
            text="""<?xml version="1.0" encoding="UTF-8"?>
            <MediaContainer>
              <Server>
                <Section id="1001" key="1" title="Movies"/>
                <Section id="1002" key="2" title="TV Shows"/>
                <Section id="1003" key="3" title="Home Videos"/>
              </Server>
            </MediaContainer>""",
        )
    )
    route = respx.post("https://plex.tv/api/v2/shared_servers").mock(
        return_value=httpx.Response(
            200,
            json={
                "id": 77,
                "invitedEmail": "bob@example.com",
                "accepted": False,
                "librarySectionIds": [1001, 1002],
            },
        )
    )
    client = PlexClient(cfg, "plex-tok")
    try:
        share = await client.invite_user("bob@example.com")
        assert share.share_id == 77
        assert not share.accepted
        payload = json.loads(route.calls[0].request.content)
        assert payload["librarySectionIds"] == [1001, 1002]
        assert 1003 not in payload["librarySectionIds"]  # Home Videos never included
    finally:
        await client.close()


@respx.mock
async def test_plex_list_shared_servers_parses_xml() -> None:
    cfg = PlexConfig(
        server_name="TestPlex",
        machine_identifier="machine-123",
        allowed_library_ids=[1, 2],
        watch_url="https://plex.example.com",
    )
    xml_body = """<?xml version="1.0" encoding="UTF-8"?>
    <MediaContainer size="1">
      <SharedServer id="99" username="aliceplex" email="alice@example.com" acceptedAt="1722002824">
        <Section id="10" key="1" title="Movies" type="movie" shared="1"/>
        <Section id="11" key="2" title="TV Shows" type="show" shared="1"/>
        <Section id="12" key="3" title="Home Videos" type="movie" shared="0"/>
      </SharedServer>
    </MediaContainer>"""
    respx.get("https://plex.tv/api/servers/machine-123/shared_servers").mock(
        return_value=httpx.Response(200, text=xml_body)
    )
    client = PlexClient(cfg, "plex-tok")
    try:
        share = await client.find_share("alice@example.com")
        assert share is not None
        assert share.share_id == 99
        assert share.accepted is True
        assert share.library_section_ids == [1, 2]
    finally:
        await client.close()


@respx.mock
async def test_plex_get_last_watched() -> None:
    cfg = PlexConfig(
        server_name="TestPlex",
        machine_identifier="machine-123",
        allowed_library_ids=[1, 2],
        watch_url="https://plex.example.com",
        server_url="https://plex.example.com",
    )
    respx.get("https://plex.example.com/status/sessions/history/all").mock(
        return_value=httpx.Response(
            200,
            json={"MediaContainer": {"Metadata": [{"viewedAt": 1795733658, "title": "Frosty"}]}},
        )
    )
    client = PlexClient(cfg, "plex-tok")
    try:
        res = await client.get_last_watched("60913853")
        assert res == (1795733658, "Frosty")
    finally:
        await client.close()


@respx.mock
async def test_plex_find_share_matches_owner_by_id() -> None:
    cfg = PlexConfig(
        server_name="TestPlex",
        machine_identifier="machine-123",
        allowed_library_ids=[1, 2],
        watch_url="https://plex.example.com",
    )
    respx.get("https://plex.tv/api/servers/machine-123/shared_servers").mock(
        return_value=httpx.Response(200, text="<MediaContainer size='0'/>")
    )
    respx.get("https://plex.tv/api/v2/user").mock(
        return_value=httpx.Response(
            200, json={"id": 56844050, "email": "owner@example.com", "username": "tater99"}
        )
    )
    client = PlexClient(cfg, "plex-tok")
    try:
        share = await client.find_share("56844050")
        assert share is not None
        assert share.share_id == 0
        assert share.username == "tater99"
        assert share.accepted is True
    finally:
        await client.close()


@respx.mock
async def test_seerr_import_and_discord_binding() -> None:
    cfg = SeerrConfig(base_url="http://seerr:5055", public_url="https://requests.example.com")
    import_route = respx.post("http://seerr:5055/api/v1/user/import-from-plex").mock(
        return_value=httpx.Response(201, json={"createdUsers": [], "refreshedUsers": 1})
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
    respx.get("http://seerr:5055/api/v1/user/12/settings/notifications").mock(
        return_value=httpx.Response(200, json={"discordIds": []})
    )
    notif_route = respx.post("http://seerr:5055/api/v1/user/12/settings/notifications").mock(
        return_value=httpx.Response(200, json={"discordIds": ["5555"]})
    )
    client = SeerrClient(cfg, "seerr-key")
    try:
        await client.import_from_plex(plex_ids=["60913853"])
        assert json.loads(import_route.calls[0].request.content) == {"plexIds": ["60913853"]}
        user = await client.find_user(plex_username="bobplex")
        assert user is not None and user.id == 12
        await client.set_discord_notification_id(user.id, 5555)
        body = json.loads(notif_route.calls[0].request.content)
        assert body["discordEnabled"] is True
        assert body["discordIds"] == ["5555"]
    finally:
        await client.close()
