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
#                        choice (~/cwrap, or a local disk when your home is on NFS). Either way it
#                        is written to cwrap.ini, unless the group config sets it
#   --default-home DIR   the sandbox home of the default profile, e.g. an existing sandbox home;
#                        in ~/.config/cwrap/profiles/default.ini
#   --clipboard MODE     clipboard between the sandbox and your desktop: both (default), to-sandbox,
#                        from-sandbox or off; in cwrap.ini
#   (all three can be changed later: cwrap [--profile NAME] config set SECTION.KEY VALUE)
#
# Packages are installed with aptdcon (aptdaemon) or pkcon (PackageKit). Where the system policy
# allows it (as on many managed workstations), these work without root for the primary user; others
# ask IT. Package names are Debian/Ubuntu's, or Fedora/RHEL's where /etc/os-release says so.
#
# Test hooks: CWRAP_INSTALL_DRY_RUN=1 prints the package install command instead of running it;
# CWRAP_TEST_MISSING="cmd ..." pretends those commands are not installed; CWRAP_TEST_OS_RELEASE=FILE
# reads FILE instead of /etc/os-release (cwrap too); CWRAP_INSTALL_CHECK_ONLY=1 only lists the
# missing packages.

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
        -h|--help) awk 'NR > 1 && !/^#/ { exit } NR > 1' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; exit 0 ;;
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

os_release="${CWRAP_TEST_OS_RELEASE:-/etc/os-release}"
os_field() { sed -n "s/^$1=//p" "${os_release}" 2>/dev/null | tr -d "\"'" | head -n 1; }
rpm_names=no     # Fedora, RHEL and its clones name the packages differently
if grep -qsE '^(ID|ID_LIKE)=.*(rhel|fedora|centos)' "${os_release}"; then rpm_names=yes; fi
pkg() {  # pkg DEBIAN-NAME: the package name on this distribution
    if [ "${rpm_names}" = yes ]; then
        case "$1" in
            libsecret-tools) echo libsecret ;;
            python3-gi) echo python3-gobject ;;
            gir1.2-gtk-3.0) echo gtk3 ;;
            *) echo "$1" ;;
        esac
    else
        echo "$1"
    fi
}
podman_version() {  # the installed podman's version, else the one this release ships (empty: recent)
    if have podman; then podman --version 2>/dev/null | awk '{print $NF}'; return; fi
    local vid
    vid="$(os_field VERSION_ID)"
    case "$(os_field ID):$(os_field UBUNTU_CODENAME)" in
        ubuntu:*) case "${vid}" in 1[0-9].*|2[0-2].*) echo 3.4.4 ;; 23.*) echo 4.3.1 ;; esac ;;
        debian:*) case "${vid}" in 11) echo 3.0.1 ;; 12) echo 4.3.1 ;; esac ;;
        *:focal|*:jammy) echo 3.4.4 ;;          # Ubuntu derivatives (Mint, ...)
    esac
}
podman_new() {  # podman 4.4 or newer (pasta); Ubuntu 22.04 has 3.4 (and no passt package)
    local v
    v="$(podman_version)"
    [ -z "$v" ] || [ "$(printf '%s\n4.4\n' "$v" | sort -V | head -1)" = 4.4 ]
}

required=()      # "package:reason"
recommended=()
need() { required+=("$(pkg "$1"):$2"); }
want() { recommended+=("$(pkg "$1"):$2"); }
check_packages() {
    required=(); recommended=()
    have podman   || need podman "runs the sandboxes (rootless containers)"
    if ! have pasta && ! have slirp4netns; then
        if ! podman_new; then
            need slirp4netns "the sandboxes' isolated network (podman $(podman_version), older than 4.4)"
        else
            need passt "the sandboxes' isolated network (pasta)"
        fi
    fi
    have catatonit || [ -x /usr/libexec/podman/catatonit ] || [ -x /usr/libexec/catatonit/catatonit ] ||
        want catatonit "reaps exited processes in the sandboxes (podman --init)"
    # podman's own storage: on an NFS home it must move to a local disk, maybe with fuse-overlayfs
    storage_plan="$("${here}/bin/cwrap" _storage plan 2>/dev/null || true)"
    case "${storage_plan}" in
        *fuse=yes*) have fuse-overlayfs ||
            need fuse-overlayfs "podman's storage on the local disk (podman before 4, or a kernel that refuses overlay mounts of normal users)" ;;
    esac
    # the apps come as squashfs images; with [apps] prefer = dir only where the install has no
    # unpacked versions (cwrap admin fetch --format both)
    if ! have squashfuse_ll && ! have squashfuse; then
        if [ "$("${here}/bin/cwrap" _apps prefer 2>/dev/null)" = dir ]; then
            want squashfuse "mounts the apps when the install has them only as squashfs images"
        else
            need squashfuse "mounts the apps (squashfs images on the share: Claude Desktop, VS Code, Firefox, GUI)"
        fi
    fi
    have dbus-daemon  || need dbus "the sandbox's own session bus"
    have gnome-keyring-daemon || need gnome-keyring "the sandbox keyring (Claude Desktop's sign-in)"
    have secret-tool  || need libsecret-tools "keeps the sandbox keyring password in your keyring"
    if ! pyhas python3-gi 'import gi; gi.require_version("Gtk", "3.0"); from gi.repository import Gtk'; then
        need python3-gi "cwrap's dialogs (quitting the sandbox)"
        need gir1.2-gtk-3.0 "GTK for cwrap's dialogs"
    fi
    if [ "${local_mode}" = yes ]; then
        have rsync    || need rsync "copies the installation and updates it (cwrap self-update)"
    else
        have rsync    || want rsync "cwrap self-update (laptop copies)"
    fi
    have xclip        || want xclip "cwrap browser --clipboard (open a copied link in the sandbox)"
    have curl         || want curl "Claude Code installs itself into each sandbox home with it"
    # one entry per package
    local seen=" " e out=()
    for e in ${required[@]+"${required[@]}"}; do
        case "${seen}" in *" ${e%%:*} "*) ;; *) seen="${seen}${e%%:*} "; out+=("$e") ;; esac
    done
    required=(${out[@]+"${out[@]}"})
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
        if [ "${rpm_names}" = yes ]; then
            echo "(or, with admin rights:  sudo dnf install $*)" >&2
        else
            echo "(or, with admin rights:  sudo apt install $*)" >&2
        fi
        return 1
    fi
    echo "+ ${cmd[*]}"
    if [ "${CWRAP_INSTALL_DRY_RUN:-0}" = 1 ]; then
        return 0
    fi
    "${cmd[@]}"
}

check_packages
if [ "${CWRAP_INSTALL_CHECK_ONLY:-0}" = 1 ]; then     # test hook: the package check only
    echo "required: $(names ${required[@]+"${required[@]}"})"
    echo "recommended: $(names ${recommended[@]+"${recommended[@]}"})"
    exit 0
fi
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
        --exclude=__pycache__/ --exclude='*.pyc' "${src%/}/" "${dest}/"
    "${dest}/bin/cwrap" self-update --apps-only --from "${src}"
    echo
    exec "${dest}/install.sh" ${pass[@]+"${pass[@]}"}
fi

# --- podman's storage -----------------------------------------------------------------------------------

# podman keeps its storage in the home by default. On a network filesystem that does not work: the
# storage moves to a local disk ([sandbox] local_candidates) through ~/.config/containers/storage.conf.
# An existing storage.conf of the user's is never changed.
storage_value() { printf '%s\n' "${storage_plan}" | sed -n "s/^$1=//p"; }
case "$(storage_value state)" in
    create)
        echo "$(storage_value message)."
        if [ ${#required[@]} -eq 0 ] && "${here}/bin/cwrap" _storage write; then
            :
        else
            echo "podman's storage could not be moved yet (see above); run this again when the packages are in place."
            required+=("(podman storage):see above")
        fi ;;
    conf-nfs|no-local)
        echo "$(storage_value message)."
        echo "See docs/ADMIN.md, \"Homes on NFS\"."
        required+=("(podman storage):see above") ;;
esac

# --- user namespaces ------------------------------------------------------------------------------------

# `podman unshare` (Ubuntu's own podman AppArmor profile allows it)
if [ ${#required[@]} -eq 0 ] && ! "${here}/bin/cwrap" _userns 2>/dev/null; then
    echo "podman cannot create its user namespace on this computer (podman unshare true failed)."
    echo "See: cwrap doctor, and docs/ADMIN.md."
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

if [ -n "${cwrap_base}" ]; then
    "${launcher}" config set sandbox.base "${cwrap_base}"
else
    # the automatic choice is written down, so the sandboxes stay where they are even when the
    # choice would change later (a local candidate disk missing for a while, a new group default)
    base="$("${launcher}" _base 2>/dev/null)"
    case "${base}" in
        "auto "?*) "${launcher}" config set sandbox.base "${base#auto }" &&
                   echo "sandbox base: ${base#auto } (in cwrap.ini; change with: cwrap config set sandbox.base DIR)" ;;
    esac
fi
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
