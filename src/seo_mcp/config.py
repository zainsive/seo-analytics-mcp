"""Profiles, platform-correct paths, env precedence.

Precedence, highest first: explicit tool argument > env var > profile config.json > built-in.
The server never reads a credential path from the client config - only a profile name.
"""

from __future__ import annotations

import json
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from mcp.server.mcpserver.exceptions import ToolError

APP = "seo-mcp"
PROFILE_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")


def config_root() -> Path:
    """XDG on Linux, ~/Library/Application Support on macOS, %APPDATA% on Windows."""
    if env := os.environ.get("SEO_MCP_HOME"):
        return Path(env).expanduser()
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / APP
    if os.name == "nt":
        return Path(os.environ.get("APPDATA", Path.home())) / APP
    return Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / APP


@dataclass(frozen=True)
class Profile:
    name: str
    root: Path

    @property
    def token_path(self) -> Path:
        return self.root / "token.json"

    @property
    def client_path(self) -> Path:
        return self.root / "client_secret.json"

    @property
    def settings_path(self) -> Path:
        return self.root / "config.json"

    @property
    def cache_dir(self) -> Path:
        return self.root / "cache"

    @property
    def export_dir(self) -> Path:
        return self.root / "exports"

    def settings(self) -> dict[str, Any]:
        """Per-profile defaults. Absent or unreadable means 'no defaults', never an error -
        a broken config.json must not stop the server from explaining itself."""
        try:
            return json.loads(self.settings_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def default(self, key: str, env_var: str) -> str | None:
        value = os.environ.get(env_var) or self.settings().get(key)
        return str(value) if value else None

    @property
    def default_site(self) -> str | None:
        return self.default("gsc_default_site", "GSC_DEFAULT_SITE")

    @property
    def default_property(self) -> str | None:
        return self.default("ga4_default_property", "GA4_DEFAULT_PROPERTY")

    @property
    def indexnow_key(self) -> str | None:
        return self.default("indexnow_key", "INDEXNOW_KEY")

    @property
    def indexnow_host(self) -> str | None:
        return self.default("indexnow_host", "INDEXNOW_HOST")

    @property
    def mailchimp_key(self) -> str | None:
        """Never a tool argument: tool arguments appear in the transcript and may be
        logged by the client."""
        return self.default("mailchimp_key", "MAILCHIMP_API_KEY")

    @property
    def linkedin_token(self) -> str | None:
        """Never a tool argument, for the same reason as the Mailchimp key."""
        return self.default("linkedin_token", "LINKEDIN_ACCESS_TOKEN")

    @property
    def linkedin_organization(self) -> str | None:
        return self.default("linkedin_organization", "LINKEDIN_ORGANIZATION_ID")

    # The OAuth apps that let each person attach their own Mailchimp and LinkedIn,
    # rather than everyone reading through the single shared credential above. These
    # identify the server to the platform; the per-person tokens they yield are stored
    # encrypted against each email, never here.

    @property
    def mailchimp_client_id(self) -> str | None:
        return self.default("mailchimp_client_id", "MAILCHIMP_CLIENT_ID")

    @property
    def mailchimp_client_secret(self) -> str | None:
        return self.default("mailchimp_client_secret", "MAILCHIMP_CLIENT_SECRET")

    @property
    def linkedin_client_id(self) -> str | None:
        return self.default("linkedin_client_id", "LINKEDIN_CLIENT_ID")

    @property
    def linkedin_client_secret(self) -> str | None:
        return self.default("linkedin_client_secret", "LINKEDIN_CLIENT_SECRET")

    @property
    def public_url(self) -> str | None:
        """This server's own public address. Google sign-in builds its redirect URI
        from it, and it must match what the Google console has verbatim."""
        return self.default("public_url", "SEO_MCP_PUBLIC_URL")

    @property
    def google_sso_client_id(self) -> str | None:
        return self.default("google_sso_client_id", "GOOGLE_SSO_CLIENT_ID")

    @property
    def google_sso_client_secret(self) -> str | None:
        return self.default("google_sso_client_secret", "GOOGLE_SSO_CLIENT_SECRET")

    @property
    def google_sso_domains(self) -> str | None:
        """Comma-separated domains allowed to sign in, e.g. 'example.com'."""
        return self.default("google_sso_domains", "GOOGLE_SSO_ALLOWED_DOMAINS")

    @property
    def google_sso_emails(self) -> str | None:
        """Comma-separated individual addresses, for people outside those domains."""
        return self.default("google_sso_emails", "GOOGLE_SSO_ALLOWED_EMAILS")

    @property
    def google_read_as(self) -> str:
        """Whose Google credential answers a data query: 'person' or 'server'.

        'person' - a signed-in caller reads through their own Google grant, so each
        person sees exactly the properties they personally hold, and a Google
        permission is what limits them.

        'server' - every caller reads through the service account. One identity is
        granted once on each property, and everybody admitted to this server sees
        whatever that identity can see. Sign-in still decides who may connect at all;
        it no longer decides what they may read.

        The trade is administration against access control, and it is a deployment's
        own call: granting each employee on each property is real work, and a small
        team that is all entitled to the same figures is paying that cost for a
        distinction it does not want.

        Anything unrecognised, including unset, resolves to 'person'. That is the
        stricter of the two, so a typo can never silently widen what a person sees.
        """
        raw = (self.default("google_read_as", "SEO_MCP_GOOGLE_READ_AS") or "").strip().lower()
        return raw if raw in ("person", "server") else "person"

    @property
    def google_read_as_unrecognised(self) -> str | None:
        """A value that was set and is not a mode, so startup can say so.

        Without this a typo looks like working configuration: `google_read_as` answers
        'person', the server comes up, and the one person who set the variable thinks
        it took effect.
        """
        raw = (self.default("google_read_as", "SEO_MCP_GOOGLE_READ_AS") or "").strip()
        return raw if raw and raw.lower() not in ("person", "server") else None

    @property
    def youtube_api_key(self) -> str | None:
        """Public statistics only. Never a tool argument."""
        return self.default("youtube_api_key", "YOUTUBE_API_KEY")

    @property
    def youtube_refresh_token(self) -> str | None:
        return self.default("youtube_refresh_token", "YOUTUBE_REFRESH_TOKEN")

    @property
    def youtube_client_id(self) -> str | None:
        return self.default("youtube_client_id", "YOUTUBE_OAUTH_CLIENT_ID")

    @property
    def youtube_client_secret(self) -> str | None:
        return self.default("youtube_client_secret", "YOUTUBE_OAUTH_CLIENT_SECRET")

    @property
    def youtube_channel(self) -> str | None:
        return self.default("youtube_channel", "YOUTUBE_CHANNEL_ID")

    @property
    def linkedin_version(self) -> str | None:
        """LinkedIn retires API versions on a rolling basis, so this has to be
        changeable without a release."""
        return self.default("linkedin_version", "LINKEDIN_API_VERSION")


def exports_enabled() -> bool:
    """Whether a large result may spill to a CSV on disk.

    On a local install the file is for the human to open. In the hosted deployment it
    is a path inside an ephemeral container that nobody can reach, so the response
    must stand on its own summary instead of pointing at a file that is not there.
    """
    return os.environ.get("SEO_MCP_EXPORTS", "1").strip().lower() not in ("0", "false", "no")


def profile_named(name: str) -> Profile:
    if not PROFILE_RE.fullmatch(name):
        raise ToolError(
            f"Invalid profile name {name!r}: letters, digits, '-' and '_' only "
            "(it becomes a directory name)."
        )
    return Profile(name=name, root=config_root() / name)


def active_profile() -> Profile:
    return profile_named(os.environ.get("SEO_MCP_PROFILE", "default"))


def list_profiles() -> list[Profile]:
    root = config_root()
    if not root.is_dir():
        return []
    return [
        Profile(name=p.name, root=p)
        for p in sorted(root.iterdir())
        if p.is_dir() and PROFILE_RE.fullmatch(p.name)
    ]
