"""Discord embeds, modals, and persistent interactive views for onboarding."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING

import discord

from onboarder.config import AppConfig, ServiceConfig
from onboarder.db import OnboardingStep
from onboarder.flows.onboarding import FlowResult

if TYPE_CHECKING:
    from onboarder.bot.client import OnboarderBot

logger = logging.getLogger(__name__)


def build_welcome_embed(
    config: AppConfig,
    service: ServiceConfig,
    invite_url: str | None = None,
    recovery_url: str | None = None,
) -> discord.Embed:
    """Build the user-facing DM embed with links, invite URL, and setup instructions."""
    branding = config.branding
    title = (
        f"Finish Setting Up {branding.portal_name} — {service.display_name}"
        if invite_url
        else f"You're All Set on {branding.portal_name} — {service.display_name}"
    )
    embed = discord.Embed(title=title, color=branding.embed_color_int)

    if invite_url:
        if service.requires_plex and config.plex is not None:
            claim_note = (
                f"1. Open your **single-use {branding.portal_name} invite**: [Create / Link Account]({invite_url})\n"
                f"2. On the login screen, click **Continue with {config.plex.authentik_source_name}** "
                "so your Plex account links automatically."
            )
        else:
            claim_note = (
                f"1. Open your **single-use {branding.portal_name} invite**: [Create Your Account]({invite_url})\n"
                "2. Set your password or link your Google account."
            )
        embed.add_field(name="Account Setup", value=claim_note, inline=False)
    else:
        if service.requires_plex and config.plex is not None:
            signin_note = (
                f"Your **{branding.portal_name}** account is ready! "
                f"Open [{branding.portal_name}]({branding.portal_url}) and click "
                f"**Continue with {config.plex.authentik_source_name}** — no separate password needed."
            )
        else:
            signin_note = (
                f"Your **{branding.portal_name}** account is ready!\n"
                f"• **Google / Gmail users:** Open [{branding.portal_name}]({branding.portal_url}) "
                "and click **Continue with Google**.\n"
            )
            if recovery_url:
                signin_note += (
                    f"• **Non-Google email (or prefer a password):** "
                    f"[Set Your Password]({recovery_url}) first, then sign in on {branding.portal_name}."
                )
            else:
                signin_note += f"• Or sign in on [{branding.portal_name}]({branding.portal_url}) with your account."
        embed.add_field(name="How to Sign In", value=signin_note, inline=False)

    if service.links:
        lines = []
        for link in service.links:
            desc = f" — {link.description}" if link.description else ""
            lines.append(f"• **[{link.label}]({link.url})**{desc}")
        embed.add_field(name="Your Links", value="\n".join(lines), inline=False)

    if service.instructions.strip():
        embed.add_field(name="Setup Tips", value=service.instructions.strip(), inline=False)

    embed.set_footer(text=branding.footer_text)
    return embed


def build_step_embed_and_view(
    bot: OnboarderBot,
    result: FlowResult,
) -> tuple[discord.Embed, discord.ui.View | None]:
    """Convert a FlowResult into the appropriate DM embed and persistent view."""
    config = bot.config
    branding = config.branding
    svc = result.service

    if result.step == OnboardingStep.AWAITING_EMAIL:
        embed = discord.Embed(
            title=f"Welcome to {branding.portal_name} ({svc.display_name})",
            color=branding.embed_color_int,
        )
        if svc.requires_plex and config.plex is not None:
            embed.description = (
                f"You've been invited to **{svc.display_name}**!\n\n"
                f"**Before clicking the button below:**\n"
                f"• You need a free **Plex** account. If you don't have one yet, "
                f"[sign up on plex.tv]({config.plex.signup_url}) first.\n"
                f"• Once you have a Plex account, click **Enter Account Details** below."
            )
        else:
            embed.description = (
                f"You've been invited to **{svc.display_name}**!\n\n"
                "Click **Enter Account Details** below to link or create your account."
            )
        embed.set_footer(text=branding.footer_text)
        return embed, StartEmailView(bot)

    if result.step == OnboardingStep.AWAITING_PLEX_ACCOUNT:
        embed = discord.Embed(
            title=f"Plex Account Needed — {svc.display_name}",
            color=branding.embed_color_int,
            description=(
                f"We found your {branding.portal_name} account, and **{svc.display_name}** "
                f"also requires a free **Plex** account.\n\n"
                f"1. Sign up at [plex.tv]({config.plex.signup_url if config.plex else 'https://www.plex.tv/sign-up/'}) "
                "(if you haven't already).\n"
                "2. Click **Enter Account Details** below to receive your Plex server invite."
            ),
        )
        embed.set_footer(text=branding.footer_text)
        return embed, StartEmailView(bot)

    if result.step == OnboardingStep.AWAITING_PLEX_ACCEPT:
        server_name = config.plex.server_name if config.plex else "Plex"
        embed = discord.Embed(
            title=f"Accept Your {server_name} Invite",
            color=branding.embed_color_int,
            description=(
                f"A Plex server invite for **{server_name}** has been sent!\n\n"
                "1. Open [app.plex.tv](https://app.plex.tv) or check your email to **accept the invite**.\n"
                "2. Come back here and click **I Accepted the Plex Invite**."
            ),
        )
        embed.set_footer(text=branding.footer_text)
        return embed, CheckPlexAcceptView(bot)

    if result.step in (OnboardingStep.AWAITING_AUTHENTIK_CLAIM, OnboardingStep.COMPLETED):
        return (
            build_welcome_embed(
                config,
                svc,
                invite_url=result.invite_url,
                recovery_url=result.recovery_url,
            ),
            None,
        )

    embed = discord.Embed(
        title=branding.portal_name,
        description=result.message,
        color=branding.embed_color_int,
    )
    return embed, None


class AccountDetailsModal(discord.ui.Modal, title="Account Details"):
    """Modal collecting the user's email and (when needed) Plex email/username."""

    email_input = discord.ui.TextInput(
        label="Email Address",
        placeholder="you@example.com",
        required=True,
        max_length=254,
    )
    plex_input = discord.ui.TextInput(
        label="Plex Email or Username (if different)",
        placeholder="Leave blank if same as email above",
        required=False,
        max_length=254,
    )

    def __init__(self, bot: OnboarderBot, requires_plex: bool, default_email: str | None = None):
        super().__init__()
        self.bot = bot
        if default_email:
            self.email_input.default = default_email
        if not requires_plex:
            self.remove_item(self.plex_input)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        plex_val = self.plex_input.value.strip() if self.plex_input in self.children else None
        try:
            result = await self.bot.orchestrator.submit_email_and_plex(
                discord_user_id=interaction.user.id,
                email=self.email_input.value.strip(),
                plex_identifier=plex_val or None,
                username=interaction.user.name,
                display_name=interaction.user.display_name,
            )
        except Exception as exc:
            logger.exception("Failed processing modal for user %s", interaction.user.id)
            await interaction.followup.send(f"Something went wrong: `{exc}`", ephemeral=True)
            return

        embed, view = build_step_embed_and_view(self.bot, result)
        kwargs: dict = {"embed": embed}
        if view is not None:
            kwargs["view"] = view
        await interaction.followup.send(**kwargs)

        if result.step in (OnboardingStep.AWAITING_AUTHENTIK_CLAIM, OnboardingStep.COMPLETED):
            await self.bot.log_admin_event(
                f"✅ <@{interaction.user.id}> completed onboarding step (`{result.step.value}`) "
                f"for **{result.service.display_name}**."
            )


class StartEmailView(discord.ui.View):
    """Persistent DM view with a button to open AccountDetailsModal."""

    def __init__(self, bot: OnboarderBot) -> None:
        super().__init__(timeout=None)
        self.bot = bot

    @discord.ui.button(
        label="Enter Account Details",
        style=discord.ButtonStyle.primary,
        custom_id="onboarder:start_email",
    )
    async def enter_details(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        session = await self.bot.store.get(interaction.user.id)
        if session is None:
            await interaction.response.send_message(
                "No active onboarding session found. Please ask an admin to run `/add-user`.",
                ephemeral=True,
            )
            return
        svc = self.bot.config.services[session.service_key]
        await interaction.response.send_modal(
            AccountDetailsModal(
                self.bot,
                requires_plex=svc.requires_plex,
                default_email=session.email,
            )
        )


class CheckPlexAcceptView(discord.ui.View):
    """Persistent DM view to verify Plex server invite acceptance."""

    def __init__(self, bot: OnboarderBot) -> None:
        super().__init__(timeout=None)
        self.bot = bot

    @discord.ui.button(
        label="I Accepted the Plex Invite",
        style=discord.ButtonStyle.success,
        custom_id="onboarder:check_plex",
    )
    async def verify_plex(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        await interaction.response.defer()
        try:
            result = await self.bot.orchestrator.check_plex_accepted(
                interaction.user.id,
                username=interaction.user.name,
                display_name=interaction.user.display_name,
            )
        except Exception as exc:
            logger.exception("Error checking Plex invite for %s", interaction.user.id)
            await interaction.followup.send(f"Could not verify Plex invite: `{exc}`", ephemeral=True)
            return

        if result.step == OnboardingStep.AWAITING_PLEX_ACCEPT:
            await interaction.followup.send(
                "I don't see the Plex invite accepted yet. Make sure you accepted it on "
                "https://app.plex.tv and try clicking the button again.",
                ephemeral=True,
            )
            return

        embed, view = build_step_embed_and_view(self.bot, result)
        kwargs: dict = {"embed": embed}
        if view is not None:
            kwargs["view"] = view
        await interaction.followup.send(**kwargs)

        await self.bot.log_admin_event(
            f"✅ <@{interaction.user.id}> accepted Plex invite and moved to `{result.step.value}` "
            f"for **{result.service.display_name}** (Seerr synced: `{result.seerr_synced}`)."
        )


class ServicePickerView(discord.ui.View):
    """Ephemeral dropdown shown to an admin when no recognized service was provided."""

    def __init__(
        self,
        config: AppConfig,
        target_member: discord.Member,
        on_select: Callable[[discord.Interaction, str], Awaitable[None]],
    ) -> None:
        super().__init__(timeout=180)
        self.target_member = target_member
        self.on_select = on_select

        options = [
            discord.SelectOption(
                label=svc.display_name[:100],
                value=key,
                description=(svc.description or key)[:100],
            )
            for key, svc in config.services.items()
        ]
        select = discord.ui.Select(
            placeholder=f"Select a service for {target_member.display_name}...",
            options=options[:25],
        )
        select.callback = self._handle_select
        self.add_item(select)

    async def _handle_select(self, interaction: discord.Interaction) -> None:
        service_key = interaction.data["values"][0]  # type: ignore[index]
        await self.on_select(interaction, service_key)
