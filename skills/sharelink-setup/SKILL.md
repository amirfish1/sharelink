---
name: sharelink-setup
description: Use when someone wants to set up, update, repair, move or remove their own sharelink server, says "set up share links on my server", or when `sharelink` reports that no server is set up or that it cannot reach the server.
---

# Set up a sharelink server

Read `SETUP.md` in the sharelink folder and follow "For the agent". Find the folder with:

```bash
dirname "$(dirname "$(readlink -f "$(command -v sharelink || echo ~/.local/bin/sharelink)")")"
```

For a repair, start with `sharelink setup verify`. It names the part that fails and the next step.
