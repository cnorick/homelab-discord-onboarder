"""Discord.py Bot subclass managing lifecycle, persistent views, and join alerts."""

from __future__ import annotations

import logging

import discord
from discord import app_commands
from discord.ext import commands

from onboarder.bot.commands import register_commands
from onboarder.bot.views import CheckPlexAcceptView, StartEmailView
from onboarder.clients.authentik import AuthentikClient
from onboarder.clients.plex import PlexClient
from onboarder.clients.seerr import SeerrClient
from onboarder.config import AppConfig
from onboarder.db import SessionStore
from onboarder.flows.onboarding import OnboardingOrchestrator

logger = logging.getLogger(__name__)


class OnboarderBot(commands.Bot):
    """Main Discord bot instance."""

    def __init__(
        self,
        config: AppConfig,
        store: SessionStore,
        authentik: AuthentikClient,
        plex: PlexClient | None,
        seerr: SeerrClient | None,
        group_names: dict[str, str],
    ) -> None:
        intents = discord.Intents.default()
        intents.members = True  # Required for on_member_join
        super().__init__(command_prefix="!", intents=intents)

        self.config = config
        self.store = store
        self.authentik = authentik
        self.plex = plex
        self.seerr = seerr
        self.group_names = group_names
        self.orchestrator = OnboardingOrchestrator(
            config=config,
            store=store,
            authentik=authentik,
            plex=plex,
            seerr=seerr,
        )

    async def setup_hook(self) -> None:
        self.add_view(StartEmailView(self))
        self.add_view(CheckPlexAcceptView(self))
        register_commands(self)

        @self.tree.error
        async def on_app_command_error(
            interaction: discord.Interaction, error: app_commands.AppCommandError
        ) -> None:
            msg = (
                str(error)
                if isinstance(error, app_commands.CheckFailure)
                else f"Command error: `{error}`"
            )
            if interaction.response.is_done():
                await interaction.followup.send(msg, ephemeral=True)
            else:
                await interaction.response.send_message(msg, ephemeral=True)

        guild = discord.Object(id=self.config.discord.guild_id)
        await self.tree.sync(guild=guild)
        logger.info("Synced slash commands to guild %s", self.config.discord.guild_id)

    async def on_ready(self) -> None:
        logger.info("Logged in as %s (id=%s)", self.user, getattr(self.user, "id", None))

    async def on_member_join(self, member: discord.Member) -> None:
        if member.guild.id != self.config.discord.guild_id or member.bot:
            return
        msg = self.config.discord.join_alert_template.format(
            mention=member.mention,
            username=member.name,
            display_name=member.display_name,
        )
        await self.log_admin_event(msg)

    async def log_admin_event(self, message: str) -> None:
        channel = self.get_channel(self.config.discord.admin_channel_id)
        if channel is None:
            try:
                channel = await self.fetch_channel(self.config.discord.admin_channel_id)
            except discord.DiscordException:
                logger.warning("Could not fetch admin channel %s", self.config.discord.admin_channel_id)
                return
        if isinstance(channel, discord.abc.Messageable):
            try:
                await channel.send(message)
            except discord.DiscordException as exc:
                logger.warning(
                    "Failed to post to admin channel %s: %s",
                    self.config.discord.admin_channel_id,
                    exc,
                )
