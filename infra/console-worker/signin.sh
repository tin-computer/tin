#!/usr/bin/env bash
# Opens the console worker's Chrome on Bing Webmaster Tools and ChatGPT Business Hub for a person
# to sign in to both, over noVNC on 127.0.0.1:6082. Run as root on the worker's machine:
#
#   sudo console-worker-signin            # sign in again on the current profile
#   sudo console-worker-signin --fresh    # start a new profile (other accounts)
#
# The person reaches it through their own SSH tunnel and the display's VNC password:
#   gcloud compute ssh <vm> --project <project> --zone <zone> -- -N -L 6082:127.0.0.1:6082
#   open http://localhost:6082/vnc.html
# When they have signed in, they close the Chrome window; the worker starts again by itself.
set -euo pipefail

NAME=console-worker
HOME_DIR=/home/$NAME
PORT=6082

systemctl stop console-worker-worker.service 2>/dev/null || true
for _ in $(seq 30); do pgrep -u "$NAME" -f chrome-profile >/dev/null || break; sleep 1; done

if [ "${1:-}" = "--fresh" ]; then
  stamp=$(date +%Y%m%d-%H%M%S)
  # Moved and made by the service user: root never touches paths inside its home.
  sudo -u "$NAME" HOME="$HOME_DIR" STAMP="$stamp" bash -c \
    'cd ~ && mv chrome-profile "chrome-profile.old-$STAMP" && mkdir -m 700 chrome-profile'
  echo "the old profile is in $HOME_DIR/chrome-profile.old-$stamp; delete it once the new one works"
fi

systemctl start console-worker-display.service
websockify --web=/usr/share/novnc "127.0.0.1:$PORT" "127.0.0.1:5997" >/dev/null 2>&1 &
proxy=$!
trap 'kill $proxy 2>/dev/null || true' EXIT

echo "noVNC is on 127.0.0.1:$PORT (VNC password: sudo cat $HOME_DIR/vnc-password.txt)"
echo "waiting for the Chrome window to be closed..."
sudo -u "$NAME" HOME="$HOME_DIR" DISPLAY=:97 XAUTHORITY="$HOME_DIR/.Xauthority" \
  CHROME_PROFILE="$HOME_DIR/chrome-profile" /usr/local/bin/uv run -q "$HOME_DIR/worker.py" signin || true

echo "checking the sign-in..."
sudo -u "$NAME" HOME="$HOME_DIR" DISPLAY=:97 XAUTHORITY="$HOME_DIR/.Xauthority" \
  CHROME_PROFILE="$HOME_DIR/chrome-profile" /usr/local/bin/uv run -q "$HOME_DIR/worker.py" check

systemctl start console-worker-worker.service
echo "the worker is running again"
