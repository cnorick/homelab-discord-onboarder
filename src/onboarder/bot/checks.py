"""Authorization checks for admin-only Discord slash commands."""

from __future__ import annotations

import discord
from discord import app_commands

from onboarder.config import DiscordConfig
from onboarder.db import SessionStore


async def is_configured_admin(
    interaction: discord.Interaction,
    config: DiscordConfig,
    store: SessionStore | None = None,
) -> bool:
    """Verify the invoking user is a permanent or dynamic bot admin in the guild."""
    if interaction.guild_id != config.guild_id:
        return False

    user = interaction.user
    if user.id in config.admin_user_ids:
        return True

    if isinstance(user, discord.Member):
        if user.guild_permissions.administrator:
            return True
        member_role_ids = {role.id for role in user.roles}
        if any(rid in member_role_ids for rid in config.admin_role_ids):
            return True

    if store is not None and await store.is_bot_admin(user.id):
        return True

    return False


def require_admin(config: DiscordConfig, store: SessionStore | None = None):
    """App-command check decorator enforcing configured or dynamic bot-admin permissions."""

    async def predicate(interaction: discord.Interaction) -> bool:
        if not await is_configured_admin(interaction, config, store):
            raise app_commands.CheckFailure("You do not have permission to run this command.")
        return True

    return app_commands.check(predicate)
