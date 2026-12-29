#!/usr/bin/env bash
# Opens the Search Console worker's Chrome for a person to sign in to Google, over noVNC on
# 127.0.0.1:6081. Run as root on the worker's machine:
#
#   sudo gsc-indexer-signin            # sign in again on the current profile
#   sudo gsc-indexer-signin --fresh    # start a new profile (another Google account)
#
# The person reaches it through their own SSH tunnel and the display's VNC password:
#   gcloud compute ssh <vm> --project <project> --zone <zone> -- -N -L 6081:127.0.0.1:6081
#   open http://localhost:6081/vnc.html
# Once Search Console opens signed in, the window closes and the worker starts again by itself.
# If it stays open after the sign-in, closing it does the same.
set -euo pipefail

NAME=gsc-indexer
HOME_DIR=/home/$NAME
PORT=6081

systemctl stop gsc-indexer-worker.service 2>/dev/null || true
for _ in $(seq 30); do pgrep -u "$NAME" -f chrome-profile >/dev/null || break; sleep 1; done

if [ "${1:-}" = "--fresh" ]; then
  stamp=$(date +%Y%m%d-%H%M%S)
  # Moved and made by the service user: root never touches paths inside its home.
  sudo -u "$NAME" HOME="$HOME_DIR" STAMP="$stamp" bash -c \
    'cd ~ && mv chrome-profile "chrome-profile.old-$STAMP" && mkdir -m 700 chrome-profile'
  echo "the old profile is in $HOME_DIR/chrome-profile.old-$stamp; delete it once the new one works"
fi

systemctl start gsc-indexer-display.service
websockify --web=/usr/share/novnc "127.0.0.1:$PORT" "127.0.0.1:5998" >/dev/null 2>&1 &
proxy=$!
trap 'kill $proxy 2>/dev/null || true' EXIT

echo "noVNC is on 127.0.0.1:$PORT (VNC password: sudo cat $HOME_DIR/vnc-password.txt)"
echo "waiting for the sign-in (the Chrome window closes by itself)..."
sudo -u "$NAME" HOME="$HOME_DIR" DISPLAY=:98 XAUTHORITY="$HOME_DIR/.Xauthority" \
  CHROME_PROFILE="$HOME_DIR/chrome-profile" /usr/local/bin/uv run -q "$HOME_DIR/indexer.py" signin || true

echo "checking the sign-in..."
account=$(sudo -u "$NAME" HOME="$HOME_DIR" DISPLAY=:98 XAUTHORITY="$HOME_DIR/.Xauthority" \
  CHROME_PROFILE="$HOME_DIR/chrome-profile" /usr/local/bin/uv run -q "$HOME_DIR/indexer.py" check)

systemctl start gsc-indexer-worker.service
if [ "$account" = "signed out" ]; then
  echo "the worker is running, but still signed out: run gsc-indexer-signin again"
else
  echo "the worker is running again, signed in as $account"
fi
