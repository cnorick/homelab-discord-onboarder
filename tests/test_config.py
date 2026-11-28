"""Tests for configuration loading, validation, and service matching."""

from __future__ import annotations

from pathlib import Path

import pytest

from onboarder.config import AppConfig, load_config


def test_load_example_config() -> None:
    cfg = load_config(Path(__file__).resolve().parent.parent / "config.yaml.example")
    assert cfg.branding.portal_name == "MyHomelab+"
    assert cfg.branding.embed_color_int == 0xE5A00D
    assert cfg.plex is not None
    assert cfg.plex.allowed_library_ids == [1, 2]
    assert "all" in cfg.services


def test_match_service_by_key_and_display_name(sample_config: AppConfig) -> None:
    assert sample_config.match_service("nateflix")[0] == "nateflix"  # type: ignore[index]
    assert sample_config.match_service("NATEFLIX")[0] == "nateflix"  # type: ignore[index]
    assert sample_config.match_service("natable")[0] == "natable"  # type: ignore[index]
    assert sample_config.match_service("unknown") is None
    assert sample_config.match_service(None) is None


def test_requires_plex_without_plex_config_fails(sample_config: AppConfig) -> None:
    data = sample_config.model_dump()
    data["plex"] = None
    with pytest.raises(ValueError, match="plex"):
        AppConfig.model_validate(data)


async def test_dynamic_bot_admins_crud(session_store) -> None:
    assert not await session_store.is_bot_admin(111)
    await session_store.add_bot_admin(111, added_by=4001)
    assert await session_store.is_bot_admin(111)
    admins = await session_store.list_bot_admins()
    assert len(admins) == 1
    assert admins[0][0] == 111
    assert admins[0][1] == 4001
    assert await session_store.remove_bot_admin(111) is True
    assert await session_store.remove_bot_admin(111) is False
    assert not await session_store.is_bot_admin(111)
