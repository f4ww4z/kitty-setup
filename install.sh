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
SHELL_DIR="$HOME/.config/kitty-setup"

say()  { printf '\033[1;32m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33mnote:\033[0m %s\n' "$*" >&2; }
die()  { printf '\033[1;31merror:\033[0m %s\n' "$*" >&2; exit 1; }

usage() {
    cat <<'USAGE'
Usage: install.sh [options]
  --theme NAME   ayu (default), tokyo-night, dank-green, or none to keep your colours
  --no-font      do not download the CaskaydiaCove Nerd Font
  --keep-shell   set up zsh but do not make it the default shell
  --kitty-only   only set up kitty; skip zsh and the command-line tools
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

same_file() {
    [ "$(sha256 "$1")" = "$(sha256 "$2")" ]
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

as_root() {
    if [ "$(id -u)" = 0 ]; then "$@"; else sudo "$@"; fi
}

install_packages() {
    local manager="" p
    local -a cmd
    for p in apt-get pacman brew; do
        if command -v "$p" >/dev/null; then manager="$p"; break; fi
    done
    case "$manager" in
        apt-get)
            as_root apt-get update -qq || warn "apt-get update reported a problem"
            cmd=(as_root env DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-remove) ;;
        pacman) cmd=(as_root pacman -S --needed --noconfirm) ;;
        brew) cmd=(brew install) ;;
        *)
            warn "no apt, pacman or Homebrew here. Install these yourself: $SHELL_PACKAGES"
            return 0 ;;
    esac
    say "Installing zsh and tools with $manager (may ask for your password)"
    # shellcheck disable=SC2086  # the list is meant to be split
    if "${cmd[@]}" $SHELL_PACKAGES >"$TMP/packages.log" 2>&1 </dev/null; then return 0; fi
    warn "installing everything at once failed; trying one by one"
    for p in $SHELL_PACKAGES; do
        "${cmd[@]}" "$p" >>"$TMP/packages.log" 2>&1 </dev/null || warn "could not install $p; skipping it"
    done
}

add_config() {  # add_config SOURCE TARGET; keeps a file you already have
    cp "$1" "$SHELL_DIR/$(basename "$1")"
    if [ ! -e "$2" ]; then
        mkdir -p "$(dirname "$2")"
        cp "$1" "$2"
    elif ! same_file "$1" "$2"; then
        warn "kept your existing $2"
    fi
}

drop_config() {  # drop_config COPY TARGET; removes it only if you never changed it
    if [ -f "$1" ] && [ -f "$2" ] && same_file "$1" "$2"; then rm "$2"; fi
}

GIT_SETTINGS="core.pager=delta
interactive.diffFilter=delta --color-only
delta.navigate=true
delta.line-numbers=true
merge.conflictStyle=zdiff3"

add_git_settings() {
    if ! command -v git >/dev/null || ! command -v delta >/dev/null; then return 0; fi
    local pair current
    current="$(git config --global core.pager || true)"
    if [ -n "$current" ] && [ "$current" != delta ]; then
        warn "kept your git pager ($current); delta is installed but not used by git"
        return 0
    fi
    touch "$SHELL_DIR/git-settings"
    while IFS= read -r pair; do
        if ! git config --global "${pair%%=*}" >/dev/null; then
            git config --global "${pair%%=*}" "${pair#*=}"
            printf '%s\n' "$pair" >> "$SHELL_DIR/git-settings"
        fi
    done <<< "$GIT_SETTINGS"
}

drop_git_settings() {  # undo only what add_git_settings wrote
    [ -f "$SHELL_DIR/git-settings" ] || return 0
    local pair
    while IFS= read -r pair; do
        if [ "$(git config --global "${pair%%=*}" || true)" = "${pair#*=}" ]; then
            git config --global --unset "${pair%%=*}"
        fi
    done < "$SHELL_DIR/git-settings"
}

install_shell() {
    install_packages
    mkdir -p "$SHELL_DIR"
    cp "$SRC/shell/zsh.zsh" "$SHELL_DIR/zsh.zsh"
    add_config "$SRC/shell/starship.toml" "$HOME/.config/starship.toml"
    if [ "$(uname -s)" = Darwin ]; then
        add_config "$SRC/shell/lazygit.yml" "$HOME/Library/Application Support/lazygit/config.yml"
    else
        add_config "$SRC/shell/lazygit.yml" "$HOME/.config/lazygit/config.yml"
    fi
    add_git_settings
    add_line "$HOME/.zshrc" "$ZSH_LINE"
    save_path
}

save_path() {  # zsh does not read .bashrc, so remember the PATH folders it added
    local dir
    touch "$SHELL_DIR/path-dirs"
    while IFS= read -r dir; do
        case "$dir" in
            "${VIRTUAL_ENV:-/none}"/*) continue ;;
            "$HOME"/*) ;;
            *) continue ;;
        esac
        if [ -d "$dir" ] && ! grep -qxF -- "$dir" "$SHELL_DIR/path-dirs"; then
            printf '%s\n' "$dir" >> "$SHELL_DIR/path-dirs"
        fi
    done <<< "${PATH//:/$'\n'}"
}

login_shell() {
    if [ "$(uname -s)" = Darwin ]; then
        dscl . -read "/Users/$(id -un)" UserShell | awk '{print $2}'
    else
        getent passwd "$(id -un)" | cut -d: -f7
    fi
}

set_login_shell() {  # set_login_shell PATH; also updates a running tmux
    local user
    user="$(id -un)"
    if ! grep -qxF -- "$1" /etc/shells 2>/dev/null; then
        printf '%s\n' "$1" | as_root tee -a /etc/shells >/dev/null || return 1
    fi
    as_root chsh -s "$1" "$user" >/dev/null || as_root usermod -s "$1" "$user" || return 1
    [ "$(login_shell)" = "$1" ] || return 1
    if command -v tmux >/dev/null; then tmux set-option -g default-shell "$1" 2>/dev/null || true; fi
}

make_zsh_default() {
    local zsh="" old p
    for p in /usr/bin/zsh /bin/zsh "$(command -v zsh || true)"; do
        if [ -n "$p" ] && [ -x "$p" ]; then zsh="$p"; break; fi
    done
    if [ -z "$zsh" ] || ! "$zsh" -c true; then
        warn "zsh is not working here, so your default shell was not changed"
        return 0
    fi
    old="$(login_shell || true)"
    case "$old" in
        */zsh) say "zsh is already your default shell"; return 0 ;;
    esac
    say "Making zsh your default shell (may ask for your password)"
    if set_login_shell "$zsh"; then
        printf '%s\n' "$old" > "$SHELL_DIR/previous-shell"
        say "Log out and back in so every app uses zsh"
    else
        warn "could not change your default shell. Try: chsh -s $zsh"
    fi
}

restore_shell() {
    [ -f "$SHELL_DIR/previous-shell" ] || return 0
    local old
    old="$(cat "$SHELL_DIR/previous-shell")"
    case "$(login_shell || true)" in
        */zsh) ;;
        *) return 0 ;;
    esac
    if [ -x "$old" ] && set_login_shell "$old"; then
        say "Default shell is $old again"
    else
        warn "could not restore your old shell. Try: chsh -s $old"
    fi
}

main() {
    local theme=ayu font=1 shell=1 default_shell=1 uninstall=0
    while [ $# -gt 0 ]; do
        case "$1" in
            --theme) [ $# -ge 2 ] || die "--theme needs a name"; theme="$2"; shift ;;
            --theme=*) theme="${1#*=}" ;;
            --no-font) font=0 ;;
            --keep-shell) default_shell=0 ;;
            --kitty-only) shell=0 ;;
            --shell) shell=1 ;;  # the default; kept for older commands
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
        drop_config "$SHELL_DIR/starship.toml" "$HOME/.config/starship.toml"
        drop_config "$SHELL_DIR/lazygit.yml" "$HOME/.config/lazygit/config.yml"
        drop_config "$SHELL_DIR/lazygit.yml" "$HOME/Library/Application Support/lazygit/config.yml"
        drop_git_settings
        restore_shell
        rm -rf "$dest" "$SHELL_DIR"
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
    if [ "$shell" = 1 ]; then
        install_shell
        if [ "$default_shell" = 1 ]; then make_zsh_default; fi
    fi
    if ! command -v kitty >/dev/null; then
        warn "kitty is not installed yet: https://sw.kovidgoyal.net/kitty/binary/"
    fi
    say "Done. Open kitty, or press Ctrl+Shift+F5 in it to reload."
}

main "$@"
