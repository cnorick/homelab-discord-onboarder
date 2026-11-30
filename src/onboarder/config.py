"""Configuration models and YAML/env loader for homelab-discord-onboarder."""

from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import BaseModel, Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class EnvSettings(BaseSettings):
    """Runtime secrets and paths loaded from environment variables or .env."""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    discord_bot_token: str = ""
    authentik_api_token: str = ""
    plex_token: str = ""
    seerr_api_key: str = ""
    discord_admin_user_ids: str = ""
    config_path: Path = Path("config.yaml")
    data_dir: Path = Path("data")
    log_level: str = "INFO"

    def parsed_admin_user_ids(self) -> list[int]:
        """Parse comma-separated permanent admin Discord user IDs from env."""
        ids: list[int] = []
        for raw in self.discord_admin_user_ids.split(","):
            cleaned = raw.strip()
            if cleaned:
                ids.append(int(cleaned))
        return ids


class BrandingConfig(BaseModel):
    """Customizable portal branding for Discord embeds."""

    portal_name: str = "Homelab+"
    embed_color: str = "#E5A00D"
    portal_url: str
    footer_text: str = "Homelab Onboarding"

    @property
    def embed_color_int(self) -> int:
        cleaned = self.embed_color.lstrip("#")
        return int(cleaned, 16)


class DiscordConfig(BaseModel):
    """Discord guild, admin channel, and admin authorization settings."""

    guild_id: int
    admin_channel_id: int
    admin_role_ids: list[int] = Field(default_factory=list)
    admin_user_ids: list[int] = Field(default_factory=list)
    join_alert_template: str = (
        "👋 {mention} (`{username}`) just joined the server. "
        "Run `/add-user` to onboard them to a service."
    )


class AuthentikConfig(BaseModel):
    """Authentik API and invitation settings."""

    base_url: str
    public_url: str
    invitation_flow_slug: str = "discord-onboarding-enrollment"
    invite_ttl_hours: int = 72
    discord_id_attribute: str = "discord_id"
    plex_user_id_attribute: str = "plex_user_id"
    forbidden_group_patterns: list[str] = Field(
        default_factory=lambda: ["*admin*", "*superuser*", "*root*"]
    )

    @field_validator("base_url", "public_url")
    @classmethod
    def strip_trailing_slash(cls, v: str) -> str:
        return v.rstrip("/")


class PlexConfig(BaseModel):
    """Plex server sharing settings."""

    server_name: str
    machine_identifier: str
    allowed_library_ids: list[int] = Field(min_length=1)
    signup_url: str = "https://www.plex.tv/sign-up/"
    watch_url: str
    server_url: str | None = None
    authentik_source_name: str = "Plex"

    @field_validator("server_url")
    @classmethod
    def strip_server_url_slash(cls, v: str | None) -> str | None:
        return v.rstrip("/") if v else None


class SeerrConfig(BaseModel):
    """Seerr / Overseerr integration settings."""

    base_url: str
    public_url: str
    enable_discord_notifications: bool = True

    @field_validator("base_url", "public_url")
    @classmethod
    def strip_trailing_slash(cls, v: str) -> str:
        return v.rstrip("/")


class ServiceLink(BaseModel):
    """A clickable link shown to an onboarded user."""

    label: str
    url: str
    description: str = ""


class ServiceConfig(BaseModel):
    """Definition of an onboardable service or bundle."""

    display_name: str
    description: str = ""
    requires_plex: bool = False
    authentik_group_ids: list[str] = Field(min_length=1)
    links: list[ServiceLink] = Field(default_factory=list)
    instructions: str = ""


class AppConfig(BaseModel):
    """Top-level validated application configuration."""

    branding: BrandingConfig
    discord: DiscordConfig
    authentik: AuthentikConfig
    plex: PlexConfig | None = None
    seerr: SeerrConfig | None = None
    services: dict[str, ServiceConfig] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_plex_requirements(self) -> AppConfig:
        needs_plex = any(svc.requires_plex for svc in self.services.values())
        if needs_plex and self.plex is None:
            raise ValueError(
                "At least one service has requires_plex=true, but 'plex' section is missing."
            )
        return self

    def allowed_group_ids(self) -> set[str]:
        """Return the strict allowlist of all non-admin Authentik group UUIDs."""
        groups: set[str] = set()
        for svc in self.services.values():
            groups.update(svc.authentik_group_ids)
        return groups

    def match_service(self, query: str | None) -> tuple[str, ServiceConfig] | None:
        """Case-insensitively match a service key or display_name."""
        if not query:
            return None
        q = query.strip().lower()
        for key, svc in self.services.items():
            if key.lower() == q or svc.display_name.lower() == q:
                return key, svc
        return None


def load_config(path: Path) -> AppConfig:
    """Load and validate AppConfig from a YAML file."""
    with path.open("r", encoding="utf-8") as f:
        raw = yaml.safe_load(f) or {}
    return AppConfig.model_validate(raw)
