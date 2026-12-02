#!/usr/bin/env bash
# Install or upgrade Trade Web on a GoDaddy VPS (Ubuntu 24.04 LTS).
#
#   sudo bash deploy/godaddy-vps/install.sh srinivasmunigala.in www.srinivasmunigala.in
#
# Run it from the extracted TradeWeb package folder. Safe to run again: upgrades the
# code and keeps data/, logs/, the credentials, the website password and the certificate.
#
# Credentials: put fyersLogin.txt and telegram.txt next to run.py in the uploaded folder
# before running. They are moved to /opt/tradeweb/app, readable only by root and the
# service account, and removed from the upload folder.
set -euo pipefail

APP=/opt/tradeweb/app
SVC_USER=tradeweb
HTPASSWD=/etc/nginx/tradeweb.htpasswd
WEBROOT=/var/www/letsencrypt
HERE=$(cd "$(dirname "$0")" && pwd)
SRC=$(cd "$HERE/../.." && pwd)

say()  { printf '\n==> %s\n' "$*"; }
die()  { printf '\nERROR: %s\n' "$*" >&2; exit 1; }

[ "$(id -u)" = 0 ] || die "run with sudo"
[ $# -ge 1 ] || die "usage: sudo bash $0 <domain> [more names...]   e.g. srinivasmunigala.in www.srinivasmunigala.in"
for n in "$@"; do
  [[ "$n" =~ ^[A-Za-z0-9]([A-Za-z0-9-]*[A-Za-z0-9])?(\.[A-Za-z0-9]([A-Za-z0-9-]*[A-Za-z0-9])?)+$ ]] \
    || die "not a domain name: $n"
done
PRIMARY=${1,,}
NAMES=$(printf '%s ' "${@,,}"); NAMES=${NAMES% }
HOSTS=${NAMES// /,}
[ -f "$SRC/run.py" ] && [ -d "$SRC/app" ] || die "run this from the extracted TradeWeb package (no run.py in $SRC)"
[ "$(realpath "$SRC")" != "$(realpath -m "$APP")" ] || die "run it from the uploaded package folder, not from $APP"

# ------------------------------------------------------------------ 1. system packages
say "Installing system packages"
export DEBIAN_FRONTEND=noninteractive
apt-get update -q
apt-get install -y -q nginx certbot apache2-utils fail2ban rsync curl ca-certificates software-properties-common
if ! command -v python3.13 >/dev/null; then
  # Same Python as tested on the PC (3.13). Ubuntu 24.04 ships 3.12, so use the deadsnakes PPA.
  . /etc/os-release
  [ "${ID:-}" = ubuntu ] || die "Python 3.13 not found. Use Ubuntu 24.04 LTS, or install python3.13 + python3.13-venv first."
  add-apt-repository -y ppa:deadsnakes/ppa
  apt-get update -q
fi
apt-get install -y -q python3.13 python3.13-venv
timedatectl set-timezone Asia/Kolkata || true   # log times in IST (the app itself always uses IST)

# ------------------------------------------------------------------ 2. code + Python environment
say "Copying the app to $APP"
id "$SVC_USER" >/dev/null 2>&1 || useradd --system --home-dir /opt/tradeweb --shell /usr/sbin/nologin "$SVC_USER"
UPGRADE=0; [ -d "$APP/app" ] && UPGRADE=1
systemctl stop tradeweb 2>/dev/null || true
mkdir -p "$APP"
rsync -a --delete \
  --exclude '/.venv/' --exclude '/data/' --exclude '/logs/' --exclude '/dist/' \
  --exclude '/fyersLogin.txt' --exclude '/fyersLogin.txt.txt' --exclude '/telegram.txt' --exclude '/telegram.txt.txt' \
  --exclude '__pycache__/' --exclude '.pytest_cache/' --exclude '.ruff_cache/' \
  "$SRC"/ "$APP"/
chown -R root:root "$APP"
chmod -R go-w "$APP"
mkdir -p "$APP/data" "$APP/logs"

# Optional: history copied from the PC (put the PC's data folder in the upload). Never overwrites.
if [ -d "$SRC/data" ] && [ -n "$(find "$SRC/data" -type f ! -name .gitkeep -print -quit)" ]; then
  say "Importing data from the upload (existing server files are kept)"
  cp -r --update=none "$SRC/data/." "$APP/data/"
fi
chown -R "$SVC_USER:$SVC_USER" "$APP/data" "$APP/logs"
chmod -R u+rwX,go-rwx "$APP/data" "$APP/logs"

say "Creating the Python environment (exact tested versions)"
(cd "$APP" && rm -rf .venv && NO_PAUSE=1 PYTHON=python3.13 bash setup_env.sh)
chown -R root:root "$APP/.venv"

# ------------------------------------------------------------------ 3. credentials
say "Securing credentials"
for f in fyersLogin.txt telegram.txt; do
  for cand in "$SRC/$f" "$SRC/$f.txt"; do
    if [ -f "$cand" ]; then
      install -m 640 -o root -g "$SVC_USER" "$cand" "$APP/$f"
      rm -f "$cand"
      echo "   $f installed (and removed from the upload folder)"
      break
    fi
  done
  if [ -f "$APP/$f" ]; then
    chown root:"$SVC_USER" "$APP/$f"; chmod 640 "$APP/$f"
  fi
done
[ -f "$APP/fyersLogin.txt" ] || echo "   WARNING: $APP/fyersLogin.txt is missing - the site will show 'credentials missing' until you add it (see the guide)."
[ -f "$APP/telegram.txt" ]   || echo "   Note: no telegram.txt - Telegram alerts stay off until you add it."

# ------------------------------------------------------------------ 4. website password
if [ ! -s "$HTPASSWD" ]; then
  say "Choose the website login (asked by the browser before any page opens)"
  read -rp "   Login name [trader]: " LOGIN; LOGIN=${LOGIN:-trader}
  [[ "$LOGIN" =~ ^[A-Za-z0-9._-]{3,32}$ ]] || die "login name: 3-32 letters, digits, . _ -"
  echo "   Use a long password (12+ characters) that you don't use anywhere else."
  htpasswd -B -c "$HTPASSWD" "$LOGIN"
fi
chown root:www-data "$HTPASSWD"; chmod 640 "$HTPASSWD"

# ------------------------------------------------------------------ 5. service
say "Installing the tradeweb service"
sed "s|__HOSTS__|$HOSTS|" "$HERE/tradeweb.service" > /etc/systemd/system/tradeweb.service
systemctl daemon-reload
systemctl enable tradeweb >/dev/null
systemctl restart tradeweb

# ------------------------------------------------------------------ 6. firewall
if command -v ufw >/dev/null; then
  say "Firewall: allowing SSH, HTTP and HTTPS only"
  SSH_PORT=$(sshd -T 2>/dev/null | awk '/^port /{print $2; exit}'); SSH_PORT=${SSH_PORT:-22}
  ufw allow "$SSH_PORT/tcp" >/dev/null
  ufw allow 80/tcp >/dev/null
  ufw allow 443/tcp >/dev/null
  ufw --force enable >/dev/null
fi
install -m 644 "$HERE/fail2ban-tradeweb.conf" /etc/fail2ban/jail.d/tradeweb.conf
systemctl enable fail2ban >/dev/null 2>&1 || true
systemctl restart fail2ban || echo "   WARNING: fail2ban did not start - check: sudo journalctl -u fail2ban -n 30"

# ------------------------------------------------------------------ 7. nginx + HTTPS certificate
say "Configuring nginx and HTTPS for: $NAMES"
mkdir -p "$WEBROOT"
rm -f /etc/nginx/sites-enabled/default
SITE=/etc/nginx/sites-available/tradeweb
if [ ! -f "/etc/letsencrypt/live/$PRIMARY/fullchain.pem" ]; then
  # Temporary HTTP-only site so Let's Encrypt can check the domain points here.
  cat > "$SITE" <<EOF
server {
    listen 80;
    listen [::]:80;
    server_name $NAMES;
    location /.well-known/acme-challenge/ { root $WEBROOT; }
    location / { return 503; }
}
EOF
  ln -sf "$SITE" /etc/nginx/sites-enabled/tradeweb
  nginx -t && systemctl reload nginx
  read -rp "   E-mail for certificate expiry notices (Enter to skip): " EMAIL
  if [ -n "$EMAIL" ]; then MAIL=(--email "$EMAIL"); else MAIL=(--register-unsafely-without-email); fi
  DOMS=(); for n in $NAMES; do DOMS+=(-d "$n"); done
  certbot certonly --webroot -w "$WEBROOT" "${DOMS[@]}" --cert-name "$PRIMARY" \
    --agree-tos --non-interactive "${MAIL[@]}" --deploy-hook "systemctl reload nginx" \
    || die "certificate failed. Check that the DNS A record of each name ($NAMES) points to this server's IP and that ports 80/443 are open in GoDaddy's VPS firewall, then run this script again."
fi
sed -e "s|__NAMES__|$NAMES|g" -e "s|__PRIMARY__|$PRIMARY|g" "$HERE/nginx-tradeweb.conf" > "$SITE"
ln -sf "$SITE" /etc/nginx/sites-enabled/tradeweb
nginx -t
systemctl enable nginx >/dev/null; systemctl reload nginx

# ------------------------------------------------------------------ 8. check
say "Checking the app"
ok=0
for _ in $(seq 1 30); do
  if curl -fsS -H "Host: $PRIMARY" http://127.0.0.1:5000/health >/dev/null 2>&1; then ok=1; break; fi
  sleep 1
done
[ $ok = 1 ] || { journalctl -u tradeweb -n 40 --no-pager; die "the app did not answer on 127.0.0.1:5000"; }
curl -fsS -H "Host: $PRIMARY" http://127.0.0.1:5000/health; echo
code=$(curl -s -o /dev/null -w '%{http_code}' "https://$PRIMARY/health" || true)
echo "   https://$PRIMARY/health without the password -> HTTP $code (401 expected)"

say "Done ($([ $UPGRADE = 1 ] && echo upgrade || echo new install)). Open https://$PRIMARY and sign in with the website login."
