# Loaded from the end of ~/.zshrc. Every tool is optional.
[[ -o interactive ]] || return 0

# --- PATH folders your previous shell had, saved by the installer --------------
if [[ -r ~/.config/kitty-setup/path-dirs ]]; then
    for _ks in ${(Oaf)"$(<~/.config/kitty-setup/path-dirs)"}; do
        [[ -d $_ks ]] && (( ! ${path[(Ie)$_ks]} )) && path=($_ks $path)
    done
    unset _ks
fi

# --- history and behaviour ----------------------------------------------------
HISTFILE=${HISTFILE:-~/.zsh_history}
HISTSIZE=50000
SAVEHIST=50000
setopt SHARE_HISTORY HIST_IGNORE_DUPS HIST_IGNORE_SPACE HIST_REDUCE_BLANKS
setopt INTERACTIVE_COMMENTS NO_NOMATCH NO_BEEP

# --- completion ---------------------------------------------------------------
if (( ! $+functions[compdef] )); then
    autoload -Uz compinit
    mkdir -p ${XDG_CACHE_HOME:-~/.cache}/zsh
    compinit -d ${XDG_CACHE_HOME:-~/.cache}/zsh/zcompdump
fi
(( $+commands[dircolors] )) && eval "$(dircolors -b)"
zstyle ':completion:*' menu select
zstyle ':completion:*' matcher-list '' 'm:{a-zA-Z}={A-Za-z}' 'r:|[._-]=* r:|=*'
zstyle ':completion:*' list-colors ${(s.:.)LS_COLORS}
zstyle ':completion:*' group-name ''
zstyle ':completion:*:descriptions' format '%F{cyan}%d%f'

# --- keys ---------------------------------------------------------------------
bindkey -e
autoload -Uz up-line-or-beginning-search down-line-or-beginning-search
zle -N up-line-or-beginning-search
zle -N down-line-or-beginning-search
bindkey '^[[A' up-line-or-beginning-search '^[OA' up-line-or-beginning-search
bindkey '^[[B' down-line-or-beginning-search '^[OB' down-line-or-beginning-search
bindkey '^[[H' beginning-of-line '^[OH' beginning-of-line
bindkey '^[[F' end-of-line '^[OF' end-of-line
bindkey '^[[3~' delete-char
bindkey '^[[1;5C' forward-word '^[[1;5D' backward-word
bindkey '^[[Z' reverse-menu-complete

# --- aliases ------------------------------------------------------------------
if (( $+commands[eza] )); then
    alias l='eza --icons=auto --group-directories-first'
    alias ll='eza -lah --icons=auto --group-directories-first --git'
    alias la='eza -a --icons=auto --group-directories-first'
    alias lt='eza --tree --level=2 --icons=auto --group-directories-first'
    alias lm='eza -lah --icons=auto --sort=modified'
fi
(( $+commands[lazygit] )) && alias lg='lazygit'
(( $+commands[batcat] && ! $+commands[bat] )) && alias bat='batcat'

# --- tools: order matters -----------------------------------------------------
export BAT_STYLE="numbers,changes,header"
export FZF_DEFAULT_OPTS="--height=60% --layout=reverse --border --info=inline"
(( $+commands[fzf] )) && eval "$(fzf --zsh 2>/dev/null)"
for _ks in /usr/share /usr/share/zsh/plugins /opt/homebrew/share /usr/local/share; do
    [[ -r $_ks/zsh-autosuggestions/zsh-autosuggestions.zsh ]] && { . $_ks/zsh-autosuggestions/zsh-autosuggestions.zsh; break; }
done
(( $+commands[starship] )) && eval "$(starship init zsh)"
(( $+commands[atuin] )) && eval "$(atuin init zsh --disable-up-arrow)"
(( $+commands[zoxide] )) && eval "$(zoxide init zsh)"
for _ks in /usr/share /usr/share/zsh/plugins /opt/homebrew/share /usr/local/share; do   # must be last
    [[ -r $_ks/zsh-syntax-highlighting/zsh-syntax-highlighting.zsh ]] && { . $_ks/zsh-syntax-highlighting/zsh-syntax-highlighting.zsh; break; }
done
unset _ks
