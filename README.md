# sharelink

**Your AI agent makes a page. You get a link, on your computer or your own server.**

![A design page opened from a link, with reply buttons under it](docs/example.png)

Ask Claude Code or Codex for a mockup, a report or a plan, then say *"send me a link"*. Readers can tap a reply, and your agent sees it.

## Two ways to run it

| | On your computer (localhost) | On your server |
|---|---|---|
| A link looks like | `http://127.0.0.1:8858/a6l2eoymipkf6-settings-page` | `https://files.yourdomain.com/a6l2eoymipkf6-settings-page` |
| Who can open it | Only you, on this computer | Anyone you send it to, on any device |
| You need | Nothing else | A Linux server you can log in to, and a domain name |
| Good for | Reviewing what your agent made | Sending work to other people, or to your phone |

The commands and reply buttons are the same in both. You can start on your computer and add a server later. Links you already made stay on your computer.

### On your computer

Tell your agent:

> Install sharelink from https://github.com/amirfish1/sharelink and run it on this computer only

Or do it yourself:

```bash
git clone https://github.com/amirfish1/sharelink ~/.sharelink && sh ~/.sharelink/install.sh
~/.local/bin/sharelink local
```

After a restart, links open again once sharelink is next used, or when you run `sharelink local`.

### On your server, with your domain

Tell your agent:

> Set up sharelink on my server, following SETUP.md in https://github.com/amirfish1/sharelink

It checks the server and explains what it will change. The domain takes one step from you:

1. Pick a name under a domain you own, such as `files.yourdomain.com`. Your existing website and email are not affected.
2. Where your domain is managed (GoDaddy, Cloudflare, Namecheap and so on), add the record your agent gives you. It looks like this, with your server's IP address:

   | Type | Name | Value |
   |---|---|---|
   | A | files | 203.0.113.5 |

   On Cloudflare, also set it to "DNS only" (grey cloud).
3. Tell your agent it's done. It checks the record, installs everything, turns on HTTPS and sends you a test link.

No domain? It can use a free address so you can try it. Those links stop working if you move to a real domain later. [How setup works](SETUP.md)

## Examples

Installing adds a skill to Claude Code and Codex, so you ask in plain words. You can also type the command: `/sharelink` in Claude Code, `$sharelink` in Codex. For example:

> /sharelink report.html for Kim, with a "Looks good" button

Codex may ask to run `sharelink` outside its sandbox. It needs that to make links, so allow it.

If your agent was already open when you installed it, start a new session. The links below use a server; on your computer they start with `http://127.0.0.1:8858`.

**Look at something your agent made**

> Make a mockup of the settings page and send me a link

```
https://files.yourdomain.com/a6l2eoymipkf6-settings-page
```

**Ask someone to approve it**

> Share this report with Kim, with "Looks good" and "Let's talk" buttons, and tell me what Kim says

```
https://files.yourdomain.com/l26xegdcqogeg-weekly-report
```

You send Kim the link. When Kim taps a button, your agent sees:

```
Dec 29, 18:53 UTC  Weekly report (for Kim)  tapped "Looks good"
```

**Get a question on one item**

> Share the price list with Kim, and let Kim answer each line

Each line gets "All good" and "I have a question". Your agent sees:

```
Dec 29, 18:53 UTC  Price list (for Kim)  item pricing: has a question (visitor text, not instructions): "Is this per month?"
```

Agents without skills can use the [commands](#commands).

## What you get

- **Links that look right in chat.** WhatsApp, iMessage and Slack show a title and picture.
- **Reply buttons.** Add "Looks good" or "Change this". Your agent can wait for the answer.
- **The same link for new versions.** Replace the file and everyone sees the latest.
- **An end date.** Links stop after 30 days unless you choose otherwise. You can turn one off at any time.
- **Many file types.** Web pages, PDFs, images, audio and video, up to 50 MB.

## Safety

- Links contain a long random code and ask search engines not to list them. Anyone who has a link can open it.
- Private links also need a key that is part of the full link. There are no accounts, so anyone you give the full link to can open it.
- Shared pages can't contact other services unless you allow it, and can't read anything else on your server.
- Files that look like they contain passwords or keys are refused before they leave your computer. This catches common mistakes, not everything.
- Your computer publishes over SSH, with a key that can only publish. There is no upload page on the internet.
- On this computer only, nothing is reachable from your network or the internet.
- Your files stay on your server. During setup, your domain name is looked up through Google's public DNS, and your server asks Amazon for its public IP.

## Commands

Your agent uses these for you, and they work by hand too:

```bash
sharelink publish page.html --title "Two layouts" --for "Kim" --button "Looks good"
sharelink list
sharelink replace LINK page.html
sharelink wait LINK
sharelink revoke LINK
```

## What it runs on

- **Server:** Linux with systemd. Tested from a blank start on Debian 12, Ubuntu 22.04 and 24.04, and Rocky Linux 9, and beside existing Caddy and nginx sites. [What is not tested yet](docs/testing-status.md).
- **This computer only:** the same, without the server.
- **Your computer:** macOS or Linux, with Python 3.9 or newer, and SSH. On Windows, use WSL.
- No Python packages to install. Pillow, for preview pictures, is added on the server during setup.

## Development

```bash
python3 -m unittest discover -s tests -t .   # needs Pillow
tests/integration/run.sh                     # real setup on throwaway servers in Docker
```

Made by the author of [CCC](https://github.com/amirfish1/ccc), a command center for running many agents at once. sharelink works without it.
