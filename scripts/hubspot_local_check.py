"""Try Tin's HubSpot connection from a laptop, on a HubSpot test account.

    uv run python scripts/hubspot_local_check.py --env env --portal <test account id> [--write]

Reads TIN_LITE_HUBSPOT_CLIENT_ID and TIN_LITE_HUBSPOT_CLIENT_SECRET from the env file (never
printed), serves http://localhost:8765/integrations/callback/hubspot (a redirect URL on Tin's
HubSpot app), opens HubSpot's consent screen for that account, exchanges the code and lists the
owners. With --write it hands two made-up leads over exactly as a run does, waits for HubSpot's
search, and hands them over again to show that nothing is added twice. It refuses to write to any
account other than --portal. Tokens stay in memory and nothing is written to Tin.
"""

from __future__ import annotations

import argparse
import asyncio
import secrets
import webbrowser
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

import attio_local_check as local
import httpx

from tin_lite import hubspot_connection as hubspot
from tin_lite import hubspot_handover as handover

REDIRECT = f"http://localhost:{local.PORT}/integrations/callback/hubspot"


def made_up(name: str, slug: str) -> tuple[dict, list[dict], str]:
    lead_id = uuid5(NAMESPACE_URL, slug)
    lead = {
        "id": lead_id,
        "name": name,
        "position": "CFO",
        "company": "Example Engines",
        "profile_url": f"https://www.linkedin.com/in/{slug}",
        "email": "",
        "fit": 85,
        "fit_reason": "A made-up lead from Tin's own check",
        "intent_reason": "Asked for a demo",
        "last": None,
        "visits": 0,
    }
    thread = [{"direction": "inbound", "body": "Can we talk?", "created_at": datetime.now(UTC)}]
    return lead, thread, f"https://app.tin.computer/leads?project=check&person={lead_id}"


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--env", type=Path, default=Path("env"))
    parser.add_argument("--portal", type=int, required=True)
    parser.add_argument("--write", action="store_true")
    args = parser.parse_args()
    values = local.env_values(args.env)
    app = {
        "client_id": values["TIN_LITE_HUBSPOT_CLIENT_ID"],
        "client_secret": values["TIN_LITE_HUBSPOT_CLIENT_SECRET"],
    }
    state = secrets.token_urlsafe(32)
    settings = argparse.Namespace(hubspot_client_id=app["client_id"])
    url = hubspot.authorization_url(settings, state=state, redirect=REDIRECT).replace(
        "/oauth/authorize", f"/oauth/{args.portal}/authorize"
    )
    print("Opening HubSpot's consent screen. If no tab opened, open:", url, flush=True)
    webbrowser.open(url)
    code = await asyncio.to_thread(local.wait_for_code, state)
    async with httpx.AsyncClient() as http:

        async def form(path: str, **extra) -> dict:
            response = await http.post(path, data={**app, **extra})
            if response.status_code != 200:
                raise SystemExit(f"{path} answered HTTP {response.status_code}")
            return response.json()

        first = await form(
            hubspot.TOKEN_URL, grant_type="authorization_code", code=code, redirect_uri=REDIRECT
        )
        renewed = await form(
            hubspot.TOKEN_URL, grant_type="refresh_token", refresh_token=first["refresh_token"]
        )
        tokens = hubspot._tokens(renewed, previous_refresh=first["refresh_token"])
        about = await form(
            f"{hubspot.TOKEN_URL}/introspect",
            token_type_hint="access_token",  # noqa: S106
            access_token=tokens["access_token"],
        )
        print(f"Account: {about.get('hub_domain')} ({about.get('hub_id')}); token renewal works")
        missing = set(hubspot.SCOPES) - set(about.get("scopes") or [])
        print("Scopes: all granted" if not missing else f"MISSING: {sorted(missing)}")

        async def token(rejected: str | None) -> str:
            return tokens["access_token"]

        client = hubspot.HubSpotClient(http, token)
        owners = await client.owners()
        print(f"Owners: {', '.join(sorted(owners)) or 'none'}")
        if not args.write:
            return
        if about.get("hub_id") != args.portal:
            raise SystemExit("That is not the --portal account; nothing written")
        rules = handover.Rules(default_owner=sorted(owners)[0], by_linkedin={})
        items = [
            made_up("Ada Tincheck", "ada-tincheck-1a2b3c"),
            made_up("Çağla Tincheck", "%C3%A7a%C4%9Fla-tincheck"),
        ]

        async def done(lead_id) -> None:
            return

        for label in ("First", "Second"):
            rows = await handover.hand_over(client, rules, items, accounts={}, send=True, done=done)
            print(f"{label} time:", dict(Counter(row["outcome"] for row in rows)))
            for row in rows:
                notes, tasks = await client.activity_bodies(row["contacts"].split()[0])
                print(f"  contact {row['contacts']}: {len(notes)} note(s), {len(tasks)} task(s)")
            if label == "First":
                await asyncio.sleep(30)


if __name__ == "__main__":
    asyncio.run(main())
