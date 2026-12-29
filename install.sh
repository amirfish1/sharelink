#!/bin/sh
# Run on your own computer: adds the `sharelink` command and the agent skills.
set -eu
root=$(cd "$(dirname "$0")" && pwd)
python3 -c 'import sys; sys.exit(sys.version_info < (3, 9))' || { echo "Python 3.9 or newer is needed." >&2; exit 1; }
command -v ssh >/dev/null || { echo "The ssh command is needed." >&2; exit 1; }
link() {
  if [ -e "$2" ] && [ ! -L "$2" ]; then echo "Skipped $2: something else is already there." >&2; return; fi
  mkdir -p "$(dirname "$2")"; rm -f "$2"; ln -s "$1" "$2"; echo "Linked $2"
}
link "$root/bin/sharelink" "$HOME/.local/bin/sharelink"
for agent in .claude .codex; do
  [ -d "$HOME/$agent" ] || continue
  for skill in sharelink sharelink-setup; do link "$root/skills/$skill" "$HOME/$agent/skills/$skill"; done
done
case ":$PATH:" in *":$HOME/.local/bin:"*) ;; *) echo "Note: $HOME/.local/bin is not on your PATH. Use $HOME/.local/bin/sharelink, or add it." ;; esac
echo "Next, choose one:"
echo "  sharelink local              links open on this computer only; no server needed"
echo "  sharelink setup probe HOST   links anyone can open, from your server (HOST is what you type after ssh; use 'local' on the server itself)"
