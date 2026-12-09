# Checks on the real host

A virtual machine cannot answer these points. Run them by hand on the real
host, after the tests in `test/` pass. Do not write results in this file. Keep
them in your own notes, and delete the matching row in `doc/assumptions.md` when
a check proves a claim.

WARNING: the installer erases the whole target disk. Make sure that you have
the right disk before you start.

## Prerequisites

- The installer image from `image/build.sh`, and a USB stick that is at least as
  large as `INSTALLER_SIZE`.
- A monitor and a keyboard, or the serial console or the BMC of the host. The
  installer has no SSH.
- An SSH agent on your daily machine that holds the key of `ADMIN_USER`.

## 1. Boot the installer

Write the installer to the USB stick with `bmaptool copy`. Boot the host from the
stick.

| # | Check | Expected result | Open point |
| --- | --- | --- | --- |
| 1.1 | The firmware boots the stick, and the installer banner appears | The banner lists the disks of the host | Q6 |
| 1.2 | Run `lsblk -d -o NAME,SIZE,MODEL,SERIAL,TRAN` | The target disk shows with the expected model and size | |
| 1.3 | Run `quarry-install` with the target disk, and confirm the name | The write ends with `Done.` and exit code 0 | |

## 2. Boot the host

Run `poweroff` in the installer. When the machine is off, remove the USB
stick, and switch the machine on. The installer runs from the stick, so do not
remove it before the machine is off.

| # | Check | Expected result | Open point |
| --- | --- | --- | --- |
| 2.1 | The firmware boots the disk without a boot entry that you made | The boot menu, then the kernel, then a login prompt | Q6 |
| 2.2 | SSH login with `ssh -A` from the daily machine, with the command that the login prompt shows (the IP address form) | It works within 1 minute | |
| 2.7 | The login prompt on the monitor | It lists every network card with its state and address, and the `ssh -A` commands with the admin user, the `.local` name, and each IPv4 address | |
| 2.8 | Plug in or unplug the cable of a card, and watch the monitor | The list changes within a few seconds, without a key press | A36 |
| 2.9 | SSH login with the `.local` name from the daily machine | It works. The daily machine needs an mDNS client, for example `systemd-resolved` with `MulticastDNS=yes`, or `avahi-daemon` | A37 |
| 2.3 | `lsblk -o NAME,SIZE,FSTYPE,PARTLABEL,MOUNTPOINTS` | 4 partitions: ESP, root, `swap`, and `vmdata` (XFS) on the rest of the disk | |
| 2.4 | `sudo true` in the session with `-A` | Exit code 0, with the touch or PIN that the Yubikey needs | |
| 2.5 | `systemctl --failed` | `0 loaded units listed` | |
| 2.6 | `chronyc sources` | At least one server has a `*` or a `+` | |

## 3. Network match with a passthrough card

Do this after the Ethernet card for the guest is in the host.

| # | Check | Expected result | Open point |
| --- | --- | --- | --- |
| 3.1 | `networkctl list` | The onboard card is configured by `10-wired.network`. The added card has no configuration from it | A26 |
| 3.2 | Bind the added card to `vfio-pci`, then run `networkctl list` | The bound card does not appear, and the onboard card still works | A26 |

## 3a. Passthrough with quarry-guest

Do this after both cards are in the host and the guest exists. The list of
devices is `/etc/quarry/guest-pci-devices` (see `doc/design/passthrough.md`).
Do the checks with one card first, and then with both. Replace the addresses
with the ones that `lspci` shows. On the reference host, the Ethernet card is
`02:00.0` and the USB card is `03:00.0`.

| # | Check | Expected result | Open point |
| --- | --- | --- | --- |
| 3a.1 | `sudo quarry-guest status` with the two addresses in the list file | Each card shows with its description, its own IOMMU group, and `in the definition of the guest: no` or `yes` | |
| 3a.2 | `sudo quarry-guest start --pci 00:02.0` (the integrated graphics) | An error that says the device is a display controller. The guest does not start | |
| 3a.3 | `sudo quarry-guest start`, then `lspci -k -s 02:00.0` and `lspci -k -s 03:00.0` on the host | The guest starts. Both cards show `Kernel driver in use: vfio-pci` | A06 |
| 3a.4 | In the guest, `lspci` and `ip -br link` | Both cards show, and the Ethernet card is a network interface | |
| 3a.5 | `sudo quarry-guest stop`, then `lspci -k -s 02:00.0` and `lspci -k -s 03:00.0` on the host | The cards have their host drivers again, or no driver. They do not show `vfio-pci`. No error in `dmesg` | A06 |
| 3a.6 | Repeat checks 3a.3 and 3a.5 at least 20 times, with each card alone and then with both. Run `dmesg -w` in another session | Every start works. No card needs a host reboot. No reset error in `dmesg` | Q2, Q3 |
| 3a.7 | With the guest running, `free -m` on the host | The memory use shows the guest RAM pinned (no ballooning) | A07 |
| 3a.8 | With a USB-UART adapter in a port of the USB card, `ls /dev/serial/by-path` in the guest. Unplug it and plug it in again | The adapter shows with the port in the name, and it comes back after the plug | A23 |
| 3a.9 | `ps -o user,cmd -C qemu-system-x86_64` and `aa-status` on the host | QEMU runs as an unprivileged user, with a profile | A08 |
| 3a.10 | As the Claude account in the guest, `uhubctl`, then `uhubctl -l <hub> -p <port> -a cycle` for a port with a device (the hub and port numbers are in the output of the first command) | The first command lists the hubs with `ppps`. The device goes away and comes back with the second command, and the guest has no permission error | |

## 4. Secure Boot

Run sections 1 and 2 first, with Secure Boot on or off. Then turn Secure Boot on
in the firmware menu, and leave the keys as they are. If the host does not boot,
turn Secure Boot off again. The virtual machine tests already show that the
firmware chain works, so a failure here points to the real firmware.

If the host or the installer shows the red "Secure Boot Violation: Invalid
signature detected" box, there are two causes (see `doc/design/host-baseline.md`):

- The Debian shim has two Microsoft signatures, and the firmware rejects a file
  with two. This happened on the HP EliteDesk, with the factory keys. Build the
  images with `SHIM_REMOVE_SIGNATURE=2011` or `2023` (see
  `image/build.conf.example`), and do checks 4.12 and 4.13.
- The firmware has no keys (Setup Mode), or it has keys without the Microsoft
  CA. Do checks 4.9 and 4.10 first. They fill the key database.

Do the check `mokutil --db` first. It tells which of the two causes you have.

| # | Check | Expected result | Open point |
| --- | --- | --- | --- |
| 4.1 | Boot the installer stick with Secure Boot on | The banner appears. The firmware can reboot once on the first boot. The virtual machine did not | A33 |
| 4.2 | Boot the host disk with Secure Boot on, then reboot it once | A login prompt both times. After the second boot, the firmware menu or `bootctl status` shows an entry for the shim (`Debian`) | A33 |
| 4.3 | `mokutil --sb-state` | `SecureBoot enabled` | |
| 4.4 | `cat /sys/kernel/security/lockdown` | `[integrity]` is marked | |
| 4.5 | `bootctl status` | `Secure Boot: enabled (user)`, and the loader is `systemd-boot` | |
| 4.6 | `fwupdmgr get-devices` and `fwupdmgr get-updates` (the image has `fwupd`) | The tool lists a `db` update for the Microsoft UEFI CA 2023 and a `dbx` update, or it says that none is available | |
| 4.7 | After the update of check 4.6 (if one exists), run `mokutil --db` and reboot | `Microsoft UEFI CA 2023` is in the list, the 2011 CAs are still there, and the host still boots | |
| 4.8 | After the cards are in the host, bind a card to `vfio-pci`, start a guest with it, and read `dmesg` | The guest starts, and `dmesg` shows no lockdown message about the card | A32 |
| 4.9 | `mokutil --sb-state`, on a host whose firmware has the Custom Keys setting and no keys | `SecureBoot disabled` and `Platform is in Setup Mode` | |
| 4.10 | `sudo quarry-enroll-secure-boot-keys`, then reboot, then `mokutil --sb-state`, `mokutil --db`, and `bootctl status` | The script ends with `Done.`. After the reboot: `SecureBoot enabled`, both Microsoft UEFI CAs in `db`, and `Secure Boot: enabled (user)` | A38 |
| 4.11 | Write the installer stick again (or keep the old one), and boot it with Secure Boot on | The banner appears, and there is no red "Secure Boot Violation" box | A38 |
| 4.12 | Build the images with `SHIM_REMOVE_SIGNATURE=2011` (or `2023`), write the installer stick, and boot it with Secure Boot on. The `2011` choice needs the 2023 CA in `db` (check 4.7). Then install the host and boot it with Secure Boot on | The installer banner and the host login prompt appear, and there is no red box | |
| 4.13 | On the host, `sudo sbverify --list /boot/efi/EFI/BOOT/BOOTX64.EFI` and the same for `/boot/efi/EFI/debian/shimx64.efi`. Then `sudo apt-get install --reinstall shim-signed` and run both commands again | One signature in each file, before and after the reinstall. The apt output shows `quarry-shim-signature` when it removed one | A39 |
