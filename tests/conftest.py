"""Shared pytest fixtures for homelab-discord-onboarder."""

from __future__ import annotations

from pathlib import Path

import pytest

from onboarder.config import (
    AppConfig,
    AuthentikConfig,
    BrandingConfig,
    DiscordConfig,
    PlexConfig,
    SeerrConfig,
    ServiceConfig,
    ServiceLink,
)
from onboarder.db import SessionStore


@pytest.fixture
def sample_config() -> AppConfig:
    return AppConfig(
        branding=BrandingConfig(
            portal_name="TestHub+",
            embed_color="#E5A00D",
            portal_url="https://auth.example.com",
            footer_text="TestHub+ Onboarding",
        ),
        discord=DiscordConfig(
            guild_id=1001,
            admin_channel_id=2001,
            admin_role_ids=[3001],
            admin_user_ids=[4001],
        ),
        authentik=AuthentikConfig(
            base_url="http://authentik:9000",
            public_url="https://auth.example.com",
            invitation_flow_slug="discord-onboarding-enrollment",
        ),
        plex=PlexConfig(
            server_name="TestPlex",
            machine_identifier="machine-123",
            allowed_library_ids=[1, 2],
            watch_url="https://plex.example.com",
        ),
        seerr=SeerrConfig(
            base_url="http://seerr:5055",
            public_url="https://requests.example.com",
            enable_discord_notifications=True,
        ),
        services={
            "nateflix": ServiceConfig(
                display_name="Nateflix",
                description="Movies & TV",
                requires_plex=True,
                authentik_group_ids=["grp-nateflix"],
                links=[ServiceLink(label="Watch", url="https://plex.example.com")],
            ),
            "natable": ServiceConfig(
                display_name="Natable",
                description="Books & Audiobooks",
                requires_plex=False,
                authentik_group_ids=["grp-natable"],
                links=[ServiceLink(label="Listen", url="https://books.example.com")],
            ),
            "all": ServiceConfig(
                display_name="All",
                description="All apps",
                requires_plex=True,
                authentik_group_ids=["grp-all"],
            ),
        },
    )


@pytest.fixture
async def session_store(tmp_path: Path) -> SessionStore:
    store = SessionStore(tmp_path / "test.db")
    await store.init()
    yield store
    await store.close()
