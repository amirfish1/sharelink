# Read-only look at a server. Prints key=value lines; changes nothing.
say() { printf '%s=%s\n' "$1" "$(printf %s "$2" | tr '\n' ' ')"; }
has() { command -v "$1" >/dev/null 2>&1; }
PATH=$PATH:/usr/sbin:/sbin
[ -r /etc/os-release ] && . /etc/os-release
say os "${PRETTY_NAME:-$(uname -s)}"
say kernel "$(uname -s)"
say user "$(id -un)"
if [ "$(id -u)" = 0 ]; then S=; say sudo root
elif has sudo && sudo -n true 2>/dev/null; then S="sudo -n"; say sudo yes
elif has sudo; then S=; say sudo password
else S=; say sudo no; fi
say python "$(python3 -c 'import sys; print("%d.%d" % sys.version_info[:2])' 2>/dev/null)"
[ -d /run/systemd/system ] && say systemd yes || say systemd no
for p in apt-get dnf yum zypper pacman apk; do has $p && { say packages $p; break; }; done
for u in caddy nginx apache2 httpd traefik; do
  [ "$($S systemctl is-active $u 2>/dev/null)" = active ] && say service $u
done
has ss && for port in 80 443; do
  say "port$port" "$($S ss -Hltnp "sport = :$port" 2>/dev/null | sed -n 's/.*users:((\("[^"]*"\).*/\1/p; t; s/.*/unknown/p' | tr -d '"' | sort -u)"
done
has docker && say docker_web "$($S docker ps --format '{{.Names}} ({{.Image}}) {{.Ports}}' 2>/dev/null | grep -E ':(80|443)->' | cut -c1-200)"
if has ufw && $S ufw status 2>/dev/null | grep -q '^Status: active'; then say firewall ufw
elif [ "$($S systemctl is-active firewalld 2>/dev/null)" = active ]; then say firewall firewalld
elif $S iptables -S INPUT 2>/dev/null | grep -qE -- '-j (REJECT|DROP)|-P INPUT DROP'; then say firewall iptables
else say firewall none; fi
say provider "$(cat /sys/class/dmi/id/sys_vendor 2>/dev/null)"
say local_ip "$(ip -4 route get 1.1.1.1 2>/dev/null | sed -n 's/.* src \([0-9.]*\).*/\1/p')"
say public_ip "$( (curl -4fsS -m 6 https://checkip.amazonaws.com || wget -4qO- -T 6 https://checkip.amazonaws.com) 2>/dev/null)"
say disk_free "$(df -Ph /var 2>/dev/null | awk 'NR==2{print $4}')"
if [ -r /etc/sharelink/env ]; then say installed "$(sed -n 's/^SHARELINK_BASE_URL=//p' /etc/sharelink/env)"; fi
