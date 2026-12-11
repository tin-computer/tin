# Console worker

Reads Bing Webmaster Tools and ChatGPT Business Hub for jobs Tin queued, and submits URLs and
sitemaps to Bing, in a Chrome that a person signed in to once. See
[docs/console-worker.md](../../docs/console-worker.md) for the Tin side.

## Install

```bash
sudo bash infra/console-worker/install.sh https://app.tin.computer
sudo console-worker-token < file-with-the-secret   # TIN_LITE_CONSOLE_WORKER_TOKEN on Tin
sudo console-worker-signin                         # a person signs in (below)
sudo systemctl enable --now console-worker-worker
```

Running `install.sh` again refreshes `worker.py` and the units and keeps the profile, token and
display secrets.

What keeps the two sessions apart from everything else on the machine:

- They live in `/home/console-worker` (mode 700) and only the `console-worker` user runs Chrome.
- Chrome runs on its own display `:97`. X clients need the user's cookie, and the display's VNC
  port (5997) is loopback only, behind its own password.
- The worker starts Chrome itself and drives it over a pipe, so no debugging port is open.
- The worker unit runs with `NoNewPrivileges`, `ProtectSystem=full` and `PrivateTmp`.

Root and sudoers can still reach the sessions: this separates them from other users and
processes, but it isn't a sandbox.

## Signing in

One Chrome profile holds both sign-ins. Sign-in happens in a plain Chrome without automation.

1. On the machine: `sudo console-worker-signin`, or `sudo console-worker-signin --fresh` to start
   a new profile for different accounts. It stops the worker, opens Chrome on Bing Webmaster
   Tools and Business Hub, and serves noVNC on 127.0.0.1:6082. The VNC password is in
   `/home/console-worker/vnc-password.txt`.
2. The person signing in forwards that port over their own SSH and opens noVNC:
   ```bash
   gcloud compute ssh <vm> --project <project> --zone <zone> -- -N -L 6082:127.0.0.1:6082
   # then http://localhost:6082/vnc.html
   ```
3. They sign in to Bing Webmaster Tools (the Microsoft or Google account that owns the sites)
   and to ChatGPT (the account that manages the Business Hub listings). They check that each
   console lists their sites, then close the Chrome window.
4. The script prints who each console is signed in as and starts the worker again.

## Checking on it

```bash
systemctl status console-worker-worker
journalctl -u console-worker-worker -n 50
sudo -u console-worker HOME=/home/console-worker DISPLAY=:97 \
  XAUTHORITY=/home/console-worker/.Xauthority CHROME_PROFILE=/home/console-worker/chrome-profile \
  uv run /home/console-worker/worker.py try bing https://example.com/ site_summary '{"days": 30}'
```

Stop the worker before `try`, because Chrome locks its profile. `try` runs one job and prints
the answer without telling Tin. It reads a ChatGPT site as a bare domain (`try chatgpt
example.com business_hub`). `check` prints who each console is signed in as.

## How it reads

The worker never scrapes a page. It keeps one tab open on each console and calls the endpoints
that console's own page calls, from inside the tab, so the requests carry the page's sign-in:

- **Bing:** `/webmasters/api/*`, with the CSRF token the page fetches from
  `/webmasters/auth/token`.
- **Business Hub:** `/backend-api/chat/frontend/v1/business-profiles/*`, with the session's
  access token and the `x-openai-use-sheep: 1` header the page sends. Without that header,
  every call answers 404.

Each reader in `worker.py` names the endpoints it uses.

## When it stops

- **Signed out:** Tin's status (`tin-lite console status`, MCP's `get_console_job` without a
  job) shows `sign_in_needed` for that console. Jobs keep waiting, and the other console keeps
  working. Run `console-worker-signin`.
- **A console changed:** jobs end `failed` and keep the endpoint and status code in `detail`.
  The endpoint list above, together with the browser's network panel on the same report, shows
  what moved.
