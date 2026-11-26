#!/bin/bash
# cwrap: initialise the sandbox home. Works on a completely empty directory and on an existing
# one (e.g. ~/agentfs/home); safe to run on every start (each step checks whether it is done, and
# the fast path exits immediately once everything is in place).
#
# Environment (set by the cwrap launcher):
#   CWRAP_SSH_KEYGEN=yes|no         generate ~/.ssh/id_<type> if no key exists
#   CWRAP_SSH_KEY_TYPE=ed25519      key type
#   CWRAP_SSH_KEY_COMMENT           key comment
#   CWRAP_GIT_NAME / CWRAP_GIT_EMAIL  git identity (copied from the host's git config)
#   CWRAP_CLAUDE_INSTALL=native|none  native: self-updating Claude Code in ~/.local/bin
#   CWRAP_OFFLINE=1                 skip steps that need the network
#   CWRAP_LIB, CWRAP_SKEL           overrides (used by tests)

set -u

CWRAP_LIB="${CWRAP_LIB:-/run/cwrap/lib}"
CWRAP_SKEL="${CWRAP_SKEL:-/etc/skel}"
INIT_VERSION=1
STATE_DIR="${HOME}/.cwrap"
MARKER="${STATE_DIR}/initialized"

say() { printf 'cwrap: %s\n' "$*" >&2; }

if [ -z "${HOME:-}" ] || [ "${HOME}" = / ] || [ ! -d "${HOME}" ] || [ ! -w "${HOME}" ]; then
    say "error: sandbox home '${HOME:-}' is missing or not writable"
    exit 1
fi

mkdir -p "${STATE_DIR}"
chmod 700 "${STATE_DIR}" 2>/dev/null || true

# Serialise concurrent first starts (two sandboxes started at the same time).
exec 9>"${STATE_DIR}/init.lock"
if command -v flock >/dev/null 2>&1; then
    flock -w 120 9 || say "warning: could not get init lock, continuing"
fi

first_run=0
prev_version=0
if [ -f "${MARKER}" ]; then
    prev_version="$(sed -n 's/^version=//p' "${MARKER}" 2>/dev/null | head -n1)"
    prev_version="${prev_version:-0}"
else
    first_run=1
fi

# Fast path: everything done for this init version and the native claude still present.
if [ "${first_run}" = 0 ] && [ "${prev_version}" -ge "${INIT_VERSION}" ] 2>/dev/null; then
    _failed="${STATE_DIR}/claude-install-failed"
    if [ "${CWRAP_CLAUDE_INSTALL:-native}" != native ] || [ -x "${HOME}/.local/bin/claude" ] \
       || [ "${CWRAP_OFFLINE:-0}" = 1 ] \
       || { [ -f "${_failed}" ] && [ -z "$(find "${_failed}" -mmin +1440 2>/dev/null)" ]; }; then
        exit 0
    fi
fi

[ "${first_run}" = 1 ] && say "initialising sandbox home ${HOME}"

# --- 1. directory structure ---------------------------------------------------------------------
mkdir -p "${HOME}/.config" "${HOME}/.cache" "${HOME}/.local/bin" "${HOME}/.local/share" \
         "${HOME}/.local/state" "${HOME}/.bashrc.d"
mkdir -p "${HOME}/.ssh" && chmod 700 "${HOME}/.ssh"

# --- 2. skeleton files (.bashrc, .profile, ...), only those that are missing ------------------------
if [ -d "${CWRAP_SKEL}" ]; then
    for f in "${CWRAP_SKEL}"/.[!.]* "${CWRAP_SKEL}"/*; do
        [ -e "$f" ] || continue
        base="$(basename "$f")"
        [ -e "${HOME}/${base}" ] || cp -a "$f" "${HOME}/${base}"
    done
fi
[ -e "${HOME}/.bashrc" ] || : > "${HOME}/.bashrc"
[ -e "${HOME}/.profile" ] || printf '[ -n "$BASH_VERSION" ] && [ -f "$HOME/.bashrc" ] && . "$HOME/.bashrc"\n' > "${HOME}/.profile"

# --- 3. ~/.bashrc.d hook + cwrap snippet -----------------------------------------------------------
if ! grep -q 'cwrap-bashrc-hook\|csbx-bashrc-hook' "${HOME}/.bashrc" 2>/dev/null; then
    cat >> "${HOME}/.bashrc" <<'EOF'

# >>> cwrap-bashrc-hook >>>
if [ -d "$HOME/.bashrc.d" ]; then
    for _f in "$HOME"/.bashrc.d/*.sh; do [ -r "$_f" ] && . "$_f"; done
    unset _f
fi
# <<< cwrap-bashrc-hook <<<
EOF
fi
if [ ! -e "${HOME}/.bashrc.d/50-cwrap.sh" ] && [ -r "${CWRAP_LIB}/bashrc-cwrap.sh" ]; then
    cp "${CWRAP_LIB}/bashrc-cwrap.sh" "${HOME}/.bashrc.d/50-cwrap.sh"
fi

# --- 4. ssh key --------------------------------------------------------------------------------------
new_key=""
if [ "${CWRAP_SSH_KEYGEN:-yes}" = yes ]; then
    ktype="${CWRAP_SSH_KEY_TYPE:-ed25519}"
    if ! ls "${HOME}"/.ssh/id_* >/dev/null 2>&1; then
        if command -v ssh-keygen >/dev/null 2>&1; then
            comment="${CWRAP_SSH_KEY_COMMENT:-$(id -un 2>/dev/null || echo user)@cwrap}"
            if ssh-keygen -q -t "${ktype}" -N "" -C "${comment}" -f "${HOME}/.ssh/id_${ktype}" </dev/null; then
                new_key="${HOME}/.ssh/id_${ktype}.pub"
            else
                say "warning: ssh-keygen failed"
            fi
        fi
    fi
fi

# --- 5. git identity --------------------------------------------------------------------------------
if command -v git >/dev/null 2>&1; then
    if [ -n "${CWRAP_GIT_NAME:-}" ] && ! git config --global user.name >/dev/null 2>&1; then
        git config --global user.name "${CWRAP_GIT_NAME}"
    fi
    if [ -n "${CWRAP_GIT_EMAIL:-}" ] && ! git config --global user.email >/dev/null 2>&1; then
        git config --global user.email "${CWRAP_GIT_EMAIL}"
    fi
fi

# --- 6. Claude Code, self-updating copy in the sandbox home -----------------------------------------
if [ "${CWRAP_CLAUDE_INSTALL:-native}" = native ] && [ ! -x "${HOME}/.local/bin/claude" ]; then
    failed="${STATE_DIR}/claude-install-failed"
    retry=1
    # After a failure, retry at most once a day.
    if [ -f "${failed}" ] && [ -z "$(find "${failed}" -mmin +1440 2>/dev/null)" ]; then
        retry=0
    fi
    if [ "${CWRAP_OFFLINE:-0}" = 1 ]; then
        retry=0
    fi
    if [ "${retry}" = 1 ]; then
        say "installing Claude Code into ${HOME}/.local/bin (one-time, self-updating)..."
        if timeout 600 bash -c 'set -o pipefail; curl -fsSL https://claude.ai/install.sh | bash' >"${STATE_DIR}/claude-install.log" 2>&1 \
           && [ -x "${HOME}/.local/bin/claude" ]; then
            rm -f "${failed}"
            say "Claude Code installed."
        else
            date > "${failed}"
            say "warning: Claude Code install failed (log: ~/.cwrap/claude-install.log)"
        fi
    fi
fi

# --- done -------------------------------------------------------------------------------------------
{
    echo "version=${INIT_VERSION}"
    echo "date=$(date -Iseconds)"
} > "${MARKER}"

if [ -n "${new_key}" ]; then
    say "a new SSH key was generated for the sandbox. Public key (register it e.g. on GitHub/GitLab):"
    cat "${new_key}" >&2
fi
if [ "${first_run}" = 1 ]; then
    say "sandbox home ready."
fi
exit 0
