#!/usr/bin/env bash
# Full install test for a throwaway container. Do not run on your own computer.
set -euo pipefail
cd "$(dirname "$0")/.."
[ -e /.dockerenv ] || [ -n "${CI:-}" ] || { echo "run this in a container" >&2; exit 1; }
if command -v apt-get >/dev/null; then
    apt-get update -qq; apt-get install -y -qq git curl ca-certificates >/dev/null
else
    pacman -Syu --noconfirm --needed git curl >/dev/null
fi
HOME="$(mktemp -d)"; export HOME
unset XDG_CONFIG_HOME KITTY_CONFIG_DIRECTORY
git config --global merge.conflictStyle diff3   # an existing choice must survive
mkdir -p "$HOME/tools/first" "$HOME/tools/second"
login() { getent passwd "$(id -un)" | cut -d: -f7; }
before="$(login)"
PATH="$HOME/tools/first:$HOME/tools/second:$PATH" ./install.sh --no-font --keep-shell
[ "$(login)" = "$before" ]
./install.sh --no-font
./install.sh --no-font
case "$(login)" in */zsh) ;; *) echo "default shell is $(login)"; exit 1 ;; esac
for t in zsh starship fzf zoxide atuin eza delta lazygit btop fastfetch; do command -v "$t" >/dev/null || { echo "missing $t"; exit 1; }; done
[ "$(grep -c zsh.zsh "$HOME/.zshrc")" = 1 ]
[ "$(git config --global core.pager)" = delta ]
cat > "$HOME/check.zsh" <<'ZSH'
bad=0
for c in z ll lg bat; do whence $c >/dev/null || { print "missing command $c"; bad=1 }; done
for f in compdef _zsh_autosuggest_start _zsh_highlight '*starship_precmd' '*atuin_precmd'; do
    [[ -n ${(M)${(k)functions}:#${~f}} ]] || { print "missing function $f"; bad=1 }
done
[[ "$(bindkey '^R')" == *atuin* ]] || { print "Ctrl-R is not atuin"; bad=1 }
[[ "$(bindkey '^T')" == *fzf* ]] || { print "Ctrl-T is not fzf"; bad=1 }
[[ "$PATH" == $HOME/tools/first:$HOME/tools/second:* ]] || { print "PATH not carried over: $PATH"; bad=1 }
exit $bad
ZSH
zsh -ic ". $HOME/check.zsh" </dev/null
./install.sh --uninstall
[ "$(login)" = "$before" ]
[ -z "$(git config --global core.pager || true)" ]
[ "$(git config --global merge.conflictStyle)" = diff3 ]
[ ! -e "$HOME/.config/kitty-setup" ] && [ ! -e "$HOME/.config/starship.toml" ] && [ ! -e "$HOME/.config/lazygit/config.yml" ]
if grep -q zsh.zsh "$HOME/.zshrc"; then echo "line left in .zshrc"; exit 1; fi
echo "full test passed"
