# Image tests

These tests boot the images of this project in QEMU and check them. They
replace the old manual test pages. They never run on a real host, and they never
build an image.

## Quick start

You need a Debian 13 computer with access to `/dev/kvm`. These steps build the
images and run all tests. They use the test settings in `test/test.conf`, not
your own `image/build.conf`. Run the commands in the top directory of the
repository, because the key path in `test/test.conf` is relative.
`test/run.sh -h` shows steps 2 to 4 in short form.

1. Install the packages (as root):

   ```
   apt install debos bmap-tools zstd qemu-system-x86 qemu-utils ovmf mtools \
       fdisk e2fsprogs openssh-client util-linux sbsigntool python3-pytest \
       python3-pexpect python3-venv
   ```

2. Make the test key once. The repository does not hold the key, because
   anyone with the private key can log in to an image that has it:

   ```
   mkdir -p image/build
   ssh-keygen -t ed25519 -N '' -C quarry-test -f image/build/test-key
   ```

3. Build the host image, the USB installer, and the guest image. This takes
   some minutes and needs Internet access. The guest build also needs access to
   `downloads.claude.ai`, because it installs Claude Code from the apt
   repository of Anthropic. The installer carries the host image, so build both
   again after every change of the host recipe:

   ```
   BUILD_CONF=test/test.conf image/build.sh
   ```

4. Run the tests. The suite boots about fourteen machines. One test waits up to
   5 minutes for the time sync, and two tests wait 2 minutes to prove that the
   firmware refuses a boot. The script makes the venv `test/.venv` on the first
   run:

   ```
   test/run.sh
   ```

The last line of the output must show no failed test. The suite starts its own
SSH agent for the agent mode of `sudo`, and it never uses your agent. The tests
for the other sudo mode (`SUDO_MODE=nopasswd`) show as skipped. To run them,
set the variable for the build and for the tests. It overrides the file:

```
SUDO_MODE=nopasswd BUILD_CONF=test/test.conf image/build.sh
SUDO_MODE=nopasswd test/run.sh
```

## Run some of the tests

Give the names of one or more suites. `test/run.sh -h` lists them. Arguments
after `--` go to pytest, for example to run one test:

```
test/run.sh installer
test/run.sh host -- -k test_4_03
```

All suites write the results to `image/build/junit.xml`. Some suites write them
to a file with the suite names, for example `image/build/junit-installer.xml`,
so they do not replace the results of a full run.

Every test machine boots with the Secure Boot firmware of the `ovmf` package
(`OVMF_CODE_4M.secboot.fd` and the Microsoft keys in `OVMF_VARS_4M.ms.fd`).
The images must boot through the signed chain. Two tests remove the signature
from a file in the ESP, and the firmware must refuse that boot.

What the configuration means:

| Line | Reason |
| --- | --- |
| `ADMIN_USER=tester` | Any valid Linux user name. Without this line, the user is `admin` |
| `ADMIN_SSH_KEY_FILE` | A public key. The private key must be in the same directory, with the same name but without `.pub`, and it must have no passphrase. Use a new key, not your own |
| `SUDO_MODE=agent` | `sudo` asks an SSH agent to sign a challenge. This is the default of the project. The other mode is `nopasswd`, where `sudo` needs nothing |
| `KERNEL_CMDLINE_EXTRA` | Makes the serial port the system console. Test 3.1 reads the boot messages from it |

`HOST_NAME`, `GUEST_NAME`, `CLAUDE_USER`, and `CLAUDE_CODE_CHANNEL` are not in
the file, so the defaults apply (`quarry-host`, `quarry-guest`, `claude`, and
`stable`). The tests read the same defaults. The guest tests make a data disk
for each guest themselves.

`SHIM_REMOVE_SIGNATURE` is not in the file either, so the default `none`
applies, and the tests expect both Microsoft signatures on the shim. Build the
images with the same value that the tests read. With `2011`, the shim has only
the 2023 signature, and the tests need the package `python3-virt-firmware`. The
Debian variable store of the test firmware trusts only the 2011 CA, and the
tests add the 2023 CA to a copy of it with `virt-fw-vars`.

## Only the guest setup tests

Build the host image and the guest image first
(`BUILD_CONF=test/test.conf image/build.sh host guest`). The test host gets the
guest image as a second, read-only disk, and it needs `/dev/kvm` with nested
virtualization for the guest that it starts. Then run only the guest setup
tests:

```
test/run.sh guest-setup
```

## Without KVM

QEMU then emulates the CPU. The tests still work, but each boot takes many
minutes, and the suite waits up to 30 minutes for each boot. The tests for a
refused boot wait 15 minutes each.

## Dependencies

The suite uses Python 3.13, the standard library, and Debian packages. It uses
no package from PyPI at this time.

- A Debian package is always acceptable. The project trusts Debian stable, and
  Debian signs its packages. Prefer a Debian package to a PyPI package. For
  example, pytest 8.3 comes from the `python3-pytest` package of Debian 13. The
  venv uses `--system-site-packages`, so it sees the Debian packages.
- A PyPI package is the exception, because attackers publish poisoned PyPI
  packages. Use one only when Debian has no package for it, the standard
  library cannot do the job, and the job is too big to write here. Then follow
  these rules:
  1. Pin every package, including the packages that it needs, with a hash in a
     requirements file.
  2. Install with `pip install --require-hashes -r <file>` in a venv.
  3. Name the reason in the requirements file.

## Settings

The settings have the same names as in `image/build.sh`: `ADMIN_USER`,
`ADMIN_SSH_KEY_FILE`, `SUDO_MODE`, `HOST_NAME`, `GUEST_NAME`, `CLAUDE_USER`, and
`CLAUDE_CODE_CHANNEL`. They come from the environment first, then from the file that `BUILD_CONF` names. They must match the images that you test.

| Variable | Meaning |
| --- | --- |
| `BUILD_CONF` | The configuration file, as for `image/build.sh`. With `test/run.sh`, the default is `test/test.conf`. When you run pytest directly, the default is `image/build.conf` |
| `QUARRY_TEST_HOST_IMAGE` | The host image to test. The default is `image/build/host.img` |
| `QUARRY_TEST_GUEST_IMAGE` | The guest image to test. The default is `image/build/guest.img` |
| `QUARRY_TEST_INSTALLER_IMAGE` | The installer to test. The default is `image/build/installer.img` |
| `QUARRY_TEST_BOOT_TIMEOUT` | Seconds to wait for each boot. The default is 240 with KVM |
| `QUARRY_TEST_INSTALL_TIMEOUT` | Seconds to wait for the installer to write the host image. The default is 1200 with KVM |
| `QUARRY_TEST_KEEP` | Set to `1` to keep the disks of the test machines |

## Results and logs

- Do not commit test results.
- `image/build/junit.xml` holds the results of all suites, and
  `image/build/junit-<suites>.xml` holds the results of some suites.
- `image/build/test-logs/` holds the serial log and the QEMU log of each test
  machine. Send these files with a failure report.

## Layout

| File | Content |
| --- | --- |
| `run.sh` | Runs all suites or some suites with the test settings. `-h` lists the suites |
| `test.conf` | The settings for the test images |
| `settings.py` | Reads the settings |
| `vm.py` | Starts QEMU with OVMF on a free port, and runs commands over SSH |
| `console.py` | Starts QEMU with `-nographic` and types at the serial console with `pexpect`, as a person does. The installer has no SSH |
| `secureboot.py` | Makes a copy of a disk where one file in the ESP has no signature. It needs no root |
| `helpers.py` | Checks that both test files use |
| `conftest.py` | The fixtures |
| `test_host_image.py` | The host image tests. A name such as `test_4_03` is check 4.3 of the old manual page |
| `test_installer.py` | The installer tests, in the same style. The tests write the host image to a virtual disk and boot that disk |
| `test_enroll_keys.py` | The key enrollment script of the host image. It boots the host on OVMF in Setup Mode (a firmware with no keys), runs the script, reboots, and checks that Secure Boot is on and the host still boots |
| `test_guest_setup.py` | The guest setup on the host image: libvirt, the quarry network, and later the guest and the firewall. Run it alone with `test/run.sh guest-setup`, because it is much faster than the whole suite |
| `test_guest_image.py` | The guest image tests: the two accounts, the SSH settings, the data disk and the configuration directory of Claude Code, the package and the update settings, and the managed files. They boot the guest with a data disk, reset the system disk, and boot a guest with no data disk |
| `manual/real-guest.md` | The checks that need a login to Claude Code |

Each test machine boots from a qcow2 overlay of the image, so the image file
does not change.
