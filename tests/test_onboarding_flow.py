"""End-to-end state machine tests for OnboardingOrchestrator."""

from __future__ import annotations

from unittest.mock import AsyncMock

from onboarder.clients.authentik import AuthentikUser
from onboarder.clients.plex import PlexShareStatus
from onboarder.clients.seerr import SeerrUser
from onboarder.config import AppConfig
from onboarder.db import OnboardingStep, SessionStore
from onboarder.flows.onboarding import OnboardingOrchestrator


def _make_orchestrator(
    config: AppConfig,
    store: SessionStore,
    ak_by_discord: AuthentikUser | None = None,
    ak_by_email: AuthentikUser | None = None,
    plex_share: PlexShareStatus | None = None,
    plex_invite_result: PlexShareStatus | None = None,
) -> tuple[OnboardingOrchestrator, AsyncMock, AsyncMock, AsyncMock]:
    ak = AsyncMock()
    ak.find_user_by_discord_id.return_value = ak_by_discord
    ak.find_user_by_email.return_value = ak_by_email
    ak.create_user.return_value = AuthentikUser(
        pk=77,
        username="newuser",
        email="user@example.com",
        name="New User",
        groups=[],
        attributes={},
    )
    ak.create_recovery_link.return_value = "https://auth.example.com/if/flow/default-password-change/?itoken=rec1"

    plex = AsyncMock()
    plex.find_share.return_value = plex_share
    plex.invite_user.return_value = plex_invite_result or PlexShareStatus(
        share_id=10, email="user@example.com", username="userplex", accepted=False
    )

    seerr = AsyncMock()
    seerr.import_from_plex.return_value = []
    seerr.find_user.return_value = SeerrUser(id=9, email="user@example.com", plex_username="userplex")

    orch = OnboardingOrchestrator(config, store, ak, plex, seerr)
    return orch, ak, plex, seerr


async def test_new_natable_user_is_precreated_without_plex(
    sample_config: AppConfig, session_store: SessionStore
) -> None:
    orch, ak, plex, _ = _make_orchestrator(sample_config, session_store)

    res1 = await orch.start_onboarding(discord_user_id=700, service_key="natable", initiated_by=4001)
    assert res1.step == OnboardingStep.AWAITING_EMAIL

    res2 = await orch.submit_email_and_plex(
        discord_user_id=700,
        email="reader@example.com",
        username="reader_discord",
        display_name="Reader",
    )
    assert res2.step == OnboardingStep.COMPLETED
    assert res2.invite_url is None
    assert res2.recovery_url == "https://auth.example.com/if/flow/default-password-change/?itoken=rec1"
    plex.invite_user.assert_not_called()
    ak.create_user.assert_awaited_once_with(
        username="reader_discord",
        name="Reader",
        email="reader@example.com",
        discord_user_id=700,
    )
    ak.add_user_to_groups.assert_awaited_once_with(77, ["grp-natable"])


async def test_new_nateflix_user_flows_through_plex_seerr_and_precreates_authentik(
    sample_config: AppConfig, session_store: SessionStore
) -> None:
    orch, ak, plex, seerr = _make_orchestrator(sample_config, session_store)

    res1 = await orch.start_onboarding(discord_user_id=800, service_key="nateflix", initiated_by=4001)
    assert res1.step == OnboardingStep.AWAITING_EMAIL

    res2 = await orch.submit_email_and_plex(
        discord_user_id=800, email="watcher@example.com", plex_identifier="watcherplex"
    )
    assert res2.step == OnboardingStep.AWAITING_PLEX_ACCEPT
    plex.invite_user.assert_awaited_once_with("watcherplex")

    # User accepts Plex invite
    plex.find_share.return_value = PlexShareStatus(
        share_id=10,
        email="watcher@example.com",
        username="watcherplex",
        accepted=True,
        library_section_ids=[1, 2],
        plex_user_id="60913853",
    )
    res3 = await orch.check_plex_accepted(
        discord_user_id=800, username="watcher_discord", display_name="Watcher"
    )
    assert res3.step == OnboardingStep.COMPLETED
    assert res3.invite_url is None
    assert res3.seerr_synced is True
    seerr.import_from_plex.assert_awaited_once_with(plex_ids=["60913853"])
    seerr.set_discord_notification_id.assert_awaited_once_with(9, 800)
    ak.create_user.assert_awaited_once()
    ak.add_user_to_groups.assert_awaited_once_with(77, ["grp-nateflix"])
    ak.set_plex_user_id.assert_awaited_once_with(77, "60913853", {})


async def test_existing_linked_user_adding_extra_service_skips_prompts(
    sample_config: AppConfig, session_store: SessionStore
) -> None:
    existing = AuthentikUser(
        pk=55,
        username="alice",
        email="alice@example.com",
        name="Alice",
        groups=["grp-nateflix"],
        attributes={"discord_id": "900"},
    )
    orch, ak, plex, _ = _make_orchestrator(sample_config, session_store, ak_by_discord=existing)

    res = await orch.start_onboarding(discord_user_id=900, service_key="natable", initiated_by=4001)
    assert res.step == OnboardingStep.COMPLETED
    ak.add_user_to_groups.assert_awaited_once_with(55, ["grp-natable"])
    ak.create_invitation.assert_not_called()
    plex.invite_user.assert_not_called()


async def test_link_existing_user_by_username(
    sample_config: AppConfig, session_store: SessionStore
) -> None:
    existing = AuthentikUser(
        pk=55,
        username="alice",
        email="alice@example.com",
        name="Alice",
        groups=["grp-nateflix"],
        attributes={},
    )
    orch, ak, _, seerr = _make_orchestrator(sample_config, session_store)
    ak.find_user_by_username.return_value = existing
    seerr.find_user.return_value = SeerrUser(id=12, email="alice@example.com")

    ak_user, seerr_synced = await orch.link_existing_user(discord_user_id=901, account="alice")
    assert ak_user.username == "alice"
    assert seerr_synced is True
    ak.set_discord_id.assert_awaited_once_with(55, 901, {})
    seerr.set_discord_notification_id.assert_awaited_once_with(12, 901)
