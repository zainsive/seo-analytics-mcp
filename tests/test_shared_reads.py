"""SEO_MCP_GOOGLE_READ_AS=server: everybody reads Google through one service account.

The switch exists because per-person credentials have a cost that is not visible in
the code: every person has to be granted on every property, in two consoles, before
they can read anything. A team that is all entitled to the same figures pays that
cost for a distinction it does not want.

What these tests pin down is the part that is easy to get wrong. Turning the switch
on is one line; the surrounding machinery still asks people for scopes it will not
use, still demands a refresh token nothing will refresh, and still tells somebody
whose query just failed to go and fix their own Google account. Each of those is
tested here against the mode, not against the plumbing.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from seo_mcp import cache, config, credentials, identity, youtube_auth
from seo_mcp.auth import scopes
from seo_mcp.sso import google, provider

PERSON = "zoe@example.com"


@pytest.fixture
def shared(monkeypatch, key_info):
    """The deployed shape: sign-in on, a service-account key, reads as the server."""
    monkeypatch.setenv("SEO_MCP_GOOGLE_READ_AS", "server")
    monkeypatch.setenv(credentials.SERVICE_ACCOUNT_JSON, json.dumps(key_info))
    monkeypatch.delenv(credentials.SERVICE_ACCOUNT_FILE, raising=False)
    monkeypatch.setenv("GOOGLE_SSO_CLIENT_ID", "client-id.apps.googleusercontent.com")
    monkeypatch.setenv("GOOGLE_SSO_CLIENT_SECRET", "fixture-secret-not-a-real-credential")
    monkeypatch.setenv("GOOGLE_SSO_ALLOWED_DOMAINS", "example.com")
    monkeypatch.setenv("SEO_MCP_PUBLIC_URL", "https://mcp.example.com")
    return key_info


def signed_in_as(monkeypatch, email):
    monkeypatch.setattr(identity, "caller", lambda: email)
    monkeypatch.setattr(cache.identity, "caller", lambda: email)
    monkeypatch.setattr(credentials.identity, "caller", lambda: email)


# --- which credential answers -------------------------------------------------


def test_a_signed_in_person_reads_through_the_service_account(shared, monkeypatch):
    signed_in_as(monkeypatch, PERSON)
    creds = credentials.for_scopes({scopes.GSC_READ})
    assert creds.service_account_email == shared["client_email"]


def test_somebody_who_never_connected_google_can_still_read(shared, monkeypatch):
    """The failure this mode was chosen to end.

    Reading as each person means a colleague who has not been granted on the property
    gets nothing, however correctly they signed in. Here their own Google account is
    not consulted at all, so having never connected one cannot stop them.
    """
    signed_in_as(monkeypatch, PERSON)
    assert credentials.for_scopes({scopes.GSC_READ}) is not None


def test_the_same_person_is_refused_when_reads_are_per_person(shared, monkeypatch):
    """The other half of the previous test: it is the switch doing the work, not the
    absence of a grant being quietly tolerated everywhere."""
    monkeypatch.setenv("SEO_MCP_GOOGLE_READ_AS", "person")
    signed_in_as(monkeypatch, PERSON)
    with pytest.raises(ToolError, match="has not connected a Google account"):
        credentials.for_scopes({scopes.GSC_READ})


def test_an_unrecognised_mode_reads_as_the_person(shared, monkeypatch):
    """A typo must not widen what everybody can see.

    'sever', 'Server ', 'shared' - each is a plausible thing to write, and the
    permissive reading of a value nobody checked is how a deployment ends up sharing
    one view of the data without anyone having chosen it.
    """
    for typo in ("sever", "shared", "service_account", "yes"):
        monkeypatch.setenv("SEO_MCP_GOOGLE_READ_AS", typo)
        assert credentials.reads_as_server() is False
        assert config.active_profile().google_read_as_unrecognised == typo


def test_the_mode_tolerates_the_capitals_and_spaces_people_type(shared, monkeypatch):
    for written in ("server", "SERVER", " Server "):
        monkeypatch.setenv("SEO_MCP_GOOGLE_READ_AS", written)
        assert credentials.reads_as_server() is True
        assert config.active_profile().google_read_as_unrecognised is None


def test_asking_to_read_as_the_server_without_one_names_the_switch(monkeypatch):
    """Two settings contradict each other, and the message has to say which two."""
    monkeypatch.setenv("SEO_MCP_GOOGLE_READ_AS", "server")
    monkeypatch.setenv("GOOGLE_SSO_CLIENT_ID", "client-id.apps.googleusercontent.com")
    monkeypatch.delenv(credentials.SERVICE_ACCOUNT_JSON, raising=False)
    monkeypatch.delenv(credentials.SERVICE_ACCOUNT_FILE, raising=False)
    signed_in_as(monkeypatch, PERSON)
    with pytest.raises(ToolError) as exc:
        credentials.for_scopes({scopes.GSC_READ})
    text = str(exc.value)
    assert "SEO_MCP_GOOGLE_READ_AS" in text
    assert credentials.SERVICE_ACCOUNT_JSON in text
    # Not the stdio install's advice, which is to run a CLI command on this machine.
    assert "seo-analytics-mcp auth" not in text


# --- what the consent screen asks for -----------------------------------------


def test_the_consent_screen_stops_asking_for_data_it_will_not_use(shared):
    """Asking a colleague to hand over their analytics, to then ignore it, invites a
    refusal and earns nothing."""
    params = parse_qs(urlparse(google.authorization_url("state-1")).query)
    asked = set(params["scope"][0].split())
    assert asked == set(google.IDENTITY_SCOPES)
    for scope in google.DATA_SCOPES:
        assert scope not in asked


def test_no_offline_access_is_requested_when_nothing_will_act_for_them(shared):
    """A refresh token is a key kept against future use. There is no future use."""
    params = parse_qs(urlparse(google.authorization_url("state-1")).query)
    assert "access_type" not in params
    assert params["prompt"] == ["select_account"]


def test_reading_as_each_person_still_asks_for_everything(shared, monkeypatch):
    monkeypatch.setenv("SEO_MCP_GOOGLE_READ_AS", "person")
    params = parse_qs(urlparse(google.authorization_url("state-1")).query)
    asked = set(params["scope"][0].split())
    assert set(google.DATA_SCOPES) <= asked
    assert params["access_type"] == ["offline"]
    assert params["prompt"] == ["select_account consent"]


# --- signing in ---------------------------------------------------------------


def _arrives_without_a_grant() -> google.SignedIn:
    return google.SignedIn(email=PERSON, name="Zoe", via="domain", refresh_token=None, scopes=[])


def test_sign_in_is_not_refused_for_bringing_no_refresh_token(shared):
    """Google was never asked for one. Refusing people for not supplying a thing the
    server declined to request would lock everybody out."""
    assert provider._remember_grant(_arrives_without_a_grant()) is None


def test_reading_as_each_person_still_needs_the_grant(shared, monkeypatch, tmp_path):
    monkeypatch.setenv("SEO_MCP_GOOGLE_READ_AS", "person")
    monkeypatch.setenv("SEO_MCP_TOKEN_DB", str(tmp_path / "tokens.db"))
    with pytest.raises(google.SignInRefused, match="lasting permission"):
        provider._remember_grant(_arrives_without_a_grant())


# --- what the server says about itself ----------------------------------------


def test_describe_does_not_claim_the_query_runs_as_the_caller(shared, monkeypatch):
    signed_in_as(monkeypatch, PERSON)
    described = credentials.describe()
    assert described["mode"] == "shared"
    assert described["grantee"] == shared["client_email"]
    assert described["signed_in_as"] == PERSON
    # The sentence a confused person reads must name the account that needs granting,
    # and it is not theirs.
    assert shared["client_email"] in described["note"]


@pytest.fixture
def no_api_calls(monkeypatch):
    """auth_status probes Google for real. Left live, this suite would go online."""
    from seo_mcp.tools import meta_tools

    async def sites(_creds):
        return SimpleNamespace(total_rows=1)

    async def properties(_creds):
        return SimpleNamespace(total_rows=1)

    monkeypatch.setattr(meta_tools.gsc, "list_sites", sites)
    monkeypatch.setattr(meta_tools.ga4, "list_properties", properties)
    return meta_tools


async def test_auth_status_does_not_send_a_person_to_fix_their_own_google(
    shared, monkeypatch, no_api_calls, tmp_path
):
    """The failure mode this whole file guards against.

    Every instruction the per-person branch gives - sign in again, grant the extra
    scope, get yourself added in Search Console - is false here, and all of it is the
    sort of advice somebody follows for an afternoon before asking why it changed
    nothing.
    """
    monkeypatch.setenv("SEO_MCP_TOKEN_DB", str(tmp_path / "tokens.db"))
    signed_in_as(monkeypatch, PERSON)
    monkeypatch.setattr(no_api_calls, "caller", lambda: PERSON)

    out = await no_api_calls.auth_status()

    assert out["mode"] == "shared"
    you = out["you"]
    assert you["signed_in_as"] == PERSON
    assert you["your_google_grant_is_used"] is False
    assert you["google_reads_as"] == shared["client_email"]
    assert "next_step" not in you
    assert "sign in again" not in you["note"].lower()
    assert "google_connected" not in you


# --- YouTube, which cannot follow the others ----------------------------------


def test_youtube_does_not_claim_to_read_as_the_person(shared, monkeypatch):
    """A service account cannot be linked to a channel, so 'read as the server' means
    the channel owner's own token here - and where there is none, it means none."""
    signed_in_as(monkeypatch, PERSON)
    monkeypatch.setattr(youtube_auth.identity, "caller", lambda: PERSON)
    for var in (
        "YOUTUBE_REFRESH_TOKEN",
        "YOUTUBE_OAUTH_CLIENT_ID",
        "YOUTUBE_OAUTH_CLIENT_SECRET",
    ):
        monkeypatch.delenv(var, raising=False)
    assert youtube_auth.source() == "none"


def test_youtube_uses_the_channel_owners_shared_token(shared, monkeypatch):
    signed_in_as(monkeypatch, PERSON)
    monkeypatch.setattr(youtube_auth.identity, "caller", lambda: PERSON)
    monkeypatch.setenv("YOUTUBE_REFRESH_TOKEN", "r")
    monkeypatch.setenv("YOUTUBE_OAUTH_CLIENT_ID", "c")
    monkeypatch.setenv("YOUTUBE_OAUTH_CLIENT_SECRET", "s")
    assert youtube_auth.source() == "server"
