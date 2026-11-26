# ~/.bashrc.d/50-cwrap.sh - interactive shell settings for the cwrap sandbox.
# Created once by cwrap; edit freely (it is not overwritten).

# Prompt marker so it is always obvious that you are inside the sandbox.
if [ -n "${PS1:-}" ] && [ -z "${CWRAP_PS1_DONE:-}" ]; then
    _cwrap_tag="cwrap"
    [ -n "${CWRAP_PROFILE:-}" ] && [ "${CWRAP_PROFILE}" != default ] && _cwrap_tag="cwrap:${CWRAP_PROFILE}"
    [ "${CWRAP_GPU:-0}" = 1 ] && _cwrap_tag="${_cwrap_tag}+gpu"
    PS1="\[\e[1;35m\][${_cwrap_tag}]\[\e[0m\] ${PS1}"
    export CWRAP_PS1_DONE=1
    unset _cwrap_tag
fi
