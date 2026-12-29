# Testing status

`tests/integration/run.sh` runs the real setup in Docker: blank Debian 12,
Ubuntu 22.04 and Rocky Linux 9, a server with Caddy, with nginx or with Apache
(left alone), sudo that needs a password, and an agent on the server itself
(Ubuntu 24.04). The laptop commands were also tested on macOS.

`sharelink local` is tested on Linux and macOS. Claude Code was given plain
requests like the ones in the README and used the skill correctly, both with
local links set up and with nothing set up. `/sharelink` was tried in
Claude Code and `$sharelink` in Codex. Codex's sandbox blocks publishing, so it
was tested with the sandbox off; its permission prompt has not been tried.

Not tested yet:

- A real server with a real domain and a Let's Encrypt certificate. The tests
  use local certificates.
- Hosting companies' own firewalls, and SELinux in enforcing mode.
- The instructions for Traefik, Coolify, Nginx Proxy Manager, an Apache route,
  Cloudflare Tunnel and Oracle's iptables rules.
- Windows. Use WSL.
- An agent following `SETUP.md` from start to finish without help.
