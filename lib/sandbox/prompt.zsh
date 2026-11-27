# cwrap: [cwrap] marker in the prompt and the terminal window title (zsh). Sourced from
# ~/.zshrc.d/50-cwrap.zsh of the sandbox home; lives in the install, so fixes reach every sandbox.
#
# The marker is checked before every prompt (a precmd hook, added last), so startup files and
# prompt themes that set PROMPT or the title later do not remove it.

if [[ -o interactive ]]; then
    _cwrap_tag="cwrap"
    [[ -n "${CWRAP_PROFILE:-}" && "${CWRAP_PROFILE}" != default ]] && _cwrap_tag="cwrap:${CWRAP_PROFILE}"
    [[ "${CWRAP_GPU:-0}" == 1 ]] && _cwrap_tag="${_cwrap_tag}+gpu"

    _cwrap_precmd() {
        [[ "${PROMPT}" == *"[${_cwrap_tag}]"* ]] || PROMPT="%B%F{magenta}[${_cwrap_tag}]%f%b ${PROMPT}"
        case "${TERM:-}" in
            xterm*|rxvt*|screen*|tmux*|alacritty*|foot*|kitty*|vte*|gnome*|konsole*|st-*|wezterm*)
                print -Pn "\e]0;[${_cwrap_tag}] %n@%m: %~\a" ;;
        esac
    }
    autoload -Uz add-zsh-hook
    add-zsh-hook -d precmd _cwrap_precmd
    add-zsh-hook precmd _cwrap_precmd
fi
