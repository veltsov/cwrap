#!/bin/bash
# cwrap user installation: checks the host packages cwrap needs (and offers to install missing ones),
# puts `cwrap` on your PATH, adds Claude, VS Code and Firefox to your application menu and runs
# `cwrap init`.
#
# On a computer that has the share mounted (nothing is copied; updates of the share reach you):
#   /path/to/share/claude-wrap/install.sh [options]
#
# On a laptop (a local copy, kept up to date with `cwrap self-update`):
#   /path/to/share/claude-wrap/install.sh --local [DEST]                    (share mounted)
#   rsync SERVER:/path/to/share/claude-wrap/install.sh /tmp/ &&
#     bash /tmp/install.sh --local --from SERVER:/path/to/share/claude-wrap  (share on a server)
#   DEST defaults to ~/.local/opt/claude-wrap. Only the current app versions are copied (~2 GB).
#
# Options:
#   --install-packages   install missing packages without asking (aptdcon still asks to confirm)
#   --no-packages        only report missing packages, never install
#   --no-menu            no application menu entries (later: cwrap menu install)
#   --cwrap-base DIR     where cwrap keeps the sandboxes (homes, /tmp, state) instead of the automatic
#                        choice (~/cwrap, or a local disk when your home is on NFS); in cwrap.ini
#   --default-home DIR   the sandbox home of the default profile, e.g. an existing sandbox home;
#                        in ~/.config/cwrap/profiles/default.ini
#   --clipboard MODE     clipboard between the sandbox and your desktop: both (default), to-sandbox,
#                        from-sandbox or off; in cwrap.ini
#   (all three can be changed later: cwrap [--profile NAME] config set SECTION.KEY VALUE)
#
# Packages are installed with aptdcon (aptdaemon) or pkcon (PackageKit). On Aalto workstations and
# laptops these work without root for the computer's primary user; everyone else asks IT.
#
# Test hooks: CWRAP_INSTALL_DRY_RUN=1 prints the package install command instead of running it;
# CWRAP_TEST_MISSING="cmd ..." pretends those commands are not installed.

set -euo pipefail

here="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"

pkg_mode=ask
menu=yes
local_mode=no
from=""
dest=""
pass=()
cwrap_base=""
default_home=""
clipboard=""
absdir() { case "$1" in /*) printf '%s' "$1" ;; *) printf '%s/%s' "$PWD" "$1" ;; esac; }
while [ $# -gt 0 ]; do
    case "$1" in
        --install-packages) pkg_mode=yes; pass+=("$1") ;;
        --no-packages) pkg_mode=no; pass+=("$1") ;;
        --no-menu) menu=no; pass+=("$1") ;;
        --local) local_mode=yes
                 if [ $# -gt 1 ] && [ "${2#-}" = "$2" ]; then dest="$2"; shift; fi ;;
        --from) [ $# -gt 1 ] || { echo "--from needs a source" >&2; exit 2; }
                from="$2"; shift ;;
        --cwrap-base|--default-home|--clipboard)
                [ $# -gt 1 ] && [ -n "$2" ] || { echo "$1 needs a value" >&2; exit 2; }
                case "$1" in
                    --cwrap-base) cwrap_base="$(absdir "$2")"; pass+=("$1" "${cwrap_base}") ;;
                    --default-home) default_home="$(absdir "$2")"; pass+=("$1" "${default_home}") ;;
                    --clipboard)
                        case "$2" in both|to-sandbox|from-sandbox|off) ;;
                            *) echo "--clipboard: both, to-sandbox, from-sandbox or off" >&2; exit 2 ;;
                        esac
                        clipboard="$2"; pass+=("$1" "$2") ;;
                esac
                shift ;;
        -h|--help) sed -n '2,31p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; exit 0 ;;
        *) echo "unknown option: $1 (see --help)" >&2; exit 2 ;;
    esac
    shift
done
[ -t 0 ] || [ "${pkg_mode}" != ask ] || pkg_mode=no   # no terminal: report only

if ! command -v python3 >/dev/null 2>&1; then
    echo "cwrap needs python3 (it is normally preinstalled on Ubuntu)." >&2
    exit 1
fi

# --- host packages -----------------------------------------------------------------------------------

have() {  # have COMMAND
    case " ${CWRAP_TEST_MISSING:-} " in *" $1 "*) return 1 ;; esac
    command -v "$1" >/dev/null 2>&1 || [ -x "/usr/bin/$1" ] || [ -x "/usr/sbin/$1" ]
}
pyhas() {  # pyhas NAME PYTHON-CODE: the host python3 can run the code
    case " ${CWRAP_TEST_MISSING:-} " in *" $1 "*) return 1 ;; esac
    python3 -c "$2" >/dev/null 2>&1
}

required=()      # "package:reason"
recommended=()
check_packages() {
    required=(); recommended=()
    have bwrap        || required+=("bubblewrap:runs the sandbox")
    have Xvfb         || required+=("xvfb:the sandbox's own display (GUI apps)")
    have dbus-daemon  || required+=("dbus:the sandbox's own session bus")
    have xauth        || required+=("xauth:access control of the sandbox display")
    have gnome-keyring-daemon || required+=("gnome-keyring:the sandbox keyring (Claude Desktop's sign-in)")
    have secret-tool  || required+=("libsecret-tools:keeps the sandbox keyring password in your keyring")
    pyhas python3-gi 'import gi; gi.require_version("Gtk", "3.0"); from gi.repository import Gtk' ||
        required+=("python3-gi:xpra (sandbox windows on your desktop) and cwrap's dialogs" "gir1.2-gtk-3.0:GTK for xpra and cwrap's dialogs")
    pyhas python3-gi-cairo 'import gi; gi.require_foreign("cairo")' ||
        required+=("python3-gi-cairo:drawing in xpra's windows")
    pyhas python3-cairo 'import cairo' || required+=("python3-cairo:drawing in xpra's windows")
    pyhas python3-pil 'import PIL' || required+=("python3-pil:images in xpra")
    if [ "${local_mode}" = yes ]; then
        have rsync    || required+=("rsync:copies the installation and updates it (cwrap self-update)")
    else
        have rsync    || recommended+=("rsync:cwrap self-update (laptop copies)")
    fi
    have bindfs       || recommended+=("bindfs:add directories to running sandboxes (cwrap wrkbind)")
    have xclip        || recommended+=("xclip:cwrap browser --clipboard (open a copied link in the sandbox)")
    have curl         || recommended+=("curl:Claude Code installs itself into each sandbox home with it")
}
names() { local e; for e in "$@"; do printf '%s ' "${e%%:*}"; done; }
describe() { local e; for e in "$@"; do printf '    %-18s %s\n' "${e%%:*}" "${e#*:}"; done; }

install_packages() {  # install_packages PKG...
    local cmd=()
    if have aptdcon; then
        cmd=(aptdcon --install "$*")          # aptdcon wants one quoted, space-separated list
    elif have pkcon; then
        cmd=(pkcon install "$@")
    else
        echo "Neither aptdcon nor pkcon is available. Ask IT to install: $*" >&2
        echo "(or, with admin rights:  sudo apt install $*)" >&2
        return 1
    fi
    echo "+ ${cmd[*]}"
    if [ "${CWRAP_INSTALL_DRY_RUN:-0}" = 1 ]; then
        return 0
    fi
    "${cmd[@]}"
}

check_packages
if [ ${#required[@]} -gt 0 ] || [ ${#recommended[@]} -gt 0 ]; then
    if [ ${#required[@]} -gt 0 ]; then
        echo "Missing packages that cwrap needs:"
        describe "${required[@]}"
    fi
    if [ ${#recommended[@]} -gt 0 ]; then
        echo "Missing recommended packages:"
        describe "${recommended[@]}"
    fi
    want=()
    case "${pkg_mode}" in
        yes) want=("${required[@]}" "${recommended[@]}") ;;
        ask)
            read -r -p "Install them now (as the computer's primary user; you may be asked for your password)? [Y/n] " ans
            case "${ans:-y}" in y|Y|yes) want=("${required[@]}" "${recommended[@]}") ;; esac
            ;;
    esac
    if [ ${#want[@]} -gt 0 ]; then
        # shellcheck disable=SC2046
        install_packages $(names "${want[@]}") || echo "warning: package installation did not succeed" >&2
        check_packages
    fi
    if [ ${#required[@]} -gt 0 ]; then
        echo
        echo "Still missing: $(names "${required[@]}")"
        echo "If you are not this computer's primary user, ask IT to install them."
    fi
    echo
fi

# --- local copy (laptop) -----------------------------------------------------------------------------

if [ "${local_mode}" = yes ]; then
    src="${from:-${here}}"
    if [ -z "${from}" ] && [ ! -x "${here}/bin/cwrap" ]; then
        echo "This install.sh is not inside an installation: give its location with --from SERVER:/path/to/claude-wrap" >&2
        exit 2
    fi
    if [ ${#required[@]} -gt 0 ]; then
        echo "Install the missing packages first, then run this again." >&2
        exit 1
    fi
    dest="${dest:-${HOME}/.local/opt/claude-wrap}"
    mkdir -p "${dest}"
    dest="$(cd "${dest}" && pwd)"
    if [ "${src#*:}" = "${src}" ] && [ "$(readlink -f "${src}")" = "${dest}" ]; then
        echo "${dest} is the source itself" >&2
        exit 2
    fi
    if [ -d "${dest}/.git" ]; then
        echo "${dest} is a git checkout; choose another directory for the local copy" >&2
        exit 2
    fi
    if [ -n "$(ls -A "${dest}")" ] && [ ! -x "${dest}/bin/cwrap" ]; then
        echo "${dest} is not empty and holds no cwrap installation; choose another directory" >&2
        exit 2
    fi
    echo "Copying cwrap from ${src} to ${dest} ..."
    # keep the excludes in sync with RSYNC_CODE_EXCLUDES in bin/cwrap
    rsync -a --delete --exclude=/apps/ --exclude=/.git/ --exclude=/.cwrap-install.json \
        --exclude=/spike/ --exclude=__pycache__/ --exclude='*.pyc' "${src%/}/" "${dest}/"
    "${dest}/bin/cwrap" self-update --apps-only --from "${src}"
    echo
    exec "${dest}/install.sh" ${pass[@]+"${pass[@]}"}
fi

# --- user namespaces (Ubuntu 24.04: AppArmor may forbid them for bwrap) ----------------------------------

# checked through cwrap itself: on Ubuntu 24.04 its AppArmor profile (if installed) attaches to the
# cwrap script, and bwrap inherits it from there
if [ ${#required[@]} -eq 0 ] && ! "${here}/bin/cwrap" _userns 2>/dev/null; then
    echo "bwrap cannot create a user namespace on this computer."
    if [ "$(cat /proc/sys/kernel/apparmor_restrict_unprivileged_userns 2>/dev/null || echo 0)" = 1 ]; then
        echo "Ubuntu's AppArmor restricts unprivileged user namespaces. An administrator installs"
        echo "cwrap's profile, which allows them for cwrap only (adjust its path to $(readlink -f "${here}/bin/cwrap")):"
        echo "  sudo cp ${here}/config/apparmor/cwrap /etc/apparmor.d/cwrap"
        echo "  sudo apparmor_parser -r /etc/apparmor.d/cwrap"
        echo "See docs/ADMIN.md, \"Ubuntu 24.04\"."
    fi
    required+=("(user namespaces):see above")
fi

# --- launcher on PATH ----------------------------------------------------------------------------------

launcher="${here}/bin/cwrap"
on_path() {  # is directory $1 on PATH? (compared after resolving symlinks)
    local want entry dirs
    want="$(readlink -f "$1" 2>/dev/null || echo "$1")"
    IFS=: read -r -a dirs <<< "${PATH}"
    for entry in "${dirs[@]}"; do
        [ -n "${entry}" ] || continue
        [ "$(readlink -f "${entry}" 2>/dev/null || echo "${entry}")" = "${want}" ] && return 0
    done
    return 1
}
bindir="${HOME}/.local/bin"
if ! on_path "${bindir}" && on_path "${HOME}/bin"; then
    bindir="${HOME}/bin"
fi
mkdir -p "${bindir}"
if [ -e "${bindir}/cwrap" ] && [ "$(readlink -f "${bindir}/cwrap")" != "$(readlink -f "${launcher}")" ]; then
    echo "${bindir}/cwrap exists and points elsewhere; moving it to ${bindir}/cwrap.old" >&2
    mv "${bindir}/cwrap" "${bindir}/cwrap.old"
fi
ln -sfn "${launcher}" "${bindir}/cwrap"
echo "installed: ${bindir}/cwrap -> ${launcher}"
if ! on_path "${bindir}"; then
    echo
    echo "NOTE: ${bindir} is not on your PATH (neither is ~/bin). Add this line to ~/.bashrc (or ~/.zshrc):"
    echo "    export PATH=\"\$HOME/.local/bin:\$PATH\""
    echo "and open a new terminal."
fi

# --- settings given on the command line ------------------------------------------------------------------

[ -z "${cwrap_base}" ] || "${launcher}" config set sandbox.base "${cwrap_base}"
[ -z "${clipboard}" ] || "${launcher}" config set gui.clipboard "${clipboard}"
[ -z "${default_home}" ] || "${launcher}" --profile default config set sandbox.home "${default_home}"

if [ ${#required[@]} -gt 0 ]; then
    echo
    echo "cwrap is on your PATH, but cannot run until the missing pieces above are in place."
    echo "Then run:   cwrap init && cwrap menu install && cwrap doctor"
    exit 1
fi

echo
"${launcher}" init
if [ "${menu}" = yes ]; then
    "${launcher}" menu install
fi
echo
echo "Done. Try:   cwrap doctor      then:   cwrap desktop   (or Claude in your application menu)"
if [ -f "${here}/.cwrap-install.json" ]; then
    echo "Update this copy later with:   cwrap self-update"
fi
