"""Authorization checks for admin-only Discord slash commands."""

from __future__ import annotations

import discord
from discord import app_commands

from onboarder.config import DiscordConfig


def is_configured_admin(interaction: discord.Interaction, config: DiscordConfig) -> bool:
    """Verify the invoking user is an authorized admin in the configured guild."""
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

    return False


def require_admin(config: DiscordConfig):
    """App-command check decorator enforcing configured admin permissions."""

    async def predicate(interaction: discord.Interaction) -> bool:
        if not is_configured_admin(interaction, config):
            raise app_commands.CheckFailure("You do not have permission to run this command.")
        return True

    return app_commands.check(predicate)
