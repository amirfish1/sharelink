# sharelink

**Your AI agent makes a page. You get a link, on your own server.**

![A design page opened from a link, with reply buttons under it](docs/example.png)

Ask Claude Code or Codex for a mockup, a report or a plan, then say *"send me a link"*. Open it on your phone, or send it to someone. They can tap a reply, and your agent sees it.

## Get started

### On this computer only

No server or domain needed. Links open in the browser on this computer, and your agent sees your replies. Tell your agent:

> Install sharelink from https://github.com/amirfish1/sharelink and run it on this computer only

Or do it yourself:

```bash
git clone https://github.com/amirfish1/sharelink ~/.sharelink && sh ~/.sharelink/install.sh
~/.local/bin/sharelink local
```

You can add a server later. Links you already made stay on this computer.

### For links anyone can open

You need a Linux server you can log in to. Tell your agent:

> Set up sharelink on my server, following SETUP.md in https://github.com/amirfish1/sharelink

It checks the server, explains what it will change, tells you which domain record to add, installs everything, and sends you a test link. If you don't have a domain, it can use a free address to try it out. [How setup works](SETUP.md)

## Ask for a link

Installing adds a skill to Claude Code and Codex, so you can use plain words:

> Make a mockup of the settings page and send me a link

> Share this report with Kim, and add a "Looks good" button

If your agent was already open when you installed it and doesn't know what you mean, start a new session. Agents without skills can use the [commands](#commands).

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
