#!/usr/bin/env bash
# Copy the newest guest image to the host, as a new base image of the guest.
#
# Usage: image/copy-guest.sh [SSH_HOST]
#
# SSH_HOST is the SSH name of the host. The default is quarry-host, the name
# in the SSH setup of README.md. The script only copies. The guest keeps its
# base image until you run "quarry-guest create" or "quarry-guest reset" on
# the host. At the end, the script prints these commands.

set -euo pipefail

script_dir=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
link=$script_dir/build/guest.img
images_dir=/var/lib/libvirt/images

die() {
    echo "copy-guest.sh: $*" >&2
    exit 1
}

(($# <= 1)) || die "usage: copy-guest.sh [SSH_HOST]"
ssh_host=${1:-quarry-host}
[[ -n $ssh_host && $ssh_host != -* ]] || die "SSH_HOST is not a valid name: $ssh_host"

# rsync skips a symlink and still ends with exit status 0. Copy the stamped
# file, so the host also gets the name with the time stamp of the build.
[[ -L $link ]] || die "$link is not a symlink. Build the guest image first (image/build.sh guest)"
image=$(readlink -f -- "$link")
[[ -f $image ]] || die "$link points to a missing file"
target=$images_dir/${image##*/}

# With --ignore-existing, rsync skips a file that exists, prints nothing, and
# ends with exit status 0. Check first, so the user sees what happened. ssh
# gives 255 when it cannot connect, and test gives 1 when the file is missing.
status=0
ssh "$ssh_host" test -e "$target" || status=$?
case $status in
    0)
        echo "$ssh_host:$target exists. Nothing to copy."
        ;;
    1)
        # The image is a sparse file. -S writes the empty blocks as holes on
        # the host, and -z makes them small on the wire. --ignore-existing
        # protects a base image that a guest uses. Do not add --partial: a cut
        # transfer would then leave a short file with the final name, and the
        # next run would skip it.
        rsync -zS --compress-choice=zstd --info=progress2 --ignore-existing \
            --chmod=F0444 --rsync-path='sudo rsync' \
            "$image" "$ssh_host:$images_dir/" ||
            die "the copy failed. Remove the file .${image##*/}.* in $images_dir on $ssh_host, if it exists, and run the script again"
        echo "Copied $image to $ssh_host:$target"
        ;;
    *)
        die "cannot check $target on $ssh_host (exit status $status)"
        ;;
esac

cat <<EOF

On a new host, create and start the guest (ssh $ssh_host):

    sudo quarry-guest create --base $target
    sudo quarry-guest start

To replace the base image of a guest, see "Replace the guest image" in
README.md:

    sudo quarry-guest stop
    sudo quarry-guest reset --base $target
    sudo quarry-guest start
EOF
