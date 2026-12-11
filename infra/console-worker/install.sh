#!/usr/bin/env bash
# Installs Tin's console worker (Bing Webmaster Tools, ChatGPT Business Hub) on this machine as its own user. Run as root; safe to
# run again (it refreshes worker.py and the units, and keeps the profile, token and secrets).
#
#   sudo bash infra/console-worker/install.sh https://app.tin.computer
#
# What it isolates: the console sessions live in /home/console-worker (mode 700); Chrome runs on
# its own display (:98) that needs the user's X cookie; the display's VNC port is loopback-only
# behind a password; the worker drives Chrome over a pipe, so no debugging port is open. Other
# non-root users and processes on the machine can't read, watch or drive the session. Root and
# sudoers still can: this is separation, not a sandbox.
#
# Root never writes, moves or chowns a path inside the user's home: the user could have swapped
# it for a symlink. Everything in there is written by the user itself (as_user).
set -euo pipefail

TIN_URL="${1:-https://app.tin.computer}"
NAME=console-worker
HOME_DIR=/home/$NAME
DISPLAY_NUM=97
HERE="$(cd "$(dirname "$0")" && pwd)"

id "$NAME" >/dev/null 2>&1 || useradd --create-home --home-dir "$HOME_DIR" --shell /usr/sbin/nologin "$NAME"
chmod 700 "$HOME_DIR"

as_user() { sudo -u "$NAME" HOME="$HOME_DIR" DISPLAY_NUM="$DISPLAY_NUM" bash -c "umask 077; cd ~; $1"; }

# uv for the service user, copied from the operator's when the machine has none of its own.
if [ ! -x /usr/local/bin/uv ]; then
  install -m 755 "$(sudo -u "${SUDO_USER:-root}" bash -lc 'command -v uv')" /usr/local/bin/uv
fi

as_user 'cat > worker.py.new && mv -f worker.py.new worker.py' < "$HERE/worker.py"
as_user 'mkdir -p shots chrome-profile; [ -e token ] || : > token'
# The display's X cookie and VNC password, made once.
as_user '[ -s .Xauthority ] || xauth -f .Xauthority add ":$DISPLAY_NUM" . "$(mcookie)"'
as_user '[ -s vnc-password ] || {
  head -c 12 /dev/urandom | base64 | tr -dc A-Za-z0-9 | head -c 8 > vnc-password.txt
  vncpasswd -f < vnc-password.txt > vnc-password
}'

cat > /etc/systemd/system/console-worker-display.service <<EOF
[Unit]
Description=Display for Tin's console worker (Xvnc :$DISPLAY_NUM, loopback only)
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

cat > /etc/systemd/system/console-worker-worker.service <<EOF
[Unit]
Description=Tin's console worker (reads Bing Webmaster Tools and ChatGPT Business Hub)
After=console-worker-display.service network-online.target
Requires=console-worker-display.service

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
ExecStart=/usr/local/bin/uv run -q $HOME_DIR/worker.py run
Restart=always
RestartSec=30
NoNewPrivileges=yes
ProtectSystem=full
PrivateTmp=yes

[Install]
WantedBy=multi-user.target
EOF

install -m 755 "$HERE/signin.sh" /usr/local/sbin/console-worker-signin
cat > /usr/local/sbin/console-worker-token <<'EOF'
#!/usr/bin/env bash
# Reads the worker's bearer secret from stdin into the service user's token file. The user
# writes it; root never writes inside that home.
set -euo pipefail
sudo -u console-worker HOME=/home/console-worker bash -c 'umask 077; cd ~
  tr -d "[:space:]" > token.new && mv -f token.new token
  echo "token saved ($(wc -c < token) characters)"'
EOF
chmod 755 /usr/local/sbin/console-worker-token

systemctl daemon-reload
systemctl enable --now console-worker-display.service
echo "installed. Next: console-worker-token < secret-file, console-worker-signin, then"
echo "systemctl enable --now console-worker-worker"
