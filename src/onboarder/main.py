"""CLI entrypoint for homelab-discord-onboarder."""

from __future__ import annotations

import asyncio
import logging
import sys

from onboarder.bot.client import OnboarderBot
from onboarder.clients.authentik import AuthentikClient
from onboarder.clients.plex import PlexClient
from onboarder.clients.seerr import SeerrClient
from onboarder.config import EnvSettings, load_config
from onboarder.db import SessionStore


async def async_main() -> None:
    env = EnvSettings()
    logging.basicConfig(
        level=getattr(logging, env.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )
    logger = logging.getLogger("onboarder")

    if not env.discord_bot_token:
        raise RuntimeError("DISCORD_BOT_TOKEN is required.")
    if not env.authentik_api_token:
        raise RuntimeError("AUTHENTIK_API_TOKEN is required.")

    config = load_config(env.config_path)
    for admin_id in env.parsed_admin_user_ids():
        if admin_id not in config.discord.admin_user_ids:
            config.discord.admin_user_ids.append(admin_id)
    store = SessionStore(env.data_dir / "onboarder.db")
    await store.init()

    authentik = AuthentikClient(
        config=config.authentik,
        api_token=env.authentik_api_token,
        allowed_group_ids=config.allowed_group_ids(),
    )
    plex = (
        PlexClient(config=config.plex, plex_token=env.plex_token)
        if config.plex is not None
        else None
    )
    seerr = (
        SeerrClient(config=config.seerr, api_key=env.seerr_api_key)
        if config.seerr is not None
        else None
    )

    try:
        logger.info("Validating non-admin Authentik group allowlist...")
        group_names = await authentik.validate_allowed_groups()
        logger.info("Validated %d allowlisted groups: %s", len(group_names), list(group_names.values()))

        bot = OnboarderBot(
            config=config,
            store=store,
            authentik=authentik,
            plex=plex,
            seerr=seerr,
            group_names=group_names,
        )
        async with bot:
            await bot.start(env.discord_bot_token)
    finally:
        await authentik.close()
        if plex is not None:
            await plex.close()
        if seerr is not None:
            await seerr.close()
        await store.close()


def main() -> None:
    try:
        asyncio.run(async_main())
    except KeyboardInterrupt:
        sys.exit(0)


if __name__ == "__main__":
    main()
