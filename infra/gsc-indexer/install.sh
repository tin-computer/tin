#!/usr/bin/env bash
# Installs Tin's Search Console worker on this machine as its own user. Run as root; safe to
# run again (it refreshes indexer.py and the units, and keeps the profile, token and secrets).
#
#   sudo bash infra/gsc-indexer/install.sh https://app.tin.computer
#
# What it isolates: the Google session lives in /home/gsc-indexer (mode 700); Chrome runs on
# its own display (:98) that needs the user's X cookie; the display's VNC port is loopback-only
# behind a password; the worker drives Chrome over a pipe, so no debugging port is open. Other
# non-root users and processes on the machine can't read, watch or drive the session. Root and
# sudoers still can: this is separation, not a sandbox.
set -euo pipefail

TIN_URL="${1:-https://app.tin.computer}"
NAME=gsc-indexer
HOME_DIR=/home/$NAME
DISPLAY_NUM=98
HERE="$(cd "$(dirname "$0")" && pwd)"

id "$NAME" >/dev/null 2>&1 || useradd --create-home --home-dir "$HOME_DIR" --shell /usr/sbin/nologin "$NAME"
chmod 700 "$HOME_DIR"

# uv for the service user, copied from the operator's when the machine has none of its own.
if [ ! -x /usr/local/bin/uv ]; then
  install -m 755 "$(sudo -u "${SUDO_USER:-root}" bash -lc 'command -v uv')" /usr/local/bin/uv
fi

install -o "$NAME" -g "$NAME" -m 644 "$HERE/indexer.py" "$HOME_DIR/indexer.py"
install -d -o "$NAME" -g "$NAME" -m 700 "$HOME_DIR/shots" "$HOME_DIR/chrome-profile"

# The worker's bearer secret (TIN_LITE_SEARCH_INDEXING_WORKER_TOKEN on Tin). Written once from
# stdin of `gsc-indexer-token`, never echoed.
[ -f "$HOME_DIR/token" ] || { install -o "$NAME" -g "$NAME" -m 600 /dev/null "$HOME_DIR/token"; }

# The display's X cookie and VNC password, made once.
if [ ! -s "$HOME_DIR/.Xauthority" ]; then
  sudo -u "$NAME" HOME="$HOME_DIR" xauth -f "$HOME_DIR/.Xauthority" add ":$DISPLAY_NUM" . "$(mcookie)"
fi
if [ ! -s "$HOME_DIR/vnc-password" ]; then
  umask 077
  head -c 12 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | head -c 8 > "$HOME_DIR/vnc-password.txt"
  vncpasswd -f < "$HOME_DIR/vnc-password.txt" > "$HOME_DIR/vnc-password"
  chown "$NAME:$NAME" "$HOME_DIR/vnc-password" "$HOME_DIR/vnc-password.txt"
  chmod 600 "$HOME_DIR/vnc-password" "$HOME_DIR/vnc-password.txt"
fi

cat > /etc/systemd/system/gsc-indexer-display.service <<EOF
[Unit]
Description=Display for Tin's Search Console worker (Xvnc :$DISPLAY_NUM, loopback only)
After=network.target

[Service]
User=$NAME
ExecStart=/usr/bin/Xvnc :$DISPLAY_NUM -auth $HOME_DIR/.Xauthority -localhost -interface 127.0.0.1 \\
  -rfbport 59$DISPLAY_NUM -geometry 1400x900 -depth 24 -nolisten tcp \\
  -SecurityTypes VncAuth -PasswordFile $HOME_DIR/vnc-password -AlwaysShared=0
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF

cat > /etc/systemd/system/gsc-indexer-worker.service <<EOF
[Unit]
Description=Tin's Search Console worker (asks Google to index pages Tin queued)
After=gsc-indexer-display.service network-online.target
Requires=gsc-indexer-display.service

[Service]
User=$NAME
WorkingDirectory=$HOME_DIR
Environment=HOME=$HOME_DIR
Environment=DISPLAY=:$DISPLAY_NUM
Environment=XAUTHORITY=$HOME_DIR/.Xauthority
Environment=TIN_URL=$TIN_URL
Environment=TIN_WORKER_TOKEN_FILE=$HOME_DIR/token
Environment=CHROME_PROFILE=$HOME_DIR/chrome-profile
Environment=SHOTS_DIR=$HOME_DIR/shots
ExecStart=/usr/local/bin/uv run -q $HOME_DIR/indexer.py run
Restart=always
RestartSec=30
NoNewPrivileges=yes
ProtectSystem=full
PrivateTmp=yes

[Install]
WantedBy=multi-user.target
EOF

install -m 755 "$HERE/signin.sh" /usr/local/sbin/gsc-indexer-signin
cat > /usr/local/sbin/gsc-indexer-token <<EOF
#!/usr/bin/env bash
# Reads the worker's bearer secret from stdin into $HOME_DIR/token.
set -euo pipefail
umask 077
tr -d '[:space:]' > $HOME_DIR/token
chown $NAME:$NAME $HOME_DIR/token
echo "token saved (\$(wc -c < $HOME_DIR/token) characters)"
EOF
chmod 755 /usr/local/sbin/gsc-indexer-token

systemctl daemon-reload
systemctl enable --now gsc-indexer-display.service
echo "installed. Next: gsc-indexer-token < secret-file, gsc-indexer-signin, then"
echo "systemctl enable --now gsc-indexer-worker"
