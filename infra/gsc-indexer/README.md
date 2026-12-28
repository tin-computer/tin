# Search Console worker

Asks Google to index pages Tin queued, by clicking Request indexing in a Chrome that a person
signed in to once. See [docs/search-indexing.md](../../docs/search-indexing.md) for the Tin side.

## Install

```bash
sudo bash infra/gsc-indexer/install.sh https://app.tin.computer
sudo gsc-indexer-token < file-with-the-secret   # TIN_LITE_SEARCH_INDEXING_WORKER_TOKEN on Tin
sudo gsc-indexer-signin                         # a person signs in (below)
sudo systemctl enable --now gsc-indexer-worker
```

Running `install.sh` again refreshes `indexer.py` and the units and keeps the profile, token and
display secrets.

What keeps the Google session apart from everything else on the machine:

- It lives in `/home/gsc-indexer` (mode 700) and only the `gsc-indexer` user runs Chrome.
- Chrome runs on its own display `:98`. X clients need the user's cookie, and the display's VNC
  port (5998) is loopback only, behind its own password.
- The worker starts Chrome itself and drives it over a pipe, so no debugging port is open.
- The worker unit runs with `NoNewPrivileges`, `ProtectSystem=full` and `PrivateTmp`.

Root and sudoers can still reach the session: this separates it from other users and
processes, but it isn't a sandbox.

## Signing in

Chrome must run headed, and sign-in happens in a plain Chrome without automation, since Google
refuses sign-in in automated browsers.

1. On the machine: `sudo gsc-indexer-signin`, or `sudo gsc-indexer-signin --fresh` to start a
   new profile for a different Google account. It stops the worker, opens Chrome on Search
   Console and serves noVNC on 127.0.0.1:6081. The VNC password is in
   `/home/gsc-indexer/vnc-password.txt`.
2. The person signing in forwards that port over their own SSH and opens noVNC:
   ```bash
   gcloud compute ssh <vm> --project <project> --zone <zone> -- -N -L 6081:127.0.0.1:6081
   # then http://localhost:6081/vnc.html
   ```
3. They sign in to Google in that Chrome. If Chrome offers to move a work account into a
   separate profile, decline and stay in this profile. The window closes by itself about ten
   seconds after Search Console's Overview page opens. If it stays open (an account without
   properties lands on another page), they close it: the worker is stopped until then.
4. The script checks the sign-in, prints the account and starts the worker again.

## Checking on it

```bash
systemctl status gsc-indexer-worker
journalctl -u gsc-indexer-worker -n 50
sudo -u gsc-indexer HOME=/home/gsc-indexer DISPLAY=:98 XAUTHORITY=/home/gsc-indexer/.Xauthority \
  uv run /home/gsc-indexer/indexer.py try sc-domain:example.com https://example.com/page
```

Stop the worker before `try` (Chrome locks its profile). `try` inspects one page and requests
it unless it's on Google already, printing the outcome without telling Tin.

## When it stops

- **Signed out:** Tin's status (`tin-lite search-indexing status`, MCP's `worker`) shows
  `sign_in_needed`. Rows keep waiting. Run `gsc-indexer-signin`.
- **Search Console changed:** rows end `failed` with a reason, and `/home/gsc-indexer/shots`
  keeps the last 30 screenshots of failures. The worker finds the inspection box by its label
  (`Inspect any URL`), the button by its name (`REQUEST INDEXING`) and the result by the
  dialog's words (`Indexing requested`, `quota`, `rejected`).
