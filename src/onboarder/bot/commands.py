"""Slash commands for admin onboarding/management and member self-service."""

from __future__ import annotations

import logging
import time
from datetime import datetime
from typing import TYPE_CHECKING

import discord
import httpx
from discord import app_commands

from onboarder.bot.checks import require_admin
from onboarder.bot.views import (
    ServicePickerView,
    build_step_embed_and_view,
    build_welcome_embed,
)
from onboarder.clients.authentik import SecurityGuardError
from onboarder.db import OnboardingStep

if TYPE_CHECKING:
    from onboarder.bot.client import OnboarderBot

logger = logging.getLogger(__name__)


def _format_discord_ts(iso_ts: str | None) -> str:
    """Format an ISO-8601 timestamp as a Discord relative + short date timestamp."""
    if not iso_ts:
        return "Never"
    try:
        unix = int(datetime.fromisoformat(iso_ts).timestamp())
        return f"<t:{unix}:R> (<t:{unix}:d>)"
    except ValueError:
        return iso_ts


def register_commands(bot: OnboarderBot) -> None:
    """Register all slash commands on the bot's command tree."""
    guild_obj = discord.Object(id=bot.config.discord.guild_id)
    ak_cache: dict = {"expires": 0.0, "users": []}

    async def service_autocomplete(
        interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[str]]:
        q = current.lower().strip()
        choices = []
        for key, svc in bot.config.services.items():
            if not q or q in key.lower() or q in svc.display_name.lower():
                choices.append(app_commands.Choice(name=f"{svc.display_name} ({key})", value=key))
        return choices[:25]

    async def authentik_account_autocomplete(
        interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[str]]:
        now = time.monotonic()
        if now > ak_cache["expires"]:
            try:
                ak_cache["users"] = await bot.authentik.list_users()
                ak_cache["expires"] = now + 15.0
            except httpx.HTTPError:
                return []

        attr_key = bot.config.authentik.discord_id_attribute
        q = current.lower().strip()
        # Show unlinked active users first, then linked ones
        sorted_users = sorted(
            (u for u in ak_cache["users"] if u.is_active),
            key=lambda u: (bool(u.attributes.get(attr_key)), u.username.lower()),
        )
        choices = []
        for u in sorted_users:
            if not q or q in u.username.lower() or q in u.email.lower():
                tag = "linked" if u.attributes.get(attr_key) else "unlinked"
                label = f"{u.username} ({u.email}) [{tag}]" if u.email else f"{u.username} [{tag}]"
                choices.append(app_commands.Choice(name=label[:100], value=u.username[:100]))
        return choices[:25]

    async def _run_add_user(
        interaction: discord.Interaction,
        member: discord.Member,
        service_key: str,
    ) -> None:
        if not interaction.response.is_done():
            await interaction.response.defer(ephemeral=True)

        result = await bot.orchestrator.start_onboarding(
            discord_user_id=member.id,
            service_key=service_key,
            initiated_by=interaction.user.id,
        )
        embed, view = build_step_embed_and_view(bot, result)

        dm_sent = False
        try:
            dm_kwargs: dict = {"embed": embed}
            if view is not None:
                dm_kwargs["view"] = view
            await member.send(**dm_kwargs)
            dm_sent = True
        except discord.Forbidden:
            dm_sent = False

        if dm_sent:
            await interaction.followup.send(
                f"Onboarding started for {member.mention} -> **{result.service.display_name}** "
                f"(status: `{result.step.value}`). Sent instructions via DM.",
                ephemeral=True,
            )
            await bot.log_admin_event(
                f"🛠️ {interaction.user.mention} ran `/add-user` for {member.mention} "
                f"-> **{result.service.display_name}** (`{result.step.value}`)."
            )
        else:
            await interaction.followup.send(
                f"Started onboarding for {member.mention} -> **{result.service.display_name}** "
                f"(`{result.step.value}`), **but could not DM them** (their DMs are closed). "
                "Ask them to enable Server DMs and run `/resend-invite`.",
                ephemeral=True,
            )

    @bot.tree.command(
        name="add-user",
        description="Onboard a Discord user to a homelab service (admin only).",
        guild=guild_obj,
    )
    @app_commands.default_permissions(administrator=True)
    @app_commands.autocomplete(service=service_autocomplete)
    @require_admin(bot.config.discord, bot.store)
    async def add_user(
        interaction: discord.Interaction,
        user: discord.Member,
        service: str | None = None,
    ) -> None:
        if user.bot:
            await interaction.response.send_message("Cannot onboard a bot account.", ephemeral=True)
            return

        matched = bot.config.match_service(service)
        if matched is None:
            prompt = (
                f"Service `{service}` was not recognized. Pick a service for {user.mention}:"
                if service
                else f"Select a service to onboard {user.mention} to:"
            )

            async def on_pick(pick_interaction: discord.Interaction, picked_key: str) -> None:
                await _run_add_user(pick_interaction, user, picked_key)

            await interaction.response.send_message(
                prompt,
                view=ServicePickerView(bot.config, user, on_pick),
                ephemeral=True,
            )
            return

        service_key, _ = matched
        await _run_add_user(interaction, user, service_key)

    @bot.tree.command(
        name="remove-user",
        description="Remove a user from a service's Authentik group(s) (admin only).",
        guild=guild_obj,
    )
    @app_commands.default_permissions(administrator=True)
    @app_commands.autocomplete(service=service_autocomplete)
    @require_admin(bot.config.discord, bot.store)
    async def remove_user(
        interaction: discord.Interaction,
        user: discord.Member,
        service: str | None = None,
        revoke_plex: bool = False,
    ) -> None:
        await interaction.response.defer(ephemeral=True)
        service_key: str | None = None
        if service:
            matched = bot.config.match_service(service)
            if matched is None:
                await interaction.followup.send(f"Unknown service `{service}`.", ephemeral=True)
                return
            service_key = matched[0]

        try:
            removed_groups, plex_revoked = await bot.orchestrator.remove_service(
                discord_user_id=user.id,
                service_key=service_key,
                revoke_plex=revoke_plex,
            )
        except (ValueError, RuntimeError, httpx.HTTPError, SecurityGuardError) as exc:
            await interaction.followup.send(f"Failed to remove user: `{exc}`", ephemeral=True)
            return

        names = [bot.group_names.get(g, g) for g in removed_groups]
        await interaction.followup.send(
            f"Removed {user.mention} from groups: `{names or 'none'}`. "
            f"Plex share revoked: `{plex_revoked}`.",
            ephemeral=True,
        )
        await bot.log_admin_event(
            f"🧹 {interaction.user.mention} removed {user.mention} from `{names or 'none'}` "
            f"(Plex revoked: `{plex_revoked}`)."
        )

    @bot.tree.command(
        name="user-status",
        description="Inspect a user's Authentik, Plex, Seerr, and onboarding status (admin only).",
        guild=guild_obj,
    )
    @app_commands.default_permissions(administrator=True)
    @require_admin(bot.config.discord, bot.store)
    async def user_status(interaction: discord.Interaction, user: discord.Member) -> None:
        await interaction.response.defer(ephemeral=True)
        ak_user = await bot.authentik.find_user_by_discord_id(user.id)
        session = await bot.store.get(user.id)

        embed = discord.Embed(
            title=f"Status: {user.display_name}",
            color=bot.config.branding.embed_color_int,
        )
        if user.id in bot.config.discord.admin_user_ids:
            bot_role = "Permanent Bot Admin"
        elif await bot.store.is_bot_admin(user.id):
            bot_role = "Dynamic Bot Admin"
        else:
            bot_role = "Member"
        embed.set_footer(text=f"Discord ID: {user.id} · Bot Role: {bot_role}")

        if ak_user:
            allowed_names = [
                bot.group_names.get(g, g) for g in ak_user.groups if g in bot.group_names
            ]
            plex_uid_attr = ak_user.attributes.get(bot.config.authentik.plex_user_id_attribute)
            embed.add_field(
                name="Authentik",
                value=(
                    f"Username: `{ak_user.username}` (`{ak_user.user_type}`, active=`{ak_user.is_active}`)\n"
                    f"Email: `{ak_user.email}`\n"
                    f"Last Login: {_format_discord_ts(ak_user.last_login)}\n"
                    f"Joined: {_format_discord_ts(ak_user.date_joined)}\n"
                    f"Plex User ID: `{plex_uid_attr or 'unset'}`\n"
                    f"Groups: `{allowed_names or ['none']}`"
                ),
                inline=False,
            )
            if bot.plex is not None:
                plex_lookup = str(plex_uid_attr or ak_user.email)
                share = await bot.plex.find_share(plex_lookup)
                if share:
                    last_watch_line = ""
                    if bot.plex.config.server_url:
                        history_account_id = "1" if share.share_id == 0 else share.plex_user_id
                        last_watched = await bot.plex.get_last_watched(history_account_id)
                        if last_watched:
                            ts, title = last_watched
                            last_watch_line = f"\nLast Watched: <t:{ts}:R> (<t:{ts}:d>) — *{title}*"
                        else:
                            last_watch_line = "\nLast Watched: Never"
                    plex_txt = (
                        f"User: `{share.username or share.email}` (ID `{share.plex_user_id or 'owner'}`)\n"
                        f"Accepted: `{share.accepted}` · Libraries: `{share.library_section_ids}`"
                        f"{last_watch_line}"
                    )
                else:
                    plex_txt = "Not shared"
                embed.add_field(name="Plex", value=plex_txt, inline=False)
            if bot.seerr is not None:
                seerr_user = await bot.seerr.find_user(
                    email=ak_user.email,
                    plex_username=share.username if bot.plex is not None and share else None,
                )
                seerr_txt = (
                    f"ID: `{seerr_user.id}` · Plex: `{seerr_user.plex_username or 'unset'}`\n"
                    f"Requests: `{seerr_user.request_count}` · Last Activity: {_format_discord_ts(seerr_user.updated_at)}\n"
                    f"Discord ID: `{seerr_user.discord_id or 'unset'}`"
                    if seerr_user
                    else "Not imported"
                )
                embed.add_field(name="Seerr", value=seerr_txt, inline=False)
        else:
            embed.add_field(name="Authentik", value="Not linked", inline=False)

        if session:
            embed.add_field(
                name="Onboarding Session",
                value=f"Service: `{session.service_key}`\nStep: `{session.step.value}`\nEmail: `{session.email or 'unset'}`",
                inline=False,
            )
        await interaction.followup.send(embed=embed, ephemeral=True)

    @bot.tree.command(
        name="link-user",
        description="Link a Discord member to an Authentik account by username or email (admin only).",
        guild=guild_obj,
    )
    @app_commands.default_permissions(administrator=True)
    @app_commands.autocomplete(account=authentik_account_autocomplete)
    @require_admin(bot.config.discord, bot.store)
    async def link_user(
        interaction: discord.Interaction,
        user: discord.Member,
        account: str,
    ) -> None:
        await interaction.response.defer(ephemeral=True)
        try:
            ak_user, seerr_synced = await bot.orchestrator.link_existing_user(user.id, account)
        except (ValueError, RuntimeError, httpx.HTTPError, SecurityGuardError) as exc:
            await interaction.followup.send(f"Link failed: `{exc}`", ephemeral=True)
            return

        ak_cache["expires"] = 0.0
        await interaction.followup.send(
            f"Linked {user.mention} to Authentik user `{ak_user.username}` (`{ak_user.email}`). "
            f"Seerr Discord ID synced: `{seerr_synced}`.",
            ephemeral=True,
        )

    @bot.tree.command(
        name="resend-invite",
        description="Re-send a user's current onboarding DM (admin only).",
        guild=guild_obj,
    )
    @app_commands.default_permissions(administrator=True)
    @require_admin(bot.config.discord, bot.store)
    async def resend_invite(interaction: discord.Interaction, user: discord.Member) -> None:
        await interaction.response.defer(ephemeral=True)
        session = await bot.store.get(user.id)
        if session is None or session.step in (OnboardingStep.COMPLETED, OnboardingStep.CANCELLED):
            await interaction.followup.send(
                "No active onboarding session for this user. Run `/add-user` instead.",
                ephemeral=True,
            )
            return

        svc = bot.config.services[session.service_key]
        from onboarder.flows.onboarding import FlowResult

        result = FlowResult(
            step=session.step,
            session=session,
            service=svc,
            invite_url=session.authentik_invite_url,
            message="Resent onboarding step.",
        )
        embed, view = build_step_embed_and_view(bot, result)
        try:
            kwargs: dict = {"embed": embed}
            if view is not None:
                kwargs["view"] = view
            await user.send(**kwargs)
        except discord.Forbidden:
            await interaction.followup.send(
                f"Still cannot DM {user.mention}; their DMs are disabled.", ephemeral=True
            )
            return

        await interaction.followup.send(
            f"Re-sent `{session.step.value}` DM to {user.mention}.", ephemeral=True
        )

    @bot.tree.command(
        name="list-users",
        description="Summarize linked Authentik users and active onboardings (admin only).",
        guild=guild_obj,
    )
    @app_commands.default_permissions(administrator=True)
    @require_admin(bot.config.discord, bot.store)
    async def list_users(interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)
        ak_users = await bot.authentik.list_users()
        active_sessions = await bot.store.list_active()

        attr_key = bot.config.authentik.discord_id_attribute
        linked = [u for u in ak_users if u.attributes.get(attr_key)]
        unlinked = [u for u in ak_users if not u.attributes.get(attr_key) and u.is_active]

        embed = discord.Embed(
            title=f"{bot.config.branding.portal_name} Users Summary",
            color=bot.config.branding.embed_color_int,
        )
        linked_lines = [
            f"• `{u.username}` -> <@{u.attributes[attr_key]}>" for u in linked[:20]
        ] or ["None"]
        embed.add_field(
            name=f"Linked Discord ↔ Authentik ({len(linked)})",
            value="\n".join(linked_lines),
            inline=False,
        )
        if active_sessions:
            sess_lines = [
                f"• <@{s.discord_user_id}>: `{s.service_key}` (`{s.step.value}`)"
                for s in active_sessions[:15]
            ]
            embed.add_field(
                name=f"Active Onboardings ({len(active_sessions)})",
                value="\n".join(sess_lines),
                inline=False,
            )
        embed.add_field(
            name=f"Unlinked Active Authentik Users ({len(unlinked)})",
            value=", ".join(f"`{u.username}`" for u in unlinked[:20]) or "None",
            inline=False,
        )
        await interaction.followup.send(embed=embed, ephemeral=True)

    @bot.tree.command(
        name="my-links",
        description="Get your personal links and setup instructions for services you have access to.",
        guild=guild_obj,
    )
    async def my_links(interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)
        ak_user = await bot.authentik.find_user_by_discord_id(interaction.user.id)
        if ak_user is None:
            await interaction.followup.send(
                f"Your Discord account isn't linked to {bot.config.branding.portal_name} yet. "
                "Ask an admin to onboard you!",
                ephemeral=True,
            )
            return

        user_groups = set(ak_user.groups)
        matching = [
            svc
            for svc in bot.config.services.values()
            if any(gid in user_groups for gid in svc.authentik_group_ids)
        ]
        if not matching:
            await interaction.followup.send(
                "You don't have any active service groups assigned yet.", ephemeral=True
            )
            return

        embeds = [build_welcome_embed(bot.config, svc) for svc in matching[:5]]
        await interaction.followup.send(embeds=embeds, ephemeral=True)

    @bot.tree.command(
        name="add-bot-admin",
        description="Allow another Discord user to run bot onboarding commands (admin only).",
        guild=guild_obj,
    )
    @app_commands.default_permissions(administrator=True)
    @require_admin(bot.config.discord, bot.store)
    async def add_bot_admin(interaction: discord.Interaction, user: discord.Member) -> None:
        if user.bot:
            await interaction.response.send_message("Cannot add a bot as a bot admin.", ephemeral=True)
            return
        if user.id in bot.config.discord.admin_user_ids:
            await interaction.response.send_message(
                f"{user.mention} is already a permanent bot admin.", ephemeral=True
            )
            return
        await bot.store.add_bot_admin(user.id, added_by=interaction.user.id)
        await interaction.response.send_message(
            f"Granted bot-admin permissions to {user.mention} (Discord bot commands only; no Authentik admin access).",
            ephemeral=True,
        )
        await bot.log_admin_event(
            f"🔑 {interaction.user.mention} added {user.mention} as a dynamic bot admin."
        )

    @bot.tree.command(
        name="remove-bot-admin",
        description="Revoke dynamic bot-admin permissions from a Discord user (admin only).",
        guild=guild_obj,
    )
    @app_commands.default_permissions(administrator=True)
    @require_admin(bot.config.discord, bot.store)
    async def remove_bot_admin(interaction: discord.Interaction, user: discord.Member) -> None:
        if user.id in bot.config.discord.admin_user_ids:
            await interaction.response.send_message(
                f"{user.mention} is a permanent admin configured in `config.yaml`/`.env` and cannot be removed.",
                ephemeral=True,
            )
            return
        removed = await bot.store.remove_bot_admin(user.id)
        if not removed:
            await interaction.response.send_message(
                f"{user.mention} is not a dynamic bot admin.", ephemeral=True
            )
            return
        await interaction.response.send_message(
            f"Revoked dynamic bot-admin permissions from {user.mention}.", ephemeral=True
        )
        await bot.log_admin_event(
            f"🔒 {interaction.user.mention} removed {user.mention} from dynamic bot admins."
        )

    @bot.tree.command(
        name="list-bot-admins",
        description="List permanent and dynamic Discord bot admins (admin only).",
        guild=guild_obj,
    )
    @app_commands.default_permissions(administrator=True)
    @require_admin(bot.config.discord, bot.store)
    async def list_bot_admins(interaction: discord.Interaction) -> None:
        perm_ids = bot.config.discord.admin_user_ids
        dyn_admins = await bot.store.list_bot_admins()

        embed = discord.Embed(
            title="Discord Bot Admins",
            color=bot.config.branding.embed_color_int,
        )
        embed.add_field(
            name=f"Permanent Admins (config/env) ({len(perm_ids)})",
            value="\n".join(f"• <@{uid}>" for uid in perm_ids) or "None",
            inline=False,
        )
        embed.add_field(
            name=f"Dynamic Bot Admins ({len(dyn_admins)})",
            value="\n".join(f"• <@{uid}> (added by <@{by}>)" for uid, by, _ in dyn_admins)
            or "None",
            inline=False,
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)
