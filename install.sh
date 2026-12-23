#!/usr/bin/env bash
# kitty-setup installer: https://github.com/f4ww4z/kitty-setup
set -euo pipefail

REPO="f4ww4z/kitty-setup"
REF="${KITTY_SETUP_REF:-main}"
FONT_URL="https://github.com/ryanoasis/nerd-fonts/releases/download/v3.5.1/CascadiaCode.tar.xz"
FONT_SHA256="ae598e9401e2846aa3ee364513715de0490b844a4b54f0768991f45f23aa8369"
KITTY_LINE="include kitty-setup/kitty-setup.conf"
ZSH_LINE='[ -f ~/.config/kitty-setup/zsh.zsh ] && . ~/.config/kitty-setup/zsh.zsh'
SHELL_PACKAGES="zsh zsh-autosuggestions zsh-syntax-highlighting starship fzf zoxide atuin eza bat git-delta lazygit btop fastfetch"

say()  { printf '\033[1;32m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33mnote:\033[0m %s\n' "$*" >&2; }
die()  { printf '\033[1;31merror:\033[0m %s\n' "$*" >&2; exit 1; }

usage() {
    cat <<'USAGE'
Usage: install.sh [options]
  --theme NAME   ayu (default), tokyo-night, dank-green, or none to keep your colours
  --no-font      do not download the CaskaydiaCove Nerd Font
  --shell        also set up zsh, its completion and command-line tools
  --uninstall    remove everything this installer added (fonts and packages stay)
  -h, --help     show this help
USAGE
}

backup() {  # copy a file aside once per run
    if [ -e "$1" ] && [ ! -e "$1.bak-$STAMP" ]; then
        cp -L "$1" "$1.bak-$STAMP"
        say "Backed up $1 to $1.bak-$STAMP"
    fi
}

add_line() {  # add_line FILE LINE
    if [ -e "$1" ] && grep -qxF -- "$2" "$1"; then return 0; fi
    backup "$1"
    mkdir -p "$(dirname "$1")"
    printf '\n%s\n' "$2" >> "$1"
}

drop_line() {  # drop_line FILE LINE; writes in place so symlinks survive
    if [ ! -e "$1" ] || ! grep -qxF -- "$2" "$1"; then return 0; fi
    backup "$1"
    { grep -vxF -- "$2" "$1" || true; } > "$TMP/kept"
    cat "$TMP/kept" > "$1"
}

sha256() {
    if command -v sha256sum >/dev/null; then sha256sum "$1"; else shasum -a 256 "$1"; fi | cut -d' ' -f1
}

install_font() {
    local dir="${XDG_DATA_HOME:-$HOME/.local/share}/fonts/CaskaydiaCove"
    if [ "$(uname -s)" = Darwin ]; then dir="$HOME/Library/Fonts"; fi
    if ls "$dir"/CaskaydiaCoveNerdFontMono-Regular.ttf >/dev/null 2>&1 ||
        { command -v fc-list >/dev/null && fc-list | grep 'CaskaydiaCove Nerd Font Mono' >/dev/null; }; then
        say "Font already installed"
        return 0
    fi
    say "Downloading CaskaydiaCove Nerd Font"
    if ! curl -fsSL "$FONT_URL" -o "$TMP/font.tar.xz"; then
        warn "font download failed; install any Nerd Font and set font_family"
        return 0
    fi
    [ "$(sha256 "$TMP/font.tar.xz")" = "$FONT_SHA256" ] || die "font checksum does not match; nothing was installed from it"
    mkdir -p "$TMP/font" "$dir"
    if ! tar -xJf "$TMP/font.tar.xz" -C "$TMP/font"; then
        warn "could not unpack the font (is xz installed?)"
        return 0
    fi
    cp "$TMP"/font/CaskaydiaCoveNerdFontMono-*.ttf "$dir/"
    if command -v fc-cache >/dev/null; then fc-cache -f "$dir" || true; fi
}

install_shell() {
    local sudo="" dest="$HOME/.config/kitty-setup"
    if command -v apt-get >/dev/null; then
        if [ "$(id -u)" != 0 ]; then sudo=sudo; fi
        say "Installing packages with apt (may ask for your password)"
        $sudo apt-get update -qq || warn "apt-get update reported a problem"
        for p in $SHELL_PACKAGES; do
            $sudo env DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-remove "$p" >/dev/null 2>&1 </dev/null ||
                warn "could not install $p; skipping it"
        done
    else
        warn "no apt here. Install these with your package manager: $SHELL_PACKAGES"
    fi
    mkdir -p "$dest"
    cp "$SRC/shell/zsh.zsh" "$dest/zsh.zsh"
    if [ -e "$HOME/.config/starship.toml" ]; then
        warn "kept your existing ~/.config/starship.toml"
    else
        cp "$SRC/shell/starship.toml" "$HOME/.config/starship.toml"
    fi
    add_line "$HOME/.zshrc" "$ZSH_LINE"
    say "To make zsh your default shell: chsh -s \"\$(command -v zsh)\""
}

main() {
    local theme=ayu font=1 shell=0 uninstall=0
    while [ $# -gt 0 ]; do
        case "$1" in
            --theme) [ $# -ge 2 ] || die "--theme needs a name"; theme="$2"; shift ;;
            --theme=*) theme="${1#*=}" ;;
            --no-font) font=0 ;;
            --shell) shell=1 ;;
            --uninstall) uninstall=1 ;;
            -h|--help) usage; exit 0 ;;
            *) usage >&2; die "unknown option: $1" ;;
        esac
        shift
    done

    STAMP="$(date +%Y%m%d-%H%M%S)"
    TMP="$(mktemp -d)"
    trap 'rm -rf "$TMP"' EXIT
    local kitty_dir="${KITTY_CONFIG_DIRECTORY:-${XDG_CONFIG_HOME:-$HOME/.config}/kitty}"
    local dest="$kitty_dir/kitty-setup"

    if [ "$uninstall" = 1 ]; then
        drop_line "$kitty_dir/kitty.conf" "$KITTY_LINE"
        drop_line "$HOME/.zshrc" "$ZSH_LINE"
        rm -rf "$dest" "$HOME/.config/kitty-setup"
        say "Removed. Press Ctrl+Shift+F5 in kitty to reload."
        exit 0
    fi

    case "$theme" in
        ayu|tokyo-night|dank-green|none) ;;
        *) die "unknown theme: $theme (try ayu, tokyo-night, dank-green or none)" ;;
    esac

    # Use the files next to this script when run from a clone, else download them.
    local here=""
    if [ -n "${BASH_SOURCE[0]:-}" ] && [ -f "${BASH_SOURCE[0]}" ]; then
        here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
    fi
    if [ -n "$here" ] && [ -f "$here/config/kitty-setup.conf" ]; then
        SRC="$here"
    else
        command -v curl >/dev/null || die "curl is required"
        say "Downloading $REPO ($REF)"
        mkdir "$TMP/src"
        curl -fsSL "https://github.com/$REPO/archive/$REF.tar.gz" | tar -xz -C "$TMP/src" --strip-components=1
        SRC="$TMP/src"
    fi

    say "Installing kitty settings to $dest"
    mkdir -p "$dest/ssh-picker"
    cp "$SRC"/config/*.conf "$dest/"
    cp "$SRC/extensions/ssh-picker/ssh_picker.py" "$SRC/LICENSE" "$dest/ssh-picker/"
    if [ "$theme" = none ]; then
        echo "# No theme: your own colours are used." > "$dest/theme.conf"
    else
        cp "$SRC/themes/$theme.conf" "$dest/theme.conf"
    fi
    add_line "$kitty_dir/kitty.conf" "$KITTY_LINE"

    if [ "$theme" != none ] && ls "$kitty_dir"/*-theme.auto.conf >/dev/null 2>&1; then
        warn "the *-theme.auto.conf files in $kitty_dir override this theme"
    fi
    if [ "$font" = 1 ]; then install_font; fi
    if [ "$shell" = 1 ]; then install_shell; fi
    if ! command -v kitty >/dev/null; then
        warn "kitty is not installed yet: https://sw.kovidgoyal.net/kitty/binary/"
    fi
    say "Done. Open kitty, or press Ctrl+Shift+F5 in it to reload."
}

main "$@"
