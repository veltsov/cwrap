# cwrap: [cwrap] marker in the prompt and the terminal window title (bash). Sourced from
# ~/.bashrc.d/50-cwrap.sh of the sandbox home; lives in the install, so fixes reach every sandbox.
#
# The marker is checked before every prompt (PROMPT_COMMAND, added last), so startup files that
# set PS1 or the title later (distro or site files, prompt themes) do not remove it.

if [ -n "${PS1:-}" ]; then
    _cwrap_tag="cwrap"
    [ -n "${CWRAP_PROFILE:-}" ] && [ "${CWRAP_PROFILE}" != default ] && _cwrap_tag="cwrap:${CWRAP_PROFILE}"
    [ "${CWRAP_GPU:-0}" = 1 ] && _cwrap_tag="${_cwrap_tag}+gpu"

    _cwrap_prompt() {
        case "${PS1}" in
            *"[${_cwrap_tag}]"*) ;;
            *) PS1="\[\e[1;35m\][${_cwrap_tag}]\[\e[0m\] ${PS1}" ;;
        esac
        case "${TERM:-}" in
            xterm*|rxvt*|screen*|tmux*|alacritty*|foot*|kitty*|vte*|gnome*|konsole*|st-*|wezterm*)
                printf '\033]0;[%s] %s@%s: %s\007' "${_cwrap_tag}" "${USER:-}" "${HOSTNAME%%.*}" \
                    "${PWD/#${HOME}/\~}" ;;
        esac
    }
    case ";${PROMPT_COMMAND:-};" in
        *";_cwrap_prompt;"*) ;;
        *) PROMPT_COMMAND="${PROMPT_COMMAND:+${PROMPT_COMMAND%;};}_cwrap_prompt" ;;
    esac
    _cwrap_prompt
fi
