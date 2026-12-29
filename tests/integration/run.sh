#!/bin/bash
# Runs the real setup against throwaway servers in Docker. Needs Docker and internet access.
#   tests/integration/run.sh [scenario ...]     JOBS=4 sets how many run at once
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd); root=$(cd "$here/../.." && pwd)
domain=files.sharelink.test
id=sharelink-test-${SCENARIO:-main}; net=$id server=$id-server laptop=$id-laptop
cleanup() { docker rm -f $server $laptop >/dev/null 2>&1 || true; docker network rm $net >/dev/null 2>&1 || true; }
image() { echo "sharelink-server:$(echo "$1" | tr ':/' '--')"; }

start() {  # start BASE_IMAGE
  cleanup; docker network create $net >/dev/null
  docker run -d --name $server --network $net --memory 1500m --cgroupns private --cap-add SYS_ADMIN --security-opt apparmor=unconfined \
    --security-opt seccomp=unconfined --tmpfs /run --tmpfs /run/lock "$(image "$1")" >/dev/null
  ip=$(docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' $server)
  docker run -d --name $laptop --network $net --add-host "$domain:$ip" --add-host "server:$ip" sharelink-laptop >/dev/null
  tar -C "$root" --exclude .git --exclude __pycache__ -c . | docker exec -i $laptop sh -c "mkdir ~/src && tar -x -C ~/src"
  key=$(docker exec $laptop cat /home/me/.ssh/id_ed25519.pub)
  for u in root dev pw; do srv "h=\$(getent passwd $u | cut -d: -f6); mkdir -p \$h/.ssh; echo '$key' > \$h/.ssh/authorized_keys; chown -R $u: \$h/.ssh; chmod 700 \$h/.ssh; chmod 600 \$h/.ssh/authorized_keys"; done
  for _ in $(seq 40); do lap ssh -o ConnectTimeout=2 root@server true 2>/dev/null && break; sleep 1; done
  lap sh /home/me/src/install.sh >/dev/null
}
srv() { docker exec $server sh -c "$1"; }
lap() { docker exec $laptop "$@"; }
want() { grep -qF -- "$1" <<<"$out" || { echo "MISSING: $1"; echo "$out"; exit 1; }; }
go() { out=$(lap "$@" 2>&1) || { echo "FAILED: $*"; echo "$out"; exit 1; }; }
nogo() { if out=$(lap "$@" 2>&1); then echo "SHOULD HAVE FAILED: $*"; echo "$out"; exit 1; fi; }
use_it() {
  lap sh -c 'printf "<h1>Hello from the laptop</h1>" > /tmp/p.html'
  go sharelink publish /tmp/p.html --title "First page" --for Kim --button Yes; link=$out; want "https://$domain/"
  go python3 -c "import ssl,urllib.request as u;print(u.urlopen('$link/raw',context=ssl._create_unverified_context()).read().decode())"; want "Hello from the laptop"
  go python3 -c "import ssl,urllib.request as u;print(u.urlopen(u.Request('$link/reply',b'{\"option\":0}'),context=ssl._create_unverified_context()).read())"
  go sharelink wait "$link" --timeout 5s; want 'tapped "Yes"'
}

blank_debian() {
  start debian:12
  go sharelink setup probe root@server; want "Setup installs Caddy"
  nogo sharelink setup verify; want "Nothing is set up yet"
  go sharelink setup install root@server --domain $domain --internal-tls; want "can now publish"
  go sharelink setup verify --insecure; want "DONE."; want "OK: chat apps show a preview picture"; use_it
  # The publish-only key must not give a shell or a tunnel.
  nogo ssh -i /home/me/.config/sharelink/id_ed25519 -o IdentitiesOnly=yes sharelink@server id; want "bad request"
  go sharelink setup install root@server --domain $domain --internal-tls; go sharelink list; want "First page"
  go sharelink setup uninstall root@server; srv 'test -d /var/lib/sharelink/blobs && ! test -e /opt/sharelink && systemctl is-active caddy' >/dev/null
}
blank_ubuntu_old() {  # no Caddy package of its own: uses Caddy's repository
  start ubuntu:22.04
  go sharelink setup install dev@server --domain $domain --internal-tls; go sharelink setup verify --insecure; want "DONE."; want "OK: chat apps show a preview picture"; use_it
}
blank_rocky() {
  start rockylinux:9
  go sharelink setup install root@server --domain $domain --internal-tls; go sharelink setup verify --insecure; want "DONE."; want "OK: chat apps show a preview picture"; use_it
}
existing_caddy() {  # another site must survive, and SSH only allows one login name
  start debian:12
  srv 'apt-get install -y -qq caddy >/dev/null 2>&1; printf ":8080 {\n respond \"my other site\"\n}\n" > /etc/caddy/Caddyfile; systemctl restart caddy; echo "AllowUsers dev" >> /etc/ssh/sshd_config; systemctl restart ssh'
  go sharelink setup probe dev@server; want "Caddy already runs here"
  go sharelink setup install dev@server --domain $domain --internal-tls; want "can now publish"
  go cat /home/me/.config/sharelink/config.json; want '"via": "sudo"'
  go sharelink setup verify --insecure; want "DONE."; want "OK: chat apps show a preview picture"; use_it
  [ "$(srv 'curl -s localhost:8080')" = "my other site" ]
  # A clash with an existing site must leave the old settings working.
  srv "printf 'files2.sharelink.test {\n respond \"taken\"\n}\n' >> /etc/caddy/Caddyfile; systemctl reload caddy; cp /etc/caddy/Caddyfile /tmp/before"
  nogo sharelink setup install dev@server --domain files2.sharelink.test --internal-tls; want "settings were put back"
  srv 'cmp /etc/caddy/Caddyfile /tmp/before; test "$(curl -s localhost:8080)" = "my other site"'
}
existing_nginx() {
  start ubuntu:24.04
  srv 'apt-get install -y -qq nginx openssl >/dev/null 2>&1; echo "my other site" > /var/www/html/index.html; systemctl start nginx'
  go sharelink setup probe dev@server; want "nginx already runs here"
  nogo sharelink setup install dev@server --domain $domain; want "no certificate yet"
  srv "test \"\$(curl -s localhost)\" = 'my other site'; d=/etc/letsencrypt/live/$domain; mkdir -p \$d; openssl req -x509 -newkey rsa:2048 -nodes -subj /CN=$domain -days 2 -keyout \$d/privkey.pem -out \$d/fullchain.pem 2>/dev/null"
  go sharelink setup install dev@server --domain $domain; go sharelink setup verify --insecure; want "DONE."; want "OK: chat apps show a preview picture"; use_it
  srv 'test "$(curl -s localhost)" = "my other site"; ! grep -q "k=" /var/log/nginx/access.log'
}
other_web_server() {
  start debian:12
  srv 'apt-get install -y -qq apache2 >/dev/null 2>&1; systemctl start apache2'
  go sharelink setup probe root@server; want "Another program uses the web ports"
  go sharelink setup install root@server --domain $domain; want "add a route from your web server"
  go sharelink list; want "no live links"; srv 'systemctl is-active apache2' >/dev/null
}
password_sudo() {
  start debian:12
  nogo sharelink setup install pw@server --domain $domain; want "run this yourself in a terminal"; want "ssh -t pw@server"
  nogo sharelink setup install pw@server --domain $domain --internal-tls
  line=$(grep "ssh -t" <<<"$out"); [[ $line == *"sudo sh"* ]]
  srv "$(sed "s/.*'sudo \(.*\)'/\1/; s#~#/home/pw#g" <<<"$line")" >/dev/null  # what the person runs, after typing the password
  go sharelink setup connect pw@server; want "can now publish"
  go sharelink setup verify --insecure; want "DONE."; want "OK: chat apps show a preview picture"; use_it
}
on_the_server() {  # the agent runs on the server itself, not on a laptop
  start ubuntu:24.04
  srv "echo '127.0.0.1 $domain' >> /etc/hosts; apt-get install -y -qq python3 >/dev/null 2>&1"
  docker exec $laptop tar -C /home/me -c src | docker exec -i -u dev $server sh -c 'tar -x -C /home/dev'
  lap() { docker exec -u dev -e HOME=/home/dev -e USER=dev $server env PATH=/home/dev/src/bin:/usr/bin:/bin "$@"; }
  go sharelink setup install local --domain $domain --internal-tls; want "can now publish"
  srv 'rm /etc/sudoers.d/dev'  # only the narrow rule from setup is left
  nogo sudo -n true
  go sharelink setup verify --insecure; want "DONE."; want "OK: chat apps show a preview picture"; use_it
}

if [ -n "${SCENARIO:-}" ]; then trap cleanup EXIT; cleanup; $SCENARIO; exit; fi
logs=$(mktemp -d); export DOCKER_CLI_HINTS=false
docker build -q -t sharelink-laptop -f "$here/laptop.Dockerfile" "$here" >/dev/null 2>"$logs/build" & 
for base in debian:12 ubuntu:22.04 ubuntu:24.04 rockylinux:9; do
  docker build -q -t "$(image $base)" --build-arg BASE=$base -f "$here/server.Dockerfile" "$here" >/dev/null 2>"$logs/build-${base%%:*}" &
done
wait
export here logs
one() { local t=$SECONDS; if SCENARIO=$1 timeout 300 "$here/run.sh" >"$logs/$1" 2>&1; then echo "PASS $1 ($((SECONDS - t))s)"; else echo "FAIL $1 ($((SECONDS - t))s)"; tail -25 "$logs/$1"; return 1; fi; }
export -f one
[ $# -gt 0 ] || set -- blank_rocky blank_ubuntu_old existing_nginx existing_caddy blank_debian other_web_server password_sudo on_the_server
printf '%s\n' "$@" | xargs -P "${JOBS:-4}" -I{} bash -c 'one {}'
