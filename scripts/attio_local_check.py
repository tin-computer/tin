"""Try Tin's Attio connection from a laptop: the real OAuth login, then counts from a mapping.

    uv run python scripts/attio_local_check.py --env env [--mapping crm/universes.yaml]

Reads TIN_LITE_ATTIO_CLIENT_ID and TIN_LITE_ATTIO_CLIENT_SECRET from the env file (never printed),
serves http://localhost:8765/integrations/callback/attio (a redirect URI on Tin's Attio app),
opens Attio's consent screen, exchanges the code exactly as Tin does, and prints the workspace,
its granted scopes and its lists. With --mapping it also runs people.crm_sync's selection and
prints counts only. Nothing is written to Tin or to Attio; the token stays in memory.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import secrets
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx

from tin_lite import attio_connection as attio
from tin_lite import crm_sync

PORT = 8765
REDIRECT = f"http://localhost:{PORT}/integrations/callback/attio"


def env_values(path: Path) -> dict[str, str]:
    values = {}
    for line in path.read_text().splitlines():
        line = line.strip().removeprefix("export ")
        name, sep, value = line.partition("=")
        if sep and not line.startswith("#"):
            values[name.strip()] = value.strip().strip("'\"")
    return values


def wait_for_code(state: str) -> str:
    found: dict[str, str] = {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            query = parse_qs(urlsplit(self.path).query)
            ok = query.get("state", [""])[0] == state and query.get("code")
            if ok:
                found["code"] = query["code"][0]
            self.send_response(200 if ok else 400)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(
                b"Attio connected. You can close this tab." if ok else b"No code or wrong state."
            )
            if ok:
                threading.Thread(target=server.shutdown, daemon=True).start()

        def log_message(self, *args):
            return

    server = HTTPServer(("127.0.0.1", PORT), Handler)
    server.serve_forever()
    return found["code"]


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--env", type=Path, default=Path("env"))
    parser.add_argument("--mapping", type=Path)
    args = parser.parse_args()
    values = env_values(args.env)
    client_id = values["TIN_LITE_ATTIO_CLIENT_ID"]
    secret = values["TIN_LITE_ATTIO_CLIENT_SECRET"]
    state = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=")
    settings = argparse.Namespace(attio_client_id=client_id)
    url = attio.authorization_url(
        settings, state=state, challenge=challenge.decode(), redirect=REDIRECT
    )
    print("Opening Attio consent screen. If no tab opened, open this link:", url, flush=True)
    webbrowser.open(url)
    code = await asyncio.to_thread(wait_for_code, state)
    async with httpx.AsyncClient() as http:
        response = await http.post(
            attio.EXCHANGE,
            data={
                "grant_type": "authorization_code",
                "code": code,
                "client_id": client_id,
                "client_secret": secret,
                "redirect_uri": REDIRECT,
                "code_verifier": verifier,
            },
        )
        if response.status_code != 200:
            raise SystemExit(f"Token exchange failed: HTTP {response.status_code}")
        client = attio.AttioClient(http, response.json()["access_token"])
        me = await client.identify()
        scopes = attio._scopes(me.get("scope"))
        print(f"Workspace: {me.get('workspace_name')} ({me.get('workspace_slug')})")
        print(f"Scopes granted: {', '.join(sorted(scopes))}")
        missing = attio.REQUIRED_SCOPES - scopes
        print("Scopes Tin needs: all granted" if not missing else f"MISSING: {sorted(missing)}")
        lists = (await client._call("GET", "/lists")).get("data") or []
        print(f"Lists in the workspace: {len(lists)}")
        for item in lists:
            print(f"  - {item.get('api_slug')}: {item.get('name')}")
        if args.mapping:
            mapping = crm_sync.load_mapping(args.mapping.read_text())
            plan = await crm_sync.plan_attio(mapping, client)
            universes: dict[str, int] = {}
            for person in plan.people:
                universes[person.universe] = universes.get(person.universe, 0) + 1
            print(f"Would be in People: {len(plan.people):,}")
            for name, n in sorted(universes.items()):
                print(f"  {name}: {n:,}")
            for reason, n in sorted(plan.skipped.items()):
                print(f"  left out, {reason}: {n:,}")


if __name__ == "__main__":
    asyncio.run(main())
