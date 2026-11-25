# claude-quarry

claude-quarry lets Claude Code work alone on embedded Linux and Yocto jobs that
need real hardware, and it keeps that work away from your own computer. It is a
set of design documents, image recipes, and short deploy steps to set up a
dedicated host PC. On that host, Claude Code runs inside a disposable KVM
virtual machine. The virtual machine owns a USB controller and an Ethernet card,
so Claude can reach serial adapters, SD card muxes, and boards on a bench.

You set a goal with Claude, and then Claude works alone, usually outside working
hours. Later, you review the result with Claude and approve it or ask for
changes.

## The problem

A Yocto build is only part of the job when you work on a board. Claude must also
flash an SD card, watch a serial console, power-cycle the board, and boot it
over the network with DHCP, TFTP, and NFS. That needs real devices and root
access on the machine that has them.

Claude Code can run many commands without asking you each time (auto mode).
That is useful for a long unattended job. It is also a risk on your daily
computer, which holds your files, your SSH keys, and your credentials. A bad
command, or a prompt injection in a fetched source file or in board console
output, must not reach any of these.

## How it works

1. A dedicated host PC runs Debian 13. The USB installer in this project writes
   a fixed host baseline to its disk.
2. Claude Code runs in a KVM virtual machine on that host. A container did not
   fit, because it cannot hold a physical Ethernet card and it handles device
   hot-plug badly.
3. The virtual machine owns a PCIe USB controller and a PCIe Ethernet card (PCI
   passthrough). USB hot-plug works like on a normal machine, and the guest runs
   the DHCP, TFTP, and NFS servers for a board.
4. The system of the guest is a disposable overlay on a read-only base image. If
   Claude breaks it, you delete the overlay. The work and the Claude login stay
   on a separate data disk.
5. The host sets the limits that Claude cannot change. A firewall stops the guest
   from reaching your LAN, your Tailscale network, and the host. A timer
   suspends the guest at a set time.

## What you need

| Item | Requirement |
| --- | --- |
| Host PC | A UEFI PC with CPU virtualization and an IOMMU (Intel VT-x and VT-d, or the AMD equivalents). Use a dedicated PC |
| Memory | The guest has a fixed amount of RAM. The design starts with 10 GiB and 6 vCPUs, and leaves the rest for the host |
| Disk | Room for the virtual machine disks. A Yocto build tree needs tens of GB, and sometimes over 100 GB. An SSD is much faster than a spinning disk |
| Host network | A wired connection to your LAN, for the host and for internet access |
| Board network | A PCIe Ethernet card in its own IOMMU group. Cable it to the board or to a dedicated switch, never to your LAN |
| USB for the guest | A PCIe USB xHCI card in its own IOMMU group, for the USB-UART adapters, the SD card mux, and the USB product |
| Software | Debian 13 on the host |
| Claude Code | A Claude Code login. The design assumes a Teams plan |
| Build machine | A machine with `debos`, `bmaptool`, `zstd`, and `rsync`, to build and copy the images. This can be your daily computer |
| Image tests | `qemu-system-x86`, the `ovmf` package, and access to `/dev/kvm` |

Check the IOMMU groups before you buy cards. `doc/design/passthrough.md` has the
requirements. The groups are in `/sys/kernel/iommu_groups/` on any Linux host.

## Warning

The host installer erases the whole target disk. Check the disk name twice
before you run it.

## Risks you accept

- The virtual machine protects the host. It does not protect what is inside the
  guest. The guest has open internet access, because bitbake fetches from many
  hosts. A prompt injection could send your Claude login token or the workspace
  data to the internet. If this is not acceptable, do not use this project, or
  add a proxy with a domain list.
- It needs a dedicated PC, two PCIe cards, and a wired network. It is more work
  to set up than a container.
- The design is for one user. It assumes a company Teams plan, and that
  unattended use is allowed under it. Check this for your account.
- Overnight runs use the same weekly quota as your daytime work.

## Status

This project is in an early stage.

| Part | State |
| --- | --- |
| Design documents | Written. Each unverified claim is in `doc/assumptions.md` |
| Host baseline image | Builds. It passes the virtual machine tests in `test/` |
| USB installer | Builds. It writes the host image in the virtual machine tests in `test/` |
| Guest image | Builds. It passes the virtual machine tests in `test/`. The checks that need a Claude login are still open (`test/manual/real-guest.md`) |
| Guest start, network, firewall | Written. They pass the virtual machine tests in `test/` |
| Passthrough, time limit | Design only. Nothing is tested |

The rollout has eight stages. Each stage must pass its tests before the next one
starts. Stages 0 to 4 need no passthrough cards.

0. Host baseline: images, virtual machine tests, real install, first boot.
1. Host preparation: libvirt and QEMU packages, and the firewall table.
2. A test VM from the Debian cloud image: KVM speed, NAT, suspend and resume.
3. The own guest image from debos.
4. Claude Code: install, log in, and run a small task in auto mode.
5. Passthrough: add the cards one at a time, and run start and stop cycles.
6. Hardware tests: replug an adapter, test the SD mux, boot a real board.
7. Unattended runs: add the host timers, and start with short runs.

## Design documents

Each document describes the intended implementation of one topic. If the real
implementation differs, we change the document.

| Document | Topic |
| --- | --- |
| `doc/design/host-baseline.md` | The host image: disk layout, boot, Secure Boot, network, access |
| `doc/design/installer.md` | The USB installer and its safety rules |
| `doc/design/passthrough.md` | IOMMU, VFIO, the two cards, and reset behavior |
| `doc/design/guest-storage.md` | Base image, overlay, data disk, snapshots, recovery |
| `doc/design/network.md` | Network layout, host firewall, Tailscale |
| `doc/design/run-control.md` | Suspend timer, time limit, quota, auto mode stalls |
| `doc/design/claude-code.md` | Claude Code install, login, permissions, provisioning |
| `doc/design/guest-access.md` | Guest accounts, SSH login, and root work without `sudo` |
| `doc/design/hil-services.md` | USB devices, network boot, SD mux, labgrid, safety rules |
| `doc/assumptions.md` | Claims and questions that nobody has verified yet |

## Try it today

### Build the images

The images have no SSH key in them. You give the key to the build script. The
administrator user is `admin`.

```
cp image/build.conf.example image/build.conf
```

Edit `image/build.conf`. Set `ADMIN_SSH_KEY_FILE`. Each setting has a comment.
The script also asks for the key file if you leave it out, and it stops with an
error if a value is missing. Then run:

```
image/build.sh
```

The script builds the host image, the USB installer, and the guest image. It
writes `host.img`, `host.img.zst`, and `host.bmap` for the host image,
`installer.img` and `installer.bmap` for the installer, and `guest.img` for the
guest, all in `image/build/`. Each run puts one UTC time stamp in the file
names, for example `guest-20261125-101500.img`. After a successful build, the
name without the stamp is a symlink to the newest file, and the script prints
the stamp. Older builds stay. They use much disk space, so remove the ones
that you do not need. To build one image, name it, for example
`image/build.sh host` or `image/build.sh guest`. The guest build downloads
Claude Code from `downloads.claude.ai`. The root account is locked, and password
login is off, so the SSH key is the only way in. The guest has a second user for
Claude, without sudo (`CLAUDE_USER`, see `image/build.conf.example`).

The images use the Secure Boot of Debian: the signed Debian shim starts
`systemd-boot`. Some older firmware rejects the shim, because it has two
Microsoft signatures. Then the installer shows a red "Secure Boot Violation:
Invalid signature detected" box. In that case, set `SHIM_REMOVE_SIGNATURE` in
`image/build.conf`. The setting removes one of the signatures in the installer
and in the host image, and the host image removes it again after each package
update. See `image/build.conf.example` and `doc/design/host-baseline.md`.

### Set up SSH on your daily machine

Add this to `~/.ssh/config`. The names are the defaults of `HOST_NAME` and
`GUEST_NAME`. The user `admin` is the default of `ADMIN_USER`.

```
Host quarry-host
    HostName quarry-host.local
    User admin
    ForwardAgent yes

Host quarry-guest
    User claude
    ForwardAgent no
    ProxyJump quarry-host

Host quarry-guest-admin
    HostName quarry-guest
    User admin
    ForwardAgent yes
    ProxyJump quarry-host
```

Your LAN does not know the name of the guest. `ProxyJump` makes the host open
the connection, and the host knows the name. `ForwardAgent yes` lets `sudo` ask
your SSH agent, so the agent must hold the key of `ADMIN_USER` (`ssh-add -l`
shows it).

### Deploy to a real host

The checks for each step are in `test/manual/real-host.md` and
`test/manual/real-guest.md`.

1. Build the images (see above).
2. On the build machine, find the USB stick with `lsblk`, and write the
   installer to it:

   ```
   sudo bmaptool copy image/build/installer.img /dev/sdX
   ```

3. Boot the host PC from the stick, with a monitor and a keyboard. Run `lsblk`
   to find the target disk, and then run `quarry-install /dev/<disk>`. The
   installer erases that disk. When it ends with `Done.`, run `poweroff` and
   remove the stick.
4. Switch the host on. Log in from your daily machine:

   ```
   ssh quarry-host
   ```
5. Copy the guest image to the host. The base image must stay in a place that
   QEMU can read, and it must never change while a guest uses it. The image is
   a sparse file. `scp` sends every empty block, so use `rsync`. The option
   `-S` writes the empty blocks as holes on the host, and the compression makes
   them small on the wire. `--ignore-existing` protects a base image that a
   guest uses, because `rsync` skips a file that exists. Do not add
   `--partial`. A cut transfer would then leave a short file with the final name,
   and the next run would skip it. The file keeps the name with the time stamp
   of its build, so the host can keep an older base image beside a new one.
   `readlink -f` gives the stamped file, because `rsync` skips a symlink and
   still ends with exit status 0:

   ```
   readlink image/build/guest.img
   rsync -zS --compress-choice=zstd --info=progress2 --ignore-existing \
       --chmod=F0444 --rsync-path='sudo rsync' \
       "$(readlink -f image/build/guest.img)" \
       quarry-host:/var/lib/libvirt/images/
   ```

   After a cut transfer, remove the file `.guest-*.img.*` in that directory and
   run the command again.

6. On the host (`ssh quarry-host`), create and start the guest. Use the file
   name that step 5 printed:

   ```
   sudo quarry-guest create --base /var/lib/libvirt/images/guest-<stamp>.img
   sudo quarry-guest start
   sudo quarry-guest status
   ```

7. On your daily machine, log in to the guest as the Claude account:

   ```
   ssh quarry-guest
   ```

8. In the guest, start `tmux`, then `claude`, and run `/login`.

### Replace the guest image

Do this when you rebuild the guest image. The running guest keeps its base
image, and an overlay depends on that file. Never copy a new image over it.
Copy the new image to a new name, and then reset the guest to use it. The
reset replaces the system disk of the guest. Changes that you made outside
`/data` are lost, and so are the packages that the daily update installed. The
data disk stays: the workspace, the Claude login, and the SSH host keys.

1. On the build machine, build the image:

   ```
   image/build.sh guest
   ```

2. Copy it to the host. This is the command of step 5 above. The new build
   has a new stamp, so it gets a new name on the host:

   ```
   readlink image/build/guest.img
   rsync -zS --compress-choice=zstd --info=progress2 --ignore-existing \
       --chmod=F0444 --rsync-path='sudo rsync' \
       "$(readlink -f image/build/guest.img)" \
       quarry-host:/var/lib/libvirt/images/
   ```

3. On the host (`ssh quarry-host`), see which base image the guest uses now:

   ```
   sudo quarry-guest status
   ```

4. Stop the guest, reset it with the new base image, and start it. Use the
   file name from step 2:

   ```
   sudo quarry-guest stop
   sudo quarry-guest reset --base /var/lib/libvirt/images/guest-<stamp>.img
   sudo quarry-guest start
   sudo quarry-guest status
   ```

   The `base image:` line must show the new file.

5. Log in again from your daily machine with `ssh quarry-guest`. The Claude
   login stays, and the SSH host key does not change.
6. Remove the old base image, the one that step 3 showed. Do this only after
   the reset:

   ```
   sudo rm /var/lib/libvirt/images/guest-<old stamp>.img
   ```

### Test the images

The tests in `test/` boot the host image in QEMU and check the disk layout, the
network, the access control, and the first-boot identity. They also boot the
installer, write the host image to an empty virtual disk, and boot that disk.
They also boot the guest image with a data disk, and check the two accounts, the
SSH settings, the configuration directory of Claude Code, and the managed files.
`test/README.md` has the exact steps. The checks that only a real host can answer
are in `test/manual/real-host.md`, and the checks that need a login to Claude
Code are in `test/manual/real-guest.md`.

## Conventions

- Prose follows ASD-STE100 (Simplified Technical English) and uses US English
  spelling. Files use ASCII characters only.
- Keep this file short. A topic that needs more than a few paragraphs goes into
  a design document.
- A claim that nobody has verified carries a marker such as `[A07]` in the design
  documents. It points to a row in `doc/assumptions.md`. When someone verifies the
  claim, delete the row and the marker.
- The manual checks in `test/manual/` state the expected result. Record the real
  result in your own notes after a run on a real host.

## Related work

The `image/` recipes are adaptations of the x86_64 UEFI recipes in the
`debos-configs` repository.
