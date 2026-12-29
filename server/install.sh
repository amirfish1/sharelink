#!/bin/sh
# Runs as root on the server. Safe to run again: it updates in place.
#   install.sh --domain files.example.com [--proxy auto|caddy|nginx|none] [--pubkey FILE]
#              [--grant-user NAME] [--tz Area/City] [--email you@example.com] [--listen PRIVATE_IP]
#   install.sh --uninstall [--purge]
set -eu
PATH=$PATH:/usr/sbin:/sbin:/usr/local/bin
umask 022
src=$(cd "$(dirname "$0")/.." && pwd)
app=/opt/sharelink deps=/opt/sharelink-python etc=/etc/sharelink data=/var/lib/sharelink acme=/var/www/sharelink-acme
domain= proxy=auto pubkey= grant= tz= email= listen= uninstall= purge= tls=
step() { echo "==> $*"; }
warn() { echo "WARNING: $*" >&2; }
die() { echo "STOPPED: $*" >&2; exit 1; }
has() { command -v "$1" >/dev/null 2>&1; }
while [ $# -gt 0 ]; do
  case $1 in
    --domain) domain=$2; shift ;; --proxy) proxy=$2; shift ;; --pubkey) pubkey=$2; shift ;;
    --grant-user) grant=$2; shift ;; --tz) tz=$2; shift ;; --email) email=$2; shift ;; --listen) listen=$2; shift ;;
    --internal-tls) tls="tls internal" ;;  # tests only: a certificate browsers do not trust
    --uninstall) uninstall=1 ;; --purge) purge=1 ;;
    *) die "unknown option $1" ;;
  esac
  shift
done
[ "$(id -u)" = 0 ] || die "run this as root (sudo)"
[ -d /run/systemd/system ] || die "this server does not use systemd"

caddyfile() {  # the config file the running Caddy service really uses
  f=$(systemctl cat caddy 2>/dev/null | sed -n 's/^ExecStart=.*--config[ =]\([^ ]*\).*/\1/p' | tail -1)
  echo "${f:-/etc/caddy/Caddyfile}"
}
import_line="import /etc/caddy/sharelink.caddy"

if [ -n "$uninstall" ]; then
  systemctl disable --now sharelink 2>/dev/null || true
  f=$(caddyfile)
  if [ -f "$f" ] && grep -qxF "$import_line" "$f"; then
    grep -vxF "$import_line" "$f" > "$f.sharelink-tmp" || true
    cat "$f.sharelink-tmp" > "$f"; rm -f "$f.sharelink-tmp" /etc/caddy/sharelink.caddy
    systemctl reload caddy || warn "Caddy did not reload; check: journalctl -u caddy"
  fi
  if [ -f /etc/nginx/conf.d/sharelink.conf ]; then
    rm -f /etc/nginx/conf.d/sharelink.conf; nginx -t && systemctl reload nginx
  fi
  rm -rf "$app" "$deps" "$etc" /etc/systemd/system/sharelink.service /usr/local/bin/sharelink-admin /etc/sudoers.d/sharelink
  rm -f "$data/.ssh/authorized_keys"
  systemctl daemon-reload
  if [ -n "$purge" ]; then rm -rf "$data" "$acme"; userdel sharelink 2>/dev/null || true; step "Removed, including all shared files"
  else step "Removed. The shared files are still in $data"; fi
  exit 0
fi

# On a repeat run, keep earlier choices that were not given again.
old() { sed -n "s/^$1=//p" "$etc/env" 2>/dev/null || true; }
[ -n "$domain" ] || domain=$(old SHARELINK_BASE_URL | sed 's#^https://##')
[ -n "$tz" ] || tz=$(old SHARELINK_TZ)
[ -n "$listen" ] || listen=$(old SHARELINK_LISTEN)
listen=${listen:-127.0.0.1}
echo "$domain" | grep -qE '^([a-z0-9]([a-z0-9-]*[a-z0-9])?\.)+[a-z0-9-]{2,}$' || die "--domain must look like files.example.com"
echo "$tz" | grep -qE '^[A-Za-z0-9_+/-]*$' || die "bad --tz"
echo "$listen" | grep -qE '^[0-9a-f.:]+$' || die "bad --listen"
echo "$email" | grep -qE '^[^ ;"'"'"'{}]*$' || die "bad --email"

if has apt-get; then pm=apt; elif has dnf; then pm=dnf; else pm=; fi
pkg() {
  case $pm in
    apt) [ -n "${fresh:-}" ] || { apt-get update -qq || true; fresh=1; }
         DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends "$@" >/dev/null ;;
    dnf) dnf install -y -q "$@" >/dev/null ;;
    *) return 1 ;;
  esac
}

if ! has python3; then step "Installing Python"; pkg python3 || die "install Python 3.9 or newer, then run this again"; fi
python3 -c 'import sys; sys.exit(sys.version_info < (3, 9))' || die "Python 3.9 or newer is needed; this server has $(python3 -V)"
has_pillow() { PYTHONPATH=$deps python3 -c 'from PIL import Image' 2>/dev/null; }
if ! has_pillow; then
  step "Installing the picture library for chat previews"
  case $pm in apt) set -- python3-pil fonts-dejavu-core tzdata ;; *) set -- python3-pillow dejavu-sans-fonts tzdata ;; esac
  for p in "$@"; do pkg "$p" 2>/dev/null || true; done
  if ! has_pillow; then  # not packaged here: keep a private copy that only sharelink uses
    pkg python3-pip && python3 -m pip install -q --root-user-action=ignore --target "$deps" pillow 2>/dev/null ||
      python3 -m pip install -q --target "$deps" pillow || true
  fi
  has_pillow || warn "could not install Pillow; links work, but have no preview picture"
fi

step "Creating the sharelink account and files"
id sharelink >/dev/null 2>&1 || useradd --system --home-dir "$data" --shell /bin/sh sharelink
usermod -p '*' sharelink  # no password, but SSH keys work
mkdir -p "$data" "$etc"
chown sharelink: "$data"; chmod 700 "$data"
rm -rf "$app.new"; mkdir -p "$app.new"
cp -R "$src/sharelink" "$app.new/sharelink"
chown -R root: "$app.new"; chmod -R u=rwX,go=rX "$app.new"
rm -rf "$app"; mv "$app.new" "$app"

port=$(old SHARELINK_PORT)
if [ -z "$port" ]; then
  port=8858
  while python3 -c "import socket; socket.create_connection(('$listen', $port), 1)" 2>/dev/null; do port=$((port + 1)); done
fi
cat > "$etc/env" <<END
SHARELINK_BASE_URL=https://$domain
SHARELINK_HOME=$data
SHARELINK_LISTEN=$listen
SHARELINK_PORT=$port
SHARELINK_TZ=$tz
PYTHONPATH=$deps
END
cat > /usr/local/bin/sharelink-admin <<'END'
#!/bin/sh
# Runs the share store commands as the sharelink account.
if [ "$(id -u)" = 0 ]; then exec runuser -u sharelink -- /usr/local/bin/sharelink-admin "$@"; fi
if [ "$(id -un)" != sharelink ]; then exec sudo -u sharelink /usr/local/bin/sharelink-admin "$@"; fi
set -a; . /etc/sharelink/env; set +a
umask 077
cd /opt/sharelink && exec python3 -B -m sharelink.admin "$@"
END
chmod 755 /usr/local/bin/sharelink-admin
cat > /etc/systemd/system/sharelink.service <<END
[Unit]
Description=sharelink: serves shared files behind Caddy or nginx
After=network.target

[Service]
User=sharelink
EnvironmentFile=$etc/env
WorkingDirectory=$app
ExecStart=/usr/bin/env python3 -B -m sharelink.admin serve
Restart=on-failure
RestartSec=3
UMask=0077
MemoryMax=512M
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
PrivateDevices=yes
ReadWritePaths=$data

[Install]
WantedBy=multi-user.target
END
systemctl daemon-reload
systemctl enable -q sharelink
systemctl restart sharelink
n=0
until python3 -c "import urllib.request; urllib.request.urlopen('http://$listen:$port/healthz', timeout=2)" 2>/dev/null; do
  n=$((n + 1)); [ $n -lt 15 ] || die "the service did not start; see: journalctl -u sharelink -n 30"
  sleep 1
done

if [ -n "$pubkey" ]; then
  step "Allowing your computer to publish (that key can do nothing else here)"
  mkdir -p "$data/.ssh"
  key=$(cut -d' ' -f1,2 "$pubkey" | head -1)
  echo "$key" | grep -qE '^ssh-ed25519 [A-Za-z0-9+/=]+$' || die "bad --pubkey file"
  touch "$data/.ssh/authorized_keys"
  grep -qF "$key" "$data/.ssh/authorized_keys" ||
    echo "restrict,command=\"/usr/local/bin/sharelink-admin rpc\" $key sharelink" >> "$data/.ssh/authorized_keys"
  chown -R sharelink: "$data/.ssh"; chmod 700 "$data/.ssh"; chmod 600 "$data/.ssh/authorized_keys"
  has restorecon && restorecon -R "$data/.ssh" || true
fi
if [ -n "$grant" ]; then
  step "Allowing $grant to publish"
  id "$grant" >/dev/null 2>&1 || die "no such user: $grant"
  echo "$grant ALL=(sharelink) NOPASSWD: /usr/local/bin/sharelink-admin rpc" > "$etc/sudoers"
  visudo -cqf "$etc/sudoers" || die "could not write a valid sudo rule"
  install -m 440 "$etc/sudoers" /etc/sudoers.d/sharelink; rm -f "$etc/sudoers"
fi

busy() { ss -Hltn "sport = :$1" 2>/dev/null | grep -q .; }
if [ "$proxy" = auto ]; then
  if [ "$(systemctl is-active caddy 2>/dev/null)" = active ]; then proxy=caddy
  elif [ "$(systemctl is-active nginx 2>/dev/null)" = active ]; then proxy=nginx
  elif busy 80 || busy 443; then proxy=none; warn "another program uses port 80 or 443, so it was left alone"
  else proxy=caddy; fi
fi

if [ "$proxy" != none ]; then
  if has ufw && ufw status | grep -q '^Status: active'; then step "Opening ports 80 and 443 in ufw"; ufw allow 80/tcp >/dev/null; ufw allow 443/tcp >/dev/null
  elif [ "$(systemctl is-active firewalld 2>/dev/null)" = active ]; then
    step "Opening ports 80 and 443 in firewalld"
    firewall-cmd -q --permanent --add-service=http --add-service=https; firewall-cmd -q --reload
  fi
  if has getenforce && [ "$(getenforce)" = Enforcing ]; then setsebool -P httpd_can_network_connect 1 || true; fi
fi
paths='^/(robots\.txt|[a-z2-7]{13}(-[a-z0-9-]{0,60})?(/raw|/reply)?)$'

case $proxy in
caddy)
  if ! has caddy; then
    step "Installing Caddy, which provides HTTPS"
    if [ "$pm" = apt ]; then
      apt-get update -qq || true; fresh=1
      if ! apt-cache policy caddy | grep -q 'Candidate: [0-9]'; then
        pkg curl gnupg ca-certificates
        curl -fsSL https://dl.cloudsmith.io/public/caddy/stable/gpg.key | gpg --batch --yes --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
        curl -fsSL https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt > /etc/apt/sources.list.d/caddy-stable.list
        chmod 644 /usr/share/keyrings/caddy-stable-archive-keyring.gpg /etc/apt/sources.list.d/caddy-stable.list
        apt-get update -qq
      fi
      pkg caddy
    elif [ "$pm" = dnf ]; then
      pkg dnf-plugins-core; dnf copr enable -y -q @caddy/caddy >/dev/null; pkg caddy
    else die "install Caddy from https://caddyserver.com/docs/install, then run this again"; fi
  fi
  step "Adding $domain to Caddy"
  f=$(caddyfile); [ -f "$f" ] || die "Caddy does not use a Caddyfile here; see 'Another web server' in SETUP.md"
  back=$(mktemp -d); cp -p "$f" "$back/main"; [ ! -f /etc/caddy/sharelink.caddy ] || cp -p /etc/caddy/sharelink.caddy "$back/site"
  cat > /etc/caddy/sharelink.caddy <<END
$domain {
	$tls
	request_body {
		max_size 8KB
	}
	header {
		Strict-Transport-Security "max-age=31536000"
		-Server
	}
	@share path_regexp $paths
	handle @share {
		reverse_proxy $listen:$port {
			header_up -Cookie
			header_up -Authorization
		}
	}
	handle {
		respond 404
	}
}
END
  chmod 644 /etc/caddy/sharelink.caddy
  grep -qxF "$import_line" "$f" || printf '\n%s\n' "$import_line" >> "$f"
  undo() {
    cat "$back/main" > "$f"
    if [ -f "$back/site" ]; then cp -p "$back/site" /etc/caddy/sharelink.caddy; else rm -f /etc/caddy/sharelink.caddy; fi
  }
  if ! caddy adapt --config "$f" --adapter caddyfile >/dev/null 2>"$back/err"; then
    undo; cat "$back/err" >&2; die "Caddy did not accept the new site, so its settings were put back"
  fi
  systemctl enable -q caddy
  if [ "$(systemctl is-active caddy)" = active ]; then ok=$(systemctl reload caddy && echo yes || true); else ok=$(systemctl start caddy && echo yes || true); fi
  if [ -z "$ok" ]; then undo; systemctl reload-or-restart caddy || true; die "Caddy could not load the new site, so its settings were put back"; fi
  rm -rf "$back" ;;
nginx)
  has nginx || die "nginx is not installed"
  conf=/etc/nginx/conf.d/sharelink.conf cert=/etc/letsencrypt/live/$domain
  [ -d /etc/nginx/conf.d ] || die "nginx has no conf.d folder; see 'Another web server' in SETUP.md"
  back=$(mktemp); had=; [ ! -f $conf ] || { cp -p $conf "$back"; had=1; }
  load() { if nginx -t 2>"$back.err"; then systemctl reload nginx; else
      if [ -n "$had" ]; then cp -p "$back" $conf; else rm -f $conf; fi
      cat "$back.err" >&2; die "nginx did not accept the new site, so its settings were put back"; fi; }
  mkdir -p "$acme"
  http() { cat <<END
server {
    listen 80;
    server_name $domain;
    access_log off;
    location /.well-known/acme-challenge/ { root $acme; }
    location / { return 301 https://\$host\$request_uri; }
}
END
  }
  if [ ! -f "$cert/fullchain.pem" ]; then
    step "Getting an HTTPS certificate for $domain from Let's Encrypt"
    http > $conf; load; sleep 1
    has certbot || pkg certbot || die "install certbot, then run this again"
    if [ -n "$email" ]; then set -- -m "$email"; else set -- --register-unsafely-without-email; fi
    certbot certonly -n --agree-tos --webroot -w "$acme" -d "$domain" --deploy-hook "systemctl reload nginx" "$@" ||
      die "no certificate yet. Usually the domain does not point here yet, or port 80 is closed. Fix that, then run this again"
  fi
  step "Adding $domain to nginx"
  { http; cat <<END
server {
    listen 443 ssl;
    server_name $domain;
    ssl_certificate $cert/fullchain.pem;
    ssl_certificate_key $cert/privkey.pem;
    access_log off;
    server_tokens off;
    client_max_body_size 8k;
    add_header Strict-Transport-Security "max-age=31536000" always;
    location ~ "$paths" {
        proxy_pass http://$listen:$port;
        proxy_set_header Host \$host;
        proxy_set_header X-Forwarded-For \$remote_addr;
        proxy_set_header Cookie "";
        proxy_set_header Authorization "";
    }
    location / { return 404; }
}
END
  } > $conf
  load; rm -f "$back" "$back.err" ;;
none) ;;
*) die "--proxy must be auto, caddy, nginx or none" ;;
esac
echo "RESULT proxy=$proxy port=$port listen=$listen domain=$domain"
