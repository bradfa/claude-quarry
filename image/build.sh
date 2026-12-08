#!/usr/bin/env bash
# Build the claude-quarry images with debos, in a fixed order.
#
# Each setting comes from the first of these sources that has a value:
#   1. an environment variable
#   2. image/build.conf (KEY=value lines, see build.conf.example)
#   3. a prompt, only when stdin is a terminal
# A required setting with no value stops the script before debos starts.
#
# Usage: image/build.sh [host] [installer] [guest]
#
# With no target, the script builds the host image, then the installer, then
# the guest image. The installer carries the host image, so the order of these
# two is fixed. The guest image build downloads Claude Code from the Anthropic
# apt repository, so it needs access to downloads.claude.ai.
#
# Each run has one UTC time stamp, and each output file has it in its name,
# for example host-20261125-101500.img. After a successful build, the name
# without the stamp (host.img) is a symlink to the newest file. The installer
# recipe and the tests use these symlinks.

set -euo pipefail

script_dir=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
build_dir=$script_dir/build
conf_file=${BUILD_CONF:-$script_dir/build.conf}
stamp=$(date -u +%Y%m%d-%H%M%S)

# The symlinks of each target. The stamped name puts the stamp before the
# first dot: host.img.zst is a link to host-<stamp>.img.zst.
declare -A artifacts=(
    [host]="host.img host.img.zst host.bmap"
    [installer]="installer.img installer.bmap"
    [guest]="guest.img"
)

die() {
    echo "build.sh: $*" >&2
    exit 1
}

# The file is parsed, not sourced, so a config file cannot run code.
load_config() {
    local file=$1 key value
    [[ -r $file ]] || return 0
    while IFS='=' read -r key value || [[ -n $key ]]; do
        [[ $key =~ ^[[:space:]]*(#|$) ]] && continue
        case $key in
            ADMIN_USER | ADMIN_SSH_KEY_FILE | SUDO_MODE | HOST_NAME | IMAGE_SIZE | INSTALLER_SIZE | MIRROR | KERNEL_CMDLINE_EXTRA) ;;
            CLAUDE_USER | CLAUDE_CODE_CHANNEL | GUEST_NAME | GUEST_IMAGE_SIZE | GUEST_EXTRA_PACKAGES) ;;
            SHIM_REMOVE_SIGNATURE | GUEST_PCI_DEVICES) ;;
            *) die "unknown setting in $file: $key" ;;
        esac
        [[ -n ${!key:-} ]] || printf -v "$key" '%s' "$value"
    done <"$file"
}

prompt_for() {
    local name=$1 text=$2 reply
    [[ -z ${!name:-} ]] || return 0
    [[ -t 0 ]] || die "$name is not set and stdin is not a terminal"
    read -r -p "$text: " reply
    printf -v "$name" '%s' "$reply"
}

load_config "$conf_file"

prompt_for ADMIN_SSH_KEY_FILE "Path to the SSH public key file for the administrator user"

: "${ADMIN_USER:=admin}"
: "${SUDO_MODE:=agent}"
: "${HOST_NAME:=quarry-host}"
: "${IMAGE_SIZE:=34GB}"
: "${INSTALLER_SIZE:=8GB}"
: "${MIRROR:=http://deb.debian.org/debian/}"
: "${KERNEL_CMDLINE_EXTRA:=}"
: "${CLAUDE_USER:=claude}"
: "${CLAUDE_CODE_CHANNEL:=stable}"
: "${GUEST_NAME:=quarry-guest}"
: "${GUEST_IMAGE_SIZE:=32GB}"
: "${GUEST_EXTRA_PACKAGES:=}"
: "${SHIM_REMOVE_SIGNATURE:=none}"
: "${GUEST_PCI_DEVICES:=}"

# The recipe repeats these checks, so a typo fails in seconds and not after
# a debootstrap run.
[[ $ADMIN_USER =~ ^[a-z_][a-z0-9_-]{0,31}$ ]] ||
    die "ADMIN_USER must be a lowercase Linux user name"
[[ $ADMIN_USER != root ]] || die "ADMIN_USER must not be root"
[[ $SUDO_MODE == agent || $SUDO_MODE == nopasswd ]] ||
    die "SUDO_MODE must be agent or nopasswd"
[[ $HOST_NAME =~ ^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$ ]] ||
    die "HOST_NAME is not a valid host name"
[[ $IMAGE_SIZE =~ ^[0-9]+GB$ ]] || die "IMAGE_SIZE must look like 34GB"
[[ $INSTALLER_SIZE =~ ^[0-9]+GB$ ]] || die "INSTALLER_SIZE must look like 8GB"
[[ $SHIM_REMOVE_SIGNATURE == none || $SHIM_REMOVE_SIGNATURE == 2011 || $SHIM_REMOVE_SIGNATURE == 2023 ]] ||
    die "SHIM_REMOVE_SIGNATURE must be none, 2011, or 2023"
[[ $CLAUDE_USER =~ ^[a-z_][a-z0-9_-]{0,31}$ ]] ||
    die "CLAUDE_USER must be a lowercase Linux user name"
[[ $CLAUDE_USER != root ]] || die "CLAUDE_USER must not be root"
[[ $CLAUDE_USER != "$ADMIN_USER" ]] || die "CLAUDE_USER and ADMIN_USER must differ"
[[ $CLAUDE_CODE_CHANNEL == stable || $CLAUDE_CODE_CHANNEL == latest ]] ||
    die "CLAUDE_CODE_CHANNEL must be stable or latest"
[[ $GUEST_NAME =~ ^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$ ]] ||
    die "GUEST_NAME is not a valid host name"
[[ $GUEST_IMAGE_SIZE =~ ^[0-9]+GB$ ]] || die "GUEST_IMAGE_SIZE must look like 32GB"
# PCI addresses as lspci prints them, with or without the domain. quarry-guest
# checks that each device exists and that the guest may have it.
pci_re='[0-9a-f]{4}:[0-9a-f]{2}:[01][0-9a-f]\.[0-7]|[0-9a-f]{2}:[01][0-9a-f]\.[0-7]'
[[ -z $GUEST_PCI_DEVICES || $GUEST_PCI_DEVICES =~ ^($pci_re)( ($pci_re))*$ ]] ||
    die "GUEST_PCI_DEVICES must be PCI addresses, for example 02:00.0, separated by one space"
# Debian package names, separated by one space. A name does not start with a
# hyphen, so it cannot be an option of apt-get.
[[ -z $GUEST_EXTRA_PACKAGES || $GUEST_EXTRA_PACKAGES =~ ^[a-z0-9][a-z0-9.+-]*( [a-z0-9][a-z0-9.+-]*)*$ ]] ||
    die "GUEST_EXTRA_PACKAGES must be Debian package names, separated by one space"
# The recipe puts this value in a YAML file, and debos reads {{ }} as template
# syntax. Kernel options do not need these characters.
case $KERNEL_CMDLINE_EXTRA in
    *[\'\"\\\`\$\{\}]* | *$'\n'*)
        die "KERNEL_CMDLINE_EXTRA has a character that is not allowed: ' \" \\ \` \$ { } or a new line"
        ;;
esac

[[ -r $ADMIN_SSH_KEY_FILE ]] || die "cannot read $ADMIN_SSH_KEY_FILE"
admin_ssh_key=$(<"$ADMIN_SSH_KEY_FILE")
[[ $admin_ssh_key != *$'\n'* ]] ||
    die "$ADMIN_SSH_KEY_FILE must hold exactly one public key"
key_re='^(ssh-ed25519|ssh-rsa|ecdsa-sha2-nistp[0-9]+|sk-ssh-ed25519@openssh\.com|sk-ecdsa-sha2-nistp256@openssh\.com)[[:space:]]+[A-Za-z0-9+/=]+([[:space:]].*)?$'
[[ $admin_ssh_key =~ $key_re ]] ||
    die "$ADMIN_SSH_KEY_FILE does not look like an SSH public key"
# The recipe puts the key inside single quotes in a shell command, and debos
# reads {{ }} as template syntax. The comment must not hold these characters.
case $admin_ssh_key in
    *\'* | *\"* | *\\* | *\`* | *\$* | *\{* | *\}*)
        die "the comment of the key in $ADMIN_SSH_KEY_FILE has a character that is not allowed: ' \" \\ \` \$ { }"
        ;;
esac

command -v debos >/dev/null || die "debos is not installed"

build_host() {
    debos --artifactdir="$build_dir" \
        -t "image_name:host-$stamp" \
        -t "admin_user:$ADMIN_USER" \
        -t "admin_ssh_key:$admin_ssh_key" \
        -t "sudo_mode:$SUDO_MODE" \
        -t "host_name:$HOST_NAME" \
        -t "guest_name:$GUEST_NAME" \
        -t "guest_pci_devices:$GUEST_PCI_DEVICES" \
        -t "image_size:$IMAGE_SIZE" \
        -t "mirror:$MIRROR" \
        -t "kernel_cmdline_extra:$KERNEL_CMDLINE_EXTRA" \
        -t "shim_remove_signature:$SHIM_REMOVE_SIGNATURE" \
        "$script_dir/host.yaml"
}

# By default, debos keeps the root file system tree in the RAM of its build
# machine (2 GB). The compressed host image does not fit there, and the kernel
# kills the copy. --scratchsize puts the tree on disk. The tree always fits in
# the installer image, so INSTALLER_SIZE is a safe size.
build_installer() {
    debos --artifactdir="$build_dir" \
        --scratchsize="$INSTALLER_SIZE" \
        -t "image_name:installer-$stamp" \
        -t "installer_size:$INSTALLER_SIZE" \
        -t "mirror:$MIRROR" \
        -t "kernel_cmdline_extra:$KERNEL_CMDLINE_EXTRA" \
        -t "shim_remove_signature:$SHIM_REMOVE_SIGNATURE" \
        "$script_dir/installer.yaml"
}

# The guest tree also does not fit in that RAM: the kernel kills the package
# install. The tree always fits in the guest image, so GUEST_IMAGE_SIZE is a
# safe size.
build_guest() {
    debos --artifactdir="$build_dir" \
        --scratchsize="$GUEST_IMAGE_SIZE" \
        -t "image_name:guest-$stamp" \
        -t "admin_user:$ADMIN_USER" \
        -t "claude_user:$CLAUDE_USER" \
        -t "admin_ssh_key:$admin_ssh_key" \
        -t "sudo_mode:$SUDO_MODE" \
        -t "guest_name:$GUEST_NAME" \
        -t "guest_image_size:$GUEST_IMAGE_SIZE" \
        -t "guest_extra_packages:$GUEST_EXTRA_PACKAGES" \
        -t "claude_code_channel:$CLAUDE_CODE_CHANNEL" \
        -t "mirror:$MIRROR" \
        -t "kernel_cmdline_extra:$KERNEL_CMDLINE_EXTRA" \
        "$script_dir/guest.yaml"
}

mkdir -p "$build_dir"

# Two runs that start in the same second get the same stamp. The second run
# would then write over the files of the first, or remove them if it fails.
! compgen -G "$build_dir/*-$stamp.*" >/dev/null ||
    die "files with the stamp $stamp exist already. Wait one second, and run the script again"

if (($# == 0)); then
    set -- host installer guest
fi

# ln -f would delete a regular file with the name of a symlink, for example
# an image from a build before the time stamps. Check before a long build.
for target in "$@"; do
    [[ -v artifacts[$target] ]] || die "unknown target: $target"
    read -ra files <<<"${artifacts[$target]}"
    for file in "${files[@]}"; do
        [[ ! -e $build_dir/$file || -L $build_dir/$file ]] ||
            die "$build_dir/$file is not a symlink. Move or remove it, because the build makes a symlink with this name"
    done
done

# A failed or interrupted build leaves a partial image. Remove it, so that only
# complete builds have a stamped name. Without the INT and TERM traps, bash
# dies from the signal and does not run the EXIT trap.
building=
remove_partial() {
    [[ -n $building ]] || return 0
    rm -fv -- "$build_dir/$building-$stamp".*
    echo "build.sh: the $building build did not finish" >&2
}
trap remove_partial EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

for target in "$@"; do
    building=$target
    "build_$target"
    building=
    read -ra files <<<"${artifacts[$target]}"
    for file in "${files[@]}"; do
        ln -sfnv -- "${file/./-$stamp.}" "$build_dir/$file"
    done
done

echo "build.sh: the build stamp is $stamp"
