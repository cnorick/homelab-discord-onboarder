# homelab-discord-onboarder

A reusable, config-driven Python Discord bot for onboarding and managing homelab users across **Authentik**, **Plex**, **Seerr** (Overseerr/Seerr), and any OIDC-backed services (Audiobookshelf, Shelfarr, Mealie, etc.) directly from Discord.

## Features

- **Admin-Explicit Onboarding (`/add-user @user [service]`)**:
  - Posts a join alert in `#admin-notifications` when a new member joins Discord (no automatic provisioning).
  - If `<service>` is omitted or unrecognized, prompts the admin with an interactive service picker.
  - Checks if the user already has an Authentik account (by `discord_id` or email) and/or Plex server share.
  - Interactive DM modals & persistent buttons guide new users through creating a Plex account (when required), accepting the Plex server share, and claiming their single-use Authentik invitation.
  - Automatically imports Plex users into **Seerr** and binds their Discord ID for `@mention` notifications.
  - Guarantees every user gets an Authentik account (even streaming-only users) so adding more services later is one command.
- **Zero-Admin-Escalation Defense-in-Depth**:
  1. Discord slash commands require Administrator permission **and** match `admin_user_ids` / `admin_role_ids` in `config.yaml`.
  2. Strict allowlist of non-admin Authentik group UUIDs; startup validation refuses to run if any configured group is `is_superuser` or matches `forbidden_group_patterns` (e.g., `*admin*`).
  3. Designed to run with a scoped, non-superuser Authentik service account whose RBAC Role only permits `add_user`/`remove_user` on those specific user groups.
- **Config-Driven & Reusable**:
  - All branding, URLs, services, Authentik group UUIDs, Plex library IDs, and instructions live in `config.yaml` (never hardcoded).
- **Full Command Suite**:
  - `/add-user @user [service]` — Onboard a user or grant an additional service
  - `/remove-user @user [service]` — Remove a service (and optionally revoke Plex share)
  - `/user-status @user` — Inspect Authentik groups, Plex share status, Seerr linkage, and active onboarding state
  - `/link-user @user <email>` — Link an existing Discord member to an existing Authentik account & sync Seerr
  - `/resend-invite @user` — Re-send the current onboarding DM or mint a fresh Authentik invitation
  - `/list-users` — Overview of linked users, pending onboardings, and unlinked Discord members
  - `/my-links` — Self-service ephemeral card showing a member's active service links & setup instructions

## Quick Start

1. **Copy configuration templates:**
   ```bash
   cp .env.example .env
   cp config.yaml.example config.yaml
   ```
2. **Create a Discord Bot** in the Discord Developer Portal:
   - Enable **Server Members Intent** under *Bot -> Privileged Gateway Intents*.
   - Invite the bot to your server with `bot` and `applications.commands` scopes.
3. **Configure Authentik:**
   - Create a non-superuser service account (`discord-onboarding-bot`) with an API token and a custom RBAC Role granting permissions only on your non-admin user groups.
   - Create an enrollment flow (`discord-onboarding-enrollment`) with an Invitation Stage so the bot can mint single-use invite links with pre-bound email, groups, and `discord_id`.
4. **Edit `.env` and `config.yaml`** with your tokens, Discord IDs, Authentik group UUIDs, and service definitions.
5. **Run with Docker Compose:**
   ```bash
   docker compose up -d --build
   ```

## Development & Testing

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
pytest
```

## License

MIT — see [LICENSE](LICENSE).
