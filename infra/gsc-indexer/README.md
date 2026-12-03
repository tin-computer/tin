# Search Console worker

Asks Google to index pages Tin queued, by clicking Request indexing in a Chrome that a person
signed in to once. See [docs/search-indexing.md](../../docs/search-indexing.md) for the Tin side.

It needs a desktop (a real Chrome, not headless: Google refuses sign-in in automated browsers),
a fixed machine (Google re-challenges sessions that hop between IPs) and nothing else on that
machine that could reach the Chrome's debugging port, which can drive the whole Google account.

## Run it

```bash
# 1. A display. Any X server works; Xvnc lets a person sign in over noVNC.
Xvnc :99 -localhost -rfbport 5999 -geometry 1440x900 -SecurityTypes VncAuth \
  -PasswordFile ~/.vnc/passwd &

# 2. Chrome with its own profile, the debugging port on loopback only.
DISPLAY=:99 google-chrome --user-data-dir=$HOME/.config/gsc-indexer/chrome-profile \
  --remote-debugging-address=127.0.0.1 --remote-debugging-port=9333 \
  --no-first-run --no-default-browser-check https://search.google.com/search-console

# 3. A person signs in to Google in that window (over VNC), once.
uv run indexer.py check          # prints the signed-in account, or "signed out"

# 4. The worker. The secret is TIN_LITE_SEARCH_INDEXING_WORKER_TOKEN on Tin (32+ chars).
TIN_URL=https://app.tin.computer TIN_WORKER_TOKEN_FILE=$HOME/.config/gsc-indexer/token \
  SHOTS_DIR=$HOME/.config/gsc-indexer/shots uv run indexer.py run
```

Keep Chrome and the worker in named tmux sessions (`dev:gsc-indexer:chrome`,
`dev:gsc-indexer:worker`) so they survive the shell.

`uv run indexer.py try <property> <url>` inspects one page and requests it unless it's on Google
already, printing the outcome without telling Tin. Use it after Search Console changes its page.

## When it stops

- **Signed out:** `check` says so and Tin's status shows `sign_in_needed`. Rows keep waiting.
  Sign in again over VNC.
- **Search Console changed:** rows end `failed` with a reason, and `SHOTS_DIR` keeps the last
  30 screenshots of failures. The worker finds the inspection box by its label (`Inspect any
  URL`), the button by its name (`REQUEST INDEXING`) and the result by the dialog's words
  (`Indexing requested`, `quota`, `rejected`).
- Chrome may split a Google Workspace sign-in into a second, managed profile. The worker drives
  the default profile, so check with `indexer.py check` after signing in.
