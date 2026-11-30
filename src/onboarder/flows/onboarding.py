"""State machine orchestrating Discord -> Plex -> Seerr -> Authentik onboarding."""

from __future__ import annotations

import logging
from dataclasses import dataclass

from onboarder.clients.authentik import AuthentikClient, AuthentikUser
from onboarder.clients.plex import PlexClient, PlexShareStatus
from onboarder.clients.seerr import SeerrClient
from onboarder.config import AppConfig, ServiceConfig
from onboarder.db import OnboardingSession, OnboardingStep, SessionStore

logger = logging.getLogger(__name__)


@dataclass
class FlowResult:
    """Outcome of an onboarding state transition."""

    step: OnboardingStep
    session: OnboardingSession
    service: ServiceConfig
    authentik_user: AuthentikUser | None = None
    plex_share: PlexShareStatus | None = None
    invite_url: str | None = None
    recovery_url: str | None = None
    seerr_synced: bool = False
    message: str = ""


class OnboardingOrchestrator:
    """Coordinates user lookups, Plex invites, Seerr sync, and Authentik provisioning."""

    def __init__(
        self,
        config: AppConfig,
        store: SessionStore,
        authentik: AuthentikClient,
        plex: PlexClient | None = None,
        seerr: SeerrClient | None = None,
    ) -> None:
        self.config = config
        self.store = store
        self.authentik = authentik
        self.plex = plex
        self.seerr = seerr

    async def start_onboarding(
        self,
        discord_user_id: int,
        service_key: str,
        initiated_by: int,
    ) -> FlowResult:
        """Begin or advance onboarding when an admin runs /add-user."""
        service = self.config.services[service_key]
        ak_user = await self.authentik.find_user_by_discord_id(discord_user_id)

        if ak_user is None:
            session = OnboardingSession(
                discord_user_id=discord_user_id,
                service_key=service_key,
                step=OnboardingStep.AWAITING_EMAIL,
                initiated_by=initiated_by,
            )
            await self.store.upsert(session)
            return FlowResult(
                step=session.step,
                session=session,
                service=service,
                message="Need user's email (and Plex account if required) to check existing accounts.",
            )

        session = OnboardingSession(
            discord_user_id=discord_user_id,
            service_key=service_key,
            step=OnboardingStep.AWAITING_PLEX_ACCOUNT,
            initiated_by=initiated_by,
            email=ak_user.email,
            authentik_user_id=ak_user.pk,
        )

        if service.requires_plex:
            if self.plex is None:
                raise RuntimeError("Service requires Plex, but PlexClient is not configured.")
            share = await self.plex.find_share(ak_user.email)
            if share is None:
                session.step = OnboardingStep.AWAITING_PLEX_ACCOUNT
                await self.store.upsert(session)
                return FlowResult(
                    step=session.step,
                    session=session,
                    service=service,
                    authentik_user=ak_user,
                    message="Authentik account found, but no Plex share exists yet.",
                )
            session.plex_identifier = share.email or share.username
            if not share.accepted:
                session.step = OnboardingStep.AWAITING_PLEX_ACCEPT
                await self.store.upsert(session)
                return FlowResult(
                    step=session.step,
                    session=session,
                    service=service,
                    authentik_user=ak_user,
                    plex_share=share,
                    message="Plex invite is pending acceptance.",
                )
            return await self._finalize_plex_and_authentik(session, service, share, ak_user)

        return await self._finalize_authentik(session, service, ak_user)

    async def submit_email_and_plex(
        self,
        discord_user_id: int,
        email: str,
        plex_identifier: str | None = None,
        username: str | None = None,
        display_name: str | None = None,
    ) -> FlowResult:
        """Process the user's submitted email (and optional Plex email/username)."""
        session = await self.store.get(discord_user_id)
        if session is None:
            raise ValueError("No active onboarding session found for this user.")

        service = self.config.services[session.service_key]
        cleaned_email = email.strip()
        session.email = cleaned_email

        ak_user = await self.authentik.find_user_by_email(cleaned_email)
        if ak_user is not None:
            await self.authentik.set_discord_id(ak_user.pk, discord_user_id, ak_user.attributes)
            session.authentik_user_id = ak_user.pk

        if service.requires_plex:
            if self.plex is None:
                raise RuntimeError("Service requires Plex, but PlexClient is not configured.")
            plex_id = (plex_identifier or cleaned_email).strip()
            session.plex_identifier = plex_id

            share = await self.plex.find_share(plex_id)
            if share is None:
                share = await self.plex.invite_user(plex_id)

            if not share.accepted:
                session.step = OnboardingStep.AWAITING_PLEX_ACCEPT
                await self.store.upsert(session)
                return FlowResult(
                    step=session.step,
                    session=session,
                    service=service,
                    authentik_user=ak_user,
                    plex_share=share,
                    message="Plex server invite sent; waiting for user to accept.",
                )

            return await self._finalize_plex_and_authentik(
                session, service, share, ak_user, username=username, display_name=display_name
            )

        return await self._finalize_authentik(
            session, service, ak_user, username=username, display_name=display_name
        )

    async def check_plex_accepted(
        self,
        discord_user_id: int,
        username: str | None = None,
        display_name: str | None = None,
    ) -> FlowResult:
        """Verify whether the user has accepted their Plex server invite."""
        session = await self.store.get(discord_user_id)
        if session is None:
            raise ValueError("No active onboarding session found for this user.")

        service = self.config.services[session.service_key]
        if self.plex is None:
            raise RuntimeError("PlexClient is not configured.")

        lookup = session.plex_identifier or session.email or ""
        share = await self.plex.find_share(lookup)
        if share is None or not share.accepted:
            session.step = OnboardingStep.AWAITING_PLEX_ACCEPT
            await self.store.upsert(session)
            return FlowResult(
                step=session.step,
                session=session,
                service=service,
                plex_share=share,
                message="Plex invite has not been accepted yet.",
            )

        ak_user = None
        if session.authentik_user_id is not None:
            ak_user = await self.authentik.find_user_by_discord_id(discord_user_id)
        elif session.email:
            ak_user = await self.authentik.find_user_by_email(session.email)

        return await self._finalize_plex_and_authentik(
            session, service, share, ak_user, username=username, display_name=display_name
        )

    async def _finalize_plex_and_authentik(
        self,
        session: OnboardingSession,
        service: ServiceConfig,
        share: PlexShareStatus,
        ak_user: AuthentikUser | None,
        username: str | None = None,
        display_name: str | None = None,
    ) -> FlowResult:
        """Import Plex user into Seerr (binding Discord ID), then provision Authentik."""
        seerr_synced = False
        if self.seerr is not None:
            try:
                if share.plex_user_id:
                    await self.seerr.import_from_plex(plex_ids=[share.plex_user_id])
                seerr_user = await self.seerr.find_user(
                    email=share.email or session.email,
                    plex_username=share.username,
                )
                if (
                    seerr_user is not None
                    and self.config.seerr is not None
                    and self.config.seerr.enable_discord_notifications
                ):
                    await self.seerr.set_discord_notification_id(
                        seerr_user.id, session.discord_user_id
                    )
                    seerr_synced = True
            except Exception:
                logger.exception("Seerr sync failed for discord_user_id=%s", session.discord_user_id)

        result = await self._finalize_authentik(
            session, service, ak_user, username=username, display_name=display_name
        )
        if share.plex_user_id and result.authentik_user is not None:
            result.authentik_user.attributes = await self.authentik.set_plex_user_id(
                result.authentik_user.pk,
                share.plex_user_id,
                result.authentik_user.attributes,
            )
        result.plex_share = share
        result.seerr_synced = seerr_synced
        return result

    async def _finalize_authentik(
        self,
        session: OnboardingSession,
        service: ServiceConfig,
        ak_user: AuthentikUser | None,
        username: str | None = None,
        display_name: str | None = None,
    ) -> FlowResult:
        """Create Authentik user if needed and add them to allowlisted group(s)."""
        newly_created = False
        if ak_user is None:
            if not session.email:
                raise ValueError("Cannot create Authentik user without an email address.")
            fallback_user = session.email.split("@")[0]
            ak_user = await self.authentik.create_user(
                username=username or fallback_user,
                name=display_name or username or fallback_user,
                email=session.email,
                discord_user_id=session.discord_user_id,
            )
            newly_created = True

        await self.authentik.add_user_to_groups(ak_user.pk, service.authentik_group_ids)
        recovery_url: str | None = None
        if newly_created and not service.requires_plex:
            recovery_url = await self.authentik.create_recovery_link(ak_user.pk)

        session.authentik_user_id = ak_user.pk
        session.step = OnboardingStep.COMPLETED
        await self.store.upsert(session)
        return FlowResult(
            step=OnboardingStep.COMPLETED,
            session=session,
            service=service,
            authentik_user=ak_user,
            recovery_url=recovery_url,
            message="Provisioned Authentik user and assigned group(s).",
        )

    async def link_existing_user(
        self,
        discord_user_id: int,
        account: str,
    ) -> tuple[AuthentikUser, bool]:
        """Link an existing Discord member to an Authentik account by username or email."""
        cleaned = account.strip()
        ak_user: AuthentikUser | None = None
        if "@" in cleaned:
            ak_user = await self.authentik.find_user_by_email(cleaned)
            if ak_user is None:
                ak_user = await self.authentik.find_user_by_username(cleaned)
        else:
            ak_user = await self.authentik.find_user_by_username(cleaned)
            if ak_user is None:
                ak_user = await self.authentik.find_user_by_email(cleaned)

        if ak_user is None:
            raise ValueError(f"No Authentik account found matching '{cleaned}'.")

        await self.authentik.set_discord_id(ak_user.pk, discord_user_id, ak_user.attributes)

        seerr_synced = False
        if (
            self.seerr is not None
            and self.config.seerr is not None
            and self.config.seerr.enable_discord_notifications
        ):
            seerr_user = await self.seerr.find_user(email=ak_user.email)
            if seerr_user is not None:
                await self.seerr.set_discord_notification_id(seerr_user.id, discord_user_id)
                seerr_synced = True

        return ak_user, seerr_synced

    async def remove_service(
        self,
        discord_user_id: int,
        service_key: str | None = None,
        revoke_plex: bool = False,
    ) -> tuple[list[str], bool]:
        """Remove a user from allowlisted Authentik groups and optionally revoke Plex share."""
        ak_user = await self.authentik.find_user_by_discord_id(discord_user_id)
        if ak_user is None:
            raise ValueError("User is not linked to an Authentik account.")

        if service_key is not None:
            service = self.config.services[service_key]
            target_groups = [g for g in service.authentik_group_ids if g in ak_user.groups]
        else:
            allowed = self.config.allowed_group_ids()
            target_groups = [g for g in ak_user.groups if g in allowed]

        if target_groups:
            await self.authentik.remove_user_from_groups(ak_user.pk, target_groups)

        plex_revoked = False
        if revoke_plex and self.plex is not None:
            plex_lookup = str(
                ak_user.attributes.get(self.config.authentik.plex_user_id_attribute)
                or ak_user.email
            )
            share = await self.plex.find_share(plex_lookup)
            if share is not None:
                await self.plex.revoke_share(share.share_id)
                plex_revoked = True

        return target_groups, plex_revoked
