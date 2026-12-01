"""auth_status - the tool that exists so the model can tell a confused user what to do.

The only tool that knows which credential mode is active, because it is the only one
whose whole job is explaining the deployment to whoever is asking.
"""

from __future__ import annotations

import asyncio
from typing import Any

from .. import config, credentials, youtube_auth
from ..auth import scopes, store
from ..clients import ga4, gsc, linkedin, mailchimp, youtube
from ..identity import caller
from ..server import mcp
from ..sso import connections
from ..sso import google as google_sso
from ..sso import link as connect_flow
from . import _base


async def _probe(name: str, coro: Any) -> dict[str, Any]:
    try:
        result = await coro
        return {"api": name, "answers": True, "visible": result.total_rows}
    except Exception as exc:  # a probe reports, it never raises
        return {"api": name, "answers": False, "error": f"{type(exc).__name__}: {exc}"[:200]}


@mcp.tool(annotations=_base.READ_ONLY)
async def auth_status() -> dict[str, Any]:
    """Report how this server is authenticated and which Google APIs actually answer.
    Call this first whenever another tool returns a permission error: the response names
    the exact fix, which differs depending on whether this is a local install or a
    hosted deployment.
    """
    profile = config.active_profile()
    identity = credentials.describe()
    out: dict[str, Any] = {
        **identity,
        "defaults": _base.as_rows(
            {
                "gsc_default_site": profile.default_site,
                "ga4_default_property": profile.default_property,
                "indexnow_host": profile.indexnow_host,
                "indexnow_key_configured": bool(profile.indexnow_key),
                "mailchimp_configured": bool(profile.mailchimp_key),
                "linkedin_configured": bool(profile.linkedin_token),
                "youtube_key_configured": bool(profile.youtube_api_key),
                "youtube_analytics_configured": youtube_auth.configured(),
            }
        ),
        "notes": [],
    }

    # Who is asking, and what Google will do for them. With per-person credentials this
    # is the first thing somebody needs: "authorised" is no longer a property of the
    # server, it is a property of the person reading the answer.
    if subject := caller():
        you: dict[str, Any] = {"signed_in_as": subject}
        # Named for what it is. Calling this `link` shadowed the sso.link module for
        # the rest of the function, and since it is None for anybody who has not
        # connected Google, the first use of the module further down crashed the one
        # tool somebody calls when they are already confused about their access.
        google_link = connections.recall(subject)
    if subject and credentials.reads_as_server():
        # Reading as the shared account makes almost everything the per-person branch
        # below would say untrue: there is no grant to be missing, signing in again
        # adds nothing, and being added to a property in Search Console changes
        # nothing for you. Saying any of it here would send somebody to fix their own
        # Google account over a server-wide setting they cannot see.
        you["google_reads_as"] = identity.get("grantee")
        you["your_google_grant_is_used"] = False
        you["note"] = (
            "Signing in is what admits you to this server; it is not what reads "
            f"Google. Every query runs as {identity.get('grantee')}, so you see "
            "exactly what that one account was granted - the same as everybody else "
            "here. Being added to a property under your own name has no effect while "
            "this is the mode; the shared account is what needs the grant."
        )
        if google_link is not None:
            you["note"] += (
                " A grant of your own is still stored from when this server read as "
                "each person. It is unused and can be dropped."
            )
        out["you"] = you
    elif subject:
        if google_link is None:
            you["google_connected"] = False
            everything = credentials.names_for(google_sso.DATA_SCOPES)
            you["next_step"] = (
                "Sign out of the connector and sign in again to grant this server read "
                f"access to your {everything}. Google asks once, for all of them."
            )
        else:
            held = set(google_link.scopes)
            you["google_connected"] = True
            you["can_read"] = sorted(
                name for scope, name in credentials.scope_names.items() if scope in held
            )
            missing = sorted(
                name
                for scope, name in credentials.scope_names.items()
                if scope not in held and scope in set(google_sso.DATA_SCOPES)
            )
            if missing:
                you["not_granted"] = missing
                you["next_step"] = f"Sign in again to add {', '.join(missing)}. Google asks once."
            you["granted_on"] = (google_link.updated_at or "")[:10]
        you["note"] = (
            "Queries run as you, so you see the properties your own Google account is "
            "granted - not what anybody else can see."
        )
        out["you"] = you

    # Mailchimp holds its own credential, independent of the Google one. Report it
    # before any Google early-return, or configuring Mailchimp first yields silence.
    mine = connections.recall(subject, connections.MAILCHIMP) if (subject := caller()) else None
    if profile.mailchimp_key or mine:
        from .mailchimp_tools import _access as mailchimp_access

        try:
            # Probed with what the Mailchimp tools themselves resolve, so this cannot
            # report a working account while every query refuses, or the reverse.
            account = await mailchimp.ping(mailchimp_access())
            out["mailchimp"] = {
                "reachable": True,
                "reading_as": "you" if mine else "the server's shared key",
                "account_name": account.account_name,
                "data_center": account.data_center,
                "total_subscribers": account.total_subscribers,
            }
        except Exception as exc:
            out["mailchimp"] = {
                "reachable": False,
                "reading_as": "you" if mine else "the server's shared key",
                "error": f"{type(exc).__name__}: {exc}"[:220],
            }
        if subject and not mine and connect_flow.available():
            out["mailchimp"]["note"] = (
                "This is the shared key, not your own Mailchimp login. Call "
                "connect_account with 'mailchimp' to read as yourself."
            )

    # LinkedIn likewise, and reported the same way: what the token EXPOSES, not merely
    # whether it answers. A token with no admin role authenticates perfectly and can
    # read nothing, which is the failure this probe exists to name.
    mine_li = connections.recall(subject, connections.LINKEDIN) if subject else None
    if profile.linkedin_token or mine_li:
        from .linkedin_tools import _token as linkedin_token

        version = profile.linkedin_version or linkedin.DEFAULT_VERSION
        try:
            orgs = await linkedin.list_organizations(linkedin_token(), version)
            out["linkedin"] = {
                "reachable": True,
                "reading_as": "you" if mine_li else "the server's shared token",
                "api_version": version,
                "organizations": [{"id": o.organization_id, "name": o.name} for o in orgs],
                "administers": len(orgs),
            }
            if not orgs:
                out["linkedin"]["warning"] = (
                    "The token is valid but administers no Page, so every statistics "
                    "call will return nothing. Give the signing member an ADMINISTRATOR "
                    "role on the Page in LinkedIn, then re-authorise."
                )
            out["notes"].append(
                "LinkedIn access tokens expire about 60 days after they are issued and "
                "cannot be renewed unattended. When LinkedIn tools start failing with an "
                "authorisation error, that is almost always why."
            )
        except Exception as exc:
            out["linkedin"] = {
                "reachable": False,
                "api_version": version,
                "error": f"{type(exc).__name__}: {exc}"[:220],
            }

    # YouTube has two credentials and either can be absent, so each is reported on its
    # own. A key with no OAuth gives public counts and nothing else; OAuth with no key
    # gives analytics but cannot list videos. Collapsing them into one yes/no would
    # leave a half-configured install looking wholly broken.
    yt_source = youtube_auth.source()
    # A configured channel is enough to report on. Reading as one shared account
    # removed the per-person fallback that used to make `source()` answer "person"
    # for anybody signed in, so a deployment with a channel and no YouTube credential
    # now has nothing here - and said nothing at all, which is the worst of the three
    # answers for somebody asking why the YouTube tools stopped working.
    if profile.youtube_api_key or yt_source != "none" or profile.youtube_channel:
        state: dict[str, Any] = {}
        channel = profile.youtube_channel
        if not channel:
            state["public"] = {
                "reachable": None,
                "note": "YOUTUBE_CHANNEL_ID is not set, so nothing could be probed. "
                "Pass channel_id once, or set the default.",
            }
        else:
            # Probed with whatever the tools themselves would use, rather than with
            # the API key specifically. Reporting "unavailable, no API key" while the
            # tools happily answer through the caller's own grant would send somebody
            # to the Cloud console to fix a thing that is not broken. It also makes
            # this the one place that proves the configured channel id is real.
            from .youtube_tools import public_access

            try:
                access = await public_access()
                info = await youtube.channel_stats(access, channel)
                state["public"] = {
                    "reachable": True,
                    "signed_with": "the server's API key"
                    if isinstance(access, str)
                    else "your own Google sign-in",
                    "channel": info.title,
                    "subscribers": info.subscribers,
                    "videos": info.videos,
                }
            except Exception as exc:
                state["public"] = {
                    "reachable": False,
                    "error": f"{type(exc).__name__}: {exc}"[:220],
                }

        if yt_source != "none":
            try:
                await youtube_auth.credentials()
                state["analytics"] = {"reachable": True, "reading_as": yt_source}
            except Exception as exc:
                state["analytics"] = {
                    "reachable": False,
                    "reading_as": yt_source,
                    "error": f"{type(exc).__name__}: {exc}"[:260],
                }
        else:
            state["analytics"] = {
                "reachable": False,
                "note": "No channel-owner sign-in is configured, so watch time, "
                "retention and traffic sources are unavailable. Google does not permit "
                "a service account here. Run `seo-analytics-mcp youtube-auth`.",
            }
        out["youtube"] = state

    if identity["mode"] == "user":
        out["profile_dir"] = str(profile.root)
        out["can_write"] = scopes.satisfies(identity["scopes_held"], {scopes.GSC_WRITE})
        if not identity["authorised"]:
            out["next_step"] = (
                "No token is stored for this profile. In a terminal, run: "
                "`seo-analytics-mcp auth --client-secret ./client_secret.json` (run "
                "`seo-analytics-mcp doctor` first if the OAuth client has not been "
                "created yet - it prints the Google Cloud Console steps in order). "
                "Restart this MCP client afterwards."
            )
            out["notes"].append(
                "This server cannot open a browser from inside a tool call, so "
                "authorisation has to happen once in a terminal."
            )
            return out
        if warning := store.testing_status_warning(profile):
            out["notes"].append(warning)
        if age := store.token_age_days(profile):
            out["token_age_days"] = round(age, 1)
    else:
        out["notes"].append(identity.pop("note"))
        out["can_write"] = False

    try:
        creds = credentials.for_scopes({scopes.GSC_READ})
    except Exception as exc:
        out["next_step"] = f"The credential could not be used: {type(exc).__name__}: {exc}"
        return out

    probes = [_probe("searchconsole.googleapis.com", gsc.list_sites(creds))]
    # A per-person credential is minted per call with whatever scopes are asked for,
    # so there is no stored scope list to consult: if the person granted Analytics the
    # probe works, and if they did not, its failure is the answer they came for.
    if identity["mode"] in ("service_account", "per_person", "shared") or scopes.satisfies(
        identity.get("scopes_held"), {scopes.GA4_READ}
    ):
        try:
            ga_creds = credentials.for_scopes({scopes.GA4_READ})
            probes.append(_probe("analyticsadmin.googleapis.com", ga4.list_properties(ga_creds)))
        except Exception:  # reported by the GSC probe's own failure if credentials are bad
            pass
    out["apis"] = await asyncio.gather(*probes)

    broken = [p["api"] for p in out["apis"] if not p["answers"]]
    # An API that answers but exposes nothing is the normal failure for a service
    # account, and it is the whole reason to call this tool. Reporting "no action
    # required" here sends the operator to debug the wrong layer entirely.
    empty = [p["api"] for p in out["apis"] if p["answers"] and not p.get("visible")]
    if not broken and empty:
        who = identity.get("grantee") or "the authorised account"
        out["next_step"] = (
            f"Authentication works and the APIs answer, but {who} can see no properties "
            f"on {', '.join(empty)}. Access is granted per property and is a separate "
            "step: add that identity in Search Console under Settings > Users and "
            "permissions (Full, if URL inspection is needed), and in GA4 under Admin > "
            "Property access management (Viewer). It applies within a minute, with no "
            "restart or redeploy."
        )
        out["notes"].append(
            "Nothing will return data until that grant exists - every query answers 403."
        )
    elif not broken:
        # "No action required" has to mean it. YouTube, Mailchimp and LinkedIn are
        # reported in their own sections rather than through these probes, so a flat
        # success line sat in the same payload as a section saying a tool could read
        # nothing - and the model relaying this answers the user from the headline.
        # Not `youtube`: that is the client module, imported at the top and used
        # above. Shadowing it here is the same mistake a local named `link` made of
        # the sso.link module, and ruff's F823 is the only reason this was not a
        # crash in the one tool somebody calls when they are already confused.
        yt_state = out.get("youtube") or {}
        elsewhere = [
            ("YouTube", yt_state.get("public")),
            ("YouTube Analytics", yt_state.get("analytics")),
            ("Mailchimp", out.get("mailchimp")),
            ("LinkedIn", out.get("linkedin")),
        ]
        quiet = [
            name
            for name, section in elsewhere
            if isinstance(section, dict) and section.get("reachable") is False
        ]
        if quiet:
            out["next_step"] = (
                "Search Console and Analytics are working. Still unavailable: "
                f"{', '.join(quiet)}. The section for each above names what it needs."
            )
        else:
            out["next_step"] = "Everything needed is working. No action required."
    elif identity["mode"] in ("service_account", "per_person", "shared"):
        out["next_step"] = (
            f"These APIs did not answer: {', '.join(broken)}. Either the API is not "
            "enabled on the Google Cloud project behind this server, or "
            f"{identity.get('grantee')} has not been granted access to the property. "
            "Add that account under Search Console > Settings > Users and permissions, "
            "and GA4 > Admin > Property access management."
        )
    else:
        out["next_step"] = (
            f"These APIs did not answer: {', '.join(broken)}. The usual cause is that the "
            "API is not enabled on the Google Cloud project that issued the OAuth client. "
            "Run `seo-analytics-mcp doctor` for the specific reason."
        )
    return out
