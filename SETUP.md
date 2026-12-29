# Setting up your server

**This guide is written for your AI agent.** Tell Claude Code, Codex or another agent with terminal access:

> Set up sharelink on my server, following SETUP.md in https://github.com/amirfish1/sharelink

No server? `sharelink local` makes links that open on your own computer only. See the [README](README.md#on-your-computer).

Otherwise, you need a Linux server you can log in to with SSH. Your agent does the rest and tells you when it needs you.

---

## For the agent

Lead the person through this. Assume they have a server and may not know anything else about it. Run the commands yourself, explain each result in one or two plain sentences, and ask one question at a time. Follow the `NEXT:` and `BLOCKER:` lines that the commands print.

**Rules**
- `probe`, `dns` and `verify` change nothing on the server. Run them freely.
- Before `install`, say what will change (the `Plan:` line) and get a yes.
- Never ask for a password, private key or provider login in chat. If one is needed, the person types it into their own terminal or browser.
- Other sites on the server must keep working. Do not stop, replace or reconfigure another program without asking.
- If a step fails twice for the same reason, stop repeating it. Read the logs, then explain what you found.

### 1. Install the command on this computer

```bash
git clone https://github.com/amirfish1/sharelink ~/.sharelink && sh ~/.sharelink/install.sh
```

If `sharelink` is not found afterwards, use `~/.local/bin/sharelink`.

### 2. Find the server

Look in `~/.ssh/config` and offer the names there. Otherwise ask: *"What do you type to log in to your server? Something like `ssh root@203.0.113.5`."* They may only know the provider. The server's page there shows its IP address, and usually the login name (`root`, `ubuntu`, `debian`, `ec2-user` or `opc`).

If you are running on the server itself, use `local` as the host in every command.

```bash
sharelink setup probe HOST
```

This reports the system, web server, firewall and plan. Solve every `BLOCKER` before going on.

<a id="ssh"></a>**SSH.** Setup needs key login. If login is refused:
1. Look for a key: `ls ~/.ssh/*.pub`. If there is none, make one with `ssh-keygen -t ed25519`.
2. If the person logs in with a password, have them run `ssh-copy-id USER@SERVER` in their own terminal.
3. If not, they can add the `.pub` line through the provider's website, under SSH keys or the server's web console.

### 3. Choose the address

Ask: *"Do you have a domain name? Links would look like `files.yourdomain.com`."* A subdomain does not affect an existing website or email.

```bash
sharelink setup dns HOST --domain files.example.com
```

If the record is missing, this prints exactly what to add and usually names the company to add it at. Give the person those values and wait for them, then run it again. If you already have an authorized tool for that DNS provider, offer to add the record.

**No domain?** Use the free `203-0-113-5.sslip.io` address that `probe` prints. It suits a trial, but it depends on an outside service, and links break if the server's IP changes. Moving to a real domain later is one `install` command, and links already sent will stop working.

### 4. Install

```bash
sharelink setup install HOST --domain files.example.com
```

| What `probe` found | What install does |
|---|---|
| Nothing on the web ports | Installs Caddy, which gets and renews the HTTPS certificate |
| Caddy | Adds one site using the existing web address. For multiple bind addresses, use `--proxy none` and follow “Another web server” below. Puts the old settings back if Caddy rejects it |
| nginx | Adds one site, and gets a certificate with certbot. The domain must already point here |
| Anything else | Installs sharelink only. Continue with *Another web server* below |

It also creates a `sharelink` system account, a background service, and an SSH key that can only publish files. It opens ports 80 and 443 in ufw or firewalld when one is active.

If sudo needs a password, the command prints a line for the person to run in their own terminal. Afterwards, run `sharelink setup connect HOST`.

### 5. Check

```bash
sharelink setup verify
```

This tests the address, certificate, publishing and chat preview, then prints a test link. **You are done when the person opens it on their phone.** Have them tap the button, then show them the reply with `sharelink wait ID`.

If the ports are not reachable, the provider's own firewall is the usual cause. The message says where to look. Allow TCP 80 and 443 from anywhere.

Oracle Cloud's Linux images also block ports inside the server. Show the person the current rules, ask first, then allow both ports and save the rules:

```bash
sudo iptables -I INPUT -p tcp -m multiport --dports 80,443 -j ACCEPT && sudo netfilter-persistent save
```

Finish by telling them what to say from now on: *"Make a page for this and send me a link."*

---

## Another web server

Setup leaves the program on ports 80 and 443 alone. sharelink runs on the server at `127.0.0.1:8858`; the `RESULT` line shows the real port. Add one route to the existing program:

- Send `https://files.example.com` to that address. Its existing certificate setup normally covers the new name.
- Pass the visitor's address as `X-Forwarded-For`.
- Turn off access logs for this site. Private links contain their key.

**Apache:** enable `proxy`, `proxy_http`, `ssl` and `headers`, get a certificate with `certbot --apache`, then add this inside the site's 443 block:

```apache
ProxyPass / http://127.0.0.1:8858/
ProxyPassReverse / http://127.0.0.1:8858/
RequestHeader unset Cookie
```

**Traefik, Nginx Proxy Manager, Coolify or another proxy in Docker:** a container cannot reach the server's `127.0.0.1`. Find the Docker gateway with `docker network inspect NETWORK` (often `172.17.0.1`), then run install again with `--proxy none --listen 172.17.0.1`. Point the proxy at `http://172.17.0.1:8858`.

**A home server, or one with no public ports:** use a tunnel the person already trusts, such as Cloudflare Tunnel. Install with `--proxy none` and send the public name to `http://127.0.0.1:8858`.

Then run `sharelink setup verify`. These routes depend on the person's own setup, and only the parts before the route are covered by our automatic tests.

## Later

| Task | Command |
|---|---|
| Update | `git -C ~/.sharelink pull && sharelink setup install HOST --domain files.example.com` |
| Publish from another computer | Do step 1 there, then run the same install command. Each computer gets its own key |
| Back up | Copy `/var/lib/sharelink` from the server |
| Remove | `sharelink setup uninstall HOST`. Shared files stay unless you add `--purge`, which erases them for good |
