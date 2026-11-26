# cwrap environment for every process in the sandbox (sourced by entry.sh; also usable from
# shell rc files). Must be POSIX sh compatible and idempotent.

_cwrap_path_prepend() {
    case ":${PATH}:" in
        *":$1:"*) ;;
        *) { [ -d "$1" ] || [ "${2:-}" = force ]; } && PATH="$1:${PATH}" ;;
    esac
}

# Order matters: the last prepended entry wins.
if [ -d /usr/local/cuda/bin ]; then
    _cwrap_path_prepend /usr/local/cuda/bin
fi
_cwrap_path_prepend "${HOME}/.cargo/bin"
_cwrap_path_prepend "${HOME}/bin"
_cwrap_path_prepend "${HOME}/.local/bin" force
export PATH
unset -f _cwrap_path_prepend

export XDG_CONFIG_HOME="${XDG_CONFIG_HOME:-${HOME}/.config}"
export XDG_CACHE_HOME="${XDG_CACHE_HOME:-${HOME}/.cache}"
export XDG_DATA_HOME="${XDG_DATA_HOME:-${HOME}/.local/share}"
if [ -z "${XDG_RUNTIME_DIR:-}" ]; then
    XDG_RUNTIME_DIR="/run/user/$(id -u)"
    export XDG_RUNTIME_DIR
fi
[ -d "${XDG_RUNTIME_DIR}" ] || mkdir -p -m 0700 "${XDG_RUNTIME_DIR}" 2>/dev/null || true

export CWRAP=1
