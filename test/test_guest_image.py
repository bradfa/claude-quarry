"""Tests of the guest image (image/guest.yaml) in a virtual machine.

The guest needs a second disk with the file system label "data". The tests
make it, as the host does for a real guest. The tests in this file depend on
their order: the reboot test (step 9) and the reset test (step 10) change the
state of the first machine.

Tests that need a login to Claude Code (for example that a hook in the
configuration directory does not load) are not here. See
test/manual/real-guest.md.
"""

import json
import os
import re
import shutil
import subprocess
import time

import pytest

from helpers import EFI_SYSTEM, LINUX_ROOT_X86_64, GIB, failed_units
from settings import REPO
from vm import (BOOT_TIMEOUT, HAS_KVM, OVMF_CODE, OVMF_CODE_SECBOOT, OVMF_VARS, OVMF_VARS_SECBOOT, data_disk_args,
                make_data_disk)

CONFIG_DIR = "/data/claude-config"
WORKSPACE = "/data/workspace"
HOST_KEY = "/data/etc/ssh/ssh_host_ed25519_key"
SECURE_BOOT_VARIABLE = "/sys/firmware/efi/efivars/SecureBoot-8be4df61-93ca-11d2-aa0d-00e098032b8c"


@pytest.fixture
def sudo_mode_agent(settings):
    if settings.sudo_mode != "agent":
        pytest.skip("the image uses SUDO_MODE=nopasswd")


@pytest.fixture
def sudo_mode_nopasswd(settings):
    if settings.sudo_mode != "nopasswd":
        pytest.skip("the image uses SUDO_MODE=agent")


def make_guest(make_vm, guest_image, name, data_disk):
    """Make a machine with the data disk, or with none when data_disk is None."""
    machine = make_vm(name, guest_image, resize="100G")
    if data_disk is not None:
        machine.extra_args = data_disk_args(data_disk)
    return machine


@pytest.fixture(scope="module")
def guest_a(make_vm, guest_image, work_dir):
    data_disk = work_dir / "guest-a-data.img"
    make_data_disk(data_disk)
    machine = make_guest(make_vm, guest_image, "guest-a", data_disk)
    machine.data_disk = data_disk
    # The second NIC stands in for the passthrough Ethernet card: it is not a
    # virtio NIC, and it must get the address of the board network. The USB
    # controller stands in for the passthrough controller: its root hubs are USB
    # hubs for the tests of the hub rule. The tablet is a USB device that is not
    # a hub.
    machine.extra_args += ["-nic", "user,model=e1000e", "-device", "qemu-xhci", "-device", "usb-tablet"]
    with machine.running():
        yield machine


@pytest.fixture(scope="module")
def guest_nodata(make_vm, guest_image):
    machine = make_guest(make_vm, guest_image, "guest-nodata", None)
    try:
        machine.start(wait=False)
        yield machine
    finally:
        machine.stop()


def as_claude(machine, settings, command, **kwargs):
    return machine.run(command, user=settings.claude_user, **kwargs)


def check_as_claude(machine, settings, command, **kwargs):
    return machine.check(command, user=settings.claude_user, **kwargs)


def sshd_settings(machine, user):
    """The effective sshd settings for one user, as lists of values."""
    out = machine.check_sudo(f"sshd -T -C user={user},host=localhost,addr=127.0.0.1").stdout
    found = {}
    for line in out.splitlines():
        key, _, value = line.partition(" ")
        found.setdefault(key, []).append(value)
    return found


# Step 1: the image file

def test_1_01_image_is_sparse(guest_image):
    assert guest_image.stat().st_blocks * 512 < guest_image.stat().st_size, "the image is not sparse"


# Step 2: the layout of the image

def test_2_01_partitions(guest_image):
    sfdisk = shutil.which("sfdisk", path=os.environ["PATH"] + ":/usr/sbin:/sbin")
    if sfdisk is None:
        pytest.skip("sfdisk is not installed")
    out = subprocess.run([sfdisk, "--json", str(guest_image)], capture_output=True, text=True, check=True).stdout
    table = json.loads(out)["partitiontable"]["partitions"]
    assert [p["type"].lower() for p in table] == [EFI_SYSTEM, LINUX_ROOT_X86_64]
    assert all(p["start"] % 2048 == 0 for p in table), "a partition is not aligned to 1 MiB"
    assert table[0]["size"] * 512 == GIB


# Step 3: the boot

def test_3_01_serial_console_shows_login(guest_a):
    assert guest_a.wait_for_serial("login:"), (
        "no login prompt on the serial port. Build the image with "
        "KERNEL_CMDLINE_EXTRA=console=tty0 console=ttyS0,115200")


def test_3_02_no_failed_units(guest_a):
    assert failed_units(guest_a) == []


def test_3_03_secure_boot_is_on(guest_a):
    # The tests always start the machine with the Secure Boot firmware, so this
    # shows that the guest boots through the signed chain. The last byte of
    # the variable is its value.
    assert guest_a.check(f"od -An -tu1 {SECURE_BOOT_VARIABLE}").stdout.split()[-1] == "1"


@pytest.mark.parametrize("unit", ["ssh", "chrony", "systemd-networkd", "systemd-resolved", "quarry-data-setup"])
def test_3_04_service_active(guest_a, unit):
    assert guest_a.check(f"systemctl is-active {unit}").stdout.strip() == "active"


def test_3_05_host_name(guest_a, settings):
    assert guest_a.check("hostname").stdout.strip() == settings.guest_name


def wired_links(guest_a):
    """The en* links as a dictionary: the name of the network file for each
    link name."""
    links = [line.split() for line in guest_a.check("networkctl list --no-legend").stdout.splitlines()]
    names = [link[1] for link in links if link[1].startswith("en")]
    files = {}
    for name in names:
        status = guest_a.check(f"networkctl status {name}").stdout
        files[name] = next((file for file in ("05-board.network", "10-wired.network") if file in status), None)
    return files


def test_3_06_network_configured(guest_a):
    files = wired_links(guest_a)
    assert sorted(files.values()) == ["05-board.network", "10-wired.network"], files
    uplink = next(name for name, file in files.items() if file == "10-wired.network")
    state = next(line.split() for line in guest_a.check("networkctl list --no-legend").stdout.splitlines()
                 if line.split()[1] == uplink)
    assert state[3:5] == ["routable", "configured"], state


def test_3_06a_board_network_has_the_static_address(guest_a):
    files = wired_links(guest_a)
    board = next(name for name, file in files.items() if file == "05-board.network")
    # One address: no DHCP lease, no link-local address.
    assert guest_a.check(f"ip -o addr show dev {board} scope global").stdout.split()[3] == "10.250.1.1/24"
    assert guest_a.check(f"ip -o addr show dev {board}").stdout.count("inet") == 1
    routes = guest_a.check("ip route show default").stdout
    assert board not in routes, routes


def test_3_07_resolv_conf_link(guest_a):
    assert guest_a.check("readlink /etc/resolv.conf").stdout.strip() == "../run/systemd/resolve/stub-resolv.conf"


def test_3_08_ifupdown_is_gone(guest_a):
    assert guest_a.run("dpkg -s ifupdown").returncode != 0


# Step 4: the two accounts

def test_4_01_both_accounts_log_in(guest_a, settings):
    assert guest_a.check("id -un").stdout.strip() == settings.admin_user
    assert check_as_claude(guest_a, settings, "id -un").stdout.strip() == settings.claude_user


def test_4_02_claude_is_in_the_kvm_and_plugdev_groups_only(guest_a, settings):
    # The kvm group gives /dev/kvm (see test 8.5), and the plugdev group gives
    # write access to the USB hubs (see step 8b). No other group is allowed,
    # especially not sudo and disk.
    groups = check_as_claude(guest_a, settings, "id -Gn").stdout.split()
    assert sorted(groups) == sorted([settings.claude_user, "kvm", "plugdev"]), groups


def test_4_03_admin_is_in_sudo_group(guest_a, settings):
    assert "sudo" in guest_a.check("id -Gn").stdout.split()


def test_4_04_claude_has_no_sudo(guest_a, settings):
    result = as_claude(guest_a, settings, "sudo -n -l")
    assert result.returncode != 0
    assert "NOPASSWD" not in result.stdout, result.stdout


def test_4_05_sshd_settings_of_both_accounts(guest_a, settings):
    claude = sshd_settings(guest_a, settings.claude_user)
    admin = sshd_settings(guest_a, settings.admin_user)
    assert claude["allowagentforwarding"] == ["no"]
    assert admin["allowagentforwarding"] == ["yes"]
    for found in (claude, admin):
        assert sorted(found["allowusers"]) == sorted([settings.claude_user, settings.admin_user])
        assert found["authorizedkeysfile"] == ["/etc/ssh/authorized_keys/%u"]
        assert found["hostkey"] == [HOST_KEY]
        assert found["passwordauthentication"] == ["no"]
        assert found["permitrootlogin"] == ["no"]


def test_4_06_key_files_belong_to_root(guest_a, settings):
    out = guest_a.check(
        f"stat -c '%U:%G %a %n' /etc/ssh/authorized_keys /etc/ssh/authorized_keys/{settings.claude_user} "
        f"/etc/ssh/authorized_keys/{settings.admin_user}").stdout.splitlines()
    assert [line.split()[:2] for line in out] == [["root:root", "755"], ["root:root", "644"], ["root:root", "644"]]


def test_4_07_claude_cannot_change_key_files(guest_a, settings):
    path = f"/etc/ssh/authorized_keys/{settings.claude_user}"
    assert as_claude(guest_a, settings, f"test -w {path}").returncode != 0
    assert as_claude(guest_a, settings, f"echo x >> {path}").returncode != 0
    assert as_claude(guest_a, settings, "touch /etc/ssh/authorized_keys/new").returncode != 0
    assert as_claude(guest_a, settings, "test -e ~/.ssh/authorized_keys").returncode != 0


def test_4_08_homes_are_private(guest_a, settings):
    out = guest_a.check_sudo(f"stat -c %a /home/{settings.claude_user} /home/{settings.admin_user}").stdout.split()
    assert out == ["700", "700"]
    assert as_claude(guest_a, settings, f"ls /home/{settings.admin_user}").returncode != 0
    assert guest_a.run(f"ls /home/{settings.claude_user}").returncode != 0


def test_4_09_claude_gets_no_agent(guest_a, settings):
    # sshd refuses the forwarding for the Claude account, even when the client asks.
    check_as_claude(guest_a, settings, 'test -z "$SSH_AUTH_SOCK"', forward_agent=True)
    guest_a.check('test -S "$SSH_AUTH_SOCK"', forward_agent=True)


def test_4_10_sudo_with_agent(guest_a, sudo_mode_agent):
    guest_a.check("sudo true", forward_agent=True)


def test_4_11_sudo_without_agent_fails(guest_a, sudo_mode_agent):
    result = guest_a.run("sudo true", forward_agent=False)
    assert result.returncode != 0
    assert "password" in result.stderr, result.stderr


# The nopasswd image: run the suite with SUDO_MODE=nopasswd and
# QUARRY_TEST_GUEST_IMAGE set to the image built with that mode.

def test_4_11a_sudo_needs_nothing(guest_a, sudo_mode_nopasswd):
    guest_a.check("sudo true", forward_agent=False)


def test_4_11b_no_agent_key_file(guest_a, sudo_mode_nopasswd):
    assert guest_a.run("test -e /etc/security/sudo_authorized_keys").returncode != 0


def test_4_12_claude_cannot_use_the_agent_of_the_admin(guest_a, settings):
    # A30. The admin runs a command as the Claude account, with the socket of
    # the forwarded agent. The admin itself can use the agent (the control).
    control = guest_a.check("ssh-add -l", forward_agent=True)
    assert "ED25519" in control.stdout or "RSA" in control.stdout or "ECDSA" in control.stdout
    result = guest_a.check_sudo(
        f"-u {settings.claude_user} env SSH_AUTH_SOCK=\"$SSH_AUTH_SOCK\" "
        "sh -c 'ssh-add -l > /dev/null 2>&1; echo rc=$?'", forward_agent=True)
    assert result.stdout.strip() == "rc=2", result.stdout


def test_4_13_root_login_refused(guest_a):
    result = guest_a.run("true", user="root")
    assert result.returncode == 255
    assert "Permission denied" in result.stderr


def test_4_14_password_login_refused(guest_a, settings):
    for user in (settings.admin_user, settings.claude_user):
        result = guest_a.run("true", user=user, options=["PubkeyAuthentication=no"])
        assert result.returncode == 255
        assert "Permission denied" in result.stderr
        assert "password" not in result.stderr


def test_4_15_root_is_locked(guest_a):
    assert guest_a.check_sudo("passwd -S root").stdout.split()[1] == "L"


# Step 5: the data disk and the configuration directory of Claude Code

@pytest.fixture(scope="module")
def auth_status(guest_a, settings):
    """The first run of Claude Code makes the files in the configuration directory."""
    result = as_claude(guest_a, settings, "claude auth status")
    return json.loads(result.stdout)


def test_5_01_data_disk_is_mounted(guest_a):
    assert guest_a.check("findmnt -no FSTYPE,LABEL /data").stdout.split() == ["ext4", "data"]


def test_5_02_config_dir_belongs_to_claude(guest_a, settings):
    out = guest_a.check_sudo(f"stat -c '%U:%G %a' {CONFIG_DIR}").stdout.strip()
    assert out == f"{settings.claude_user}:{settings.claude_user} 700"


def test_5_03_login_session_sets_the_variable(auth_status):
    # The output of Claude Code names the directory that it uses.
    assert auth_status["configDirectory"] == CONFIG_DIR


@pytest.mark.parametrize("name,command", [
    ("ssh command", "echo $CLAUDE_CONFIG_DIR"),
    ("login shell", "bash -lc 'echo $CLAUDE_CONFIG_DIR'"),
    ("tmux", "rm -f /tmp/tmux-var; tmux new-session -d -s t 'echo $CLAUDE_CONFIG_DIR > /tmp/tmux-var'; "
             "for i in 1 2 3 4 5 6 7 8 9 10; do [ -s /tmp/tmux-var ] && break; sleep 1; done; "
             "cat /tmp/tmux-var"),
])
def test_5_04_variable_reaches_every_kind_of_session(guest_a, settings, name, command):
    assert check_as_claude(guest_a, settings, command).stdout.strip() == CONFIG_DIR, name


def test_5_05_state_is_on_the_data_disk(guest_a, settings, auth_status):
    check_as_claude(guest_a, settings, f"test -f {CONFIG_DIR}/.claude.json")
    leftovers = check_as_claude(guest_a, settings, "find ~ -maxdepth 1 -name '.claude*'").stdout.strip()
    assert leftovers == "", leftovers


def test_5_06_host_keys_are_on_the_data_disk(guest_a):
    guest_a.check_sudo(f"test -f {HOST_KEY}")
    assert guest_a.run("ls /etc/ssh/ssh_host_ed25519_key").returncode != 0


def test_5_07_claude_cannot_read_the_host_key(guest_a, settings):
    assert as_claude(guest_a, settings, f"test -r {HOST_KEY}").returncode != 0


def test_5_08_claude_works_in_the_workspace(guest_a, settings):
    out = guest_a.check_sudo(f"stat -c '%U:%G %a' {WORKSPACE}").stdout.strip()
    assert out == f"{settings.claude_user}:{settings.claude_user} 755"
    check_as_claude(guest_a, settings, f"touch {WORKSPACE}/probe && rm {WORKSPACE}/probe")


def test_5_09_data_disk_root_belongs_to_root(guest_a, settings):
    # With a root-owned /data, Claude cannot rename or replace its own
    # configuration directory.
    assert guest_a.check("stat -c '%U:%G %a' /data").stdout.strip() == "root:root 755"
    assert as_claude(guest_a, settings, "touch /data/probe").returncode != 0
    assert as_claude(guest_a, settings, f"mv {CONFIG_DIR} {CONFIG_DIR}.moved").returncode != 0
    guest_a.check_sudo(f"test -d {CONFIG_DIR}")


# Step 6: Claude Code and the updates

def test_6_01_claude_code_is_owned_by_root(guest_a, settings):
    # Where the package puts the binary is not verified [A28], so the path is
    # not part of the check.
    path = check_as_claude(guest_a, settings, "readlink -f $(command -v claude)").stdout.strip()
    assert guest_a.check(f"stat -c %U {path}").stdout.strip() == "root"
    assert as_claude(guest_a, settings, f"test -w {path}").returncode != 0
    assert as_claude(guest_a, settings, f"test -w $(dirname {path})").returncode != 0
    assert "claude-code" in guest_a.check(f"dpkg -S {path}").stdout


def test_6_02_claude_code_runs(guest_a, settings):
    assert "Claude Code" in check_as_claude(guest_a, settings, "claude --version").stdout


def test_6_03_repository_is_pinned_to_one_package(guest_a, settings):
    claude_code = guest_a.check("apt-cache policy claude-code").stdout
    assert f"downloads.claude.ai/claude-code/apt/{settings.claude_code_channel}" in claude_code
    assert "Candidate: (none)" not in claude_code
    assert "downloads.claude.ai" not in guest_a.check("apt-cache policy libc6").stdout
    assert "downloads.claude.ai" not in guest_a.check("apt-cache policy openssh-server").stdout


def test_6_04_signing_key_has_the_published_fingerprint(guest_a):
    out = guest_a.check("gpg --show-keys --with-colons /etc/apt/keyrings/claude-code.asc").stdout
    assert out.count("\npub:") + out.startswith("pub:") == 1
    assert "fpr:::::::::31DDDE24DDFAB679F42D7BD2BAA929FF1A7ECACE:" in out


def test_6_05_updates_include_the_repository(guest_a, settings):
    config = guest_a.check("apt-config dump").stdout
    line = (f'Unattended-Upgrade::Origins-Pattern:: '
            f'"origin=Anthropic,codename={settings.claude_code_channel},label=Anthropic";')
    assert line in config


def test_6_05a_channel_setting_matches_the_repository(guest_a, settings):
    path = "/etc/claude-code/managed-settings.d/10-channel.json"
    assert json.loads(guest_a.check(f"cat {path}").stdout) == {"autoUpdatesChannel": settings.claude_code_channel}
    assert guest_a.check(f"stat -c %U:%G {path}").stdout.strip() == "root:root"


@pytest.mark.parametrize("timer", ["apt-daily.timer", "apt-daily-upgrade.timer"])
def test_6_06_update_timer_active(guest_a, timer):
    assert guest_a.check(f"systemctl is-enabled {timer}").stdout.strip() == "enabled"
    assert guest_a.check(f"systemctl is-active {timer}").stdout.strip() == "active"


def test_6_07_updates_are_on_and_reboot_is_off(guest_a):
    config = guest_a.check("apt-config dump").stdout
    assert 'APT::Periodic::Update-Package-Lists "1";' in config
    assert 'APT::Periodic::Unattended-Upgrade "1";' in config
    assert not re.search(r'^Unattended-Upgrade::Automatic-Reboot "(true|1|yes)";', config, re.MULTILINE)


def test_6_08_gh_runs_and_belongs_to_root(guest_a, settings):
    assert "gh version" in check_as_claude(guest_a, settings, "gh --version").stdout
    path = check_as_claude(guest_a, settings, "readlink -f $(command -v gh)").stdout.strip()
    assert guest_a.check(f"stat -c %U {path}").stdout.strip() == "root"
    assert as_claude(guest_a, settings, f"test -w {path}").returncode != 0
    assert guest_a.check(f"dpkg -S {path}").stdout.startswith("gh:")


def test_6_09_github_repository_is_pinned_to_one_package(guest_a):
    gh = guest_a.check("apt-cache policy gh").stdout
    # The Debian package of gh is broken (see doc/design/claude-code.md), so
    # the candidate must come from the repository of GitHub. The version line
    # has the priority of the record "Package: gh", 600 (apt_preferences: the
    # first specific record decides the priority of a version). The line below
    # it has the source, and apt-cache shows there the priority of the source
    # alone, which only the record "Package: *" sets: -1, the block for every
    # other package of that repository.
    candidate = re.search(r"Candidate: (\S+)", gh).group(1)
    assert re.search(rf"{re.escape(candidate)} 600\n\s+-1 https://cli\.github\.com/packages", gh), gh
    assert "cli.github.com" not in guest_a.check("apt-cache policy libc6").stdout
    assert "cli.github.com" not in guest_a.check("apt-cache policy openssh-server").stdout


def test_6_10_github_keyring_has_the_published_fingerprints(guest_a):
    out = guest_a.check("gpg --show-keys --with-colons /etc/apt/keyrings/githubcli-archive-keyring.gpg").stdout
    assert out.count("\npub:") + out.startswith("pub:") == 2
    assert "fpr:::::::::2C6106201985B60E6C7AC87323F3D4EA75716059:" in out
    assert "fpr:::::::::7F38BBB59D064DBCB3D84D725612B36462313325:" in out


def test_6_11_updates_include_the_github_repository(guest_a):
    config = guest_a.check("apt-config dump").stdout
    assert 'Unattended-Upgrade::Origins-Pattern:: "origin=gh,codename=stable,label=gh";' in config


def test_6_12_claude_holds_no_github_token(guest_a, settings):
    # The guest holds no credentials (see doc/design/claude-code.md).
    env = as_claude(guest_a, settings, "env | grep -E '^(GH|GITHUB)_[A-Z_]*TOKEN='")
    assert env.returncode == 1, env.stdout
    assert as_claude(guest_a, settings, "gh auth status").returncode != 0


def test_6_13_glab_runs_and_holds_no_token(guest_a, settings):
    assert "glab" in check_as_claude(guest_a, settings, "glab --version").stdout
    path = check_as_claude(guest_a, settings, "readlink -f $(command -v glab)").stdout.strip()
    assert guest_a.check(f"dpkg -S {path}").stdout.startswith("glab:")
    env = as_claude(guest_a, settings, "env | grep -E '^GITLAB_[A-Z_]*TOKEN='")
    assert env.returncode == 1, env.stdout
    assert as_claude(guest_a, settings, "glab auth status").returncode != 0


# Step 7: the managed files of Claude Code

@pytest.mark.parametrize("path", ["/etc/claude-code", "/etc/claude-code/managed-settings.json",
                                  "/etc/claude-code/CLAUDE.md"])
def test_7_01_managed_files_belong_to_root(guest_a, settings, path):
    assert guest_a.check(f"stat -c %U:%G {path}").stdout.strip() == "root:root"
    assert as_claude(guest_a, settings, f"test -w {path}").returncode != 0


def test_7_02_managed_settings_content(guest_a):
    managed = json.loads(guest_a.check("cat /etc/claude-code/managed-settings.json").stdout)
    assert managed["permissions"]["defaultMode"] == "auto"
    assert managed["forceLoginMethod"] == "claudeai"
    assert managed["strictPluginOnlyCustomization"] is True
    assert managed["allowManagedPermissionRulesOnly"] is True
    assert managed["allowManagedHooksOnly"] is True
    assert managed["strictKnownMarketplaces"] == []
    for name in ("environment", "allow", "soft_deny"):
        assert "$defaults" in managed["autoMode"][name], name
    environment = managed["autoMode"]["environment"]
    assert any(e.startswith("Trusted internal destinations") and "10.250.1.0/24" in e for e in environment)
    # The default rule "Untrusted Code Integration" reads the source control
    # orgs from this entry.
    assert any("Source control:" in e and "git.yoctoproject.org" in e for e in environment)
    allow = " ".join(managed["autoMode"]["allow"])
    for tool in ("bitbake", "devtool", "kas", "whisk", "bitbake-setup", "git clone", "debos", "image/build.sh",
                 "test/run.sh"):
        assert tool in allow, tool
    assert "repo" not in allow.split()
    assert any("PyPI" in e for e in managed["autoMode"]["soft_deny"])
    assert managed["env"]["CLAUDE_CODE_DISABLE_FEEDBACK_SURVEY"] == "1"
    assert managed["env"]["CLAUDE_CODE_ATTRIBUTION_HEADER"] == "0"
    assert managed["attribution"] == {"commit": "", "pr": ""}


def test_7_02a_user_settings_example_has_preferences_only():
    # A key in both files hides the user value without a warning, and the
    # managed settings drop hooks, plugins, and permission rules from the user
    # file. The file must hold none of these, and must not repeat a managed key.
    managed = json.loads((REPO / "image/overlays/guest/etc/claude-code/managed-settings.json").read_text())
    user = json.loads((REPO / "doc/examples/claude-user-settings.json").read_text())
    assert not set(user) & set(managed), set(user) & set(managed)
    not_for_user_file = {"hooks", "enabledPlugins", "permissions", "sandbox", "statusLine", "env",
                         "autoUpdatesChannel", "minimumVersion"}
    assert not set(user) & not_for_user_file, set(user) & not_for_user_file


def test_7_03_marketplaces_are_locked(guest_a, settings):
    # The managed settings allow no marketplace source. If they did not apply,
    # Claude Code would add this local marketplace.
    marketplace = '{"name":"x","owner":{"name":"x"},"plugins":[]}'
    result = as_claude(
        guest_a, settings,
        f"mkdir -p /tmp/market/.claude-plugin && printf '%s' '{marketplace}' > /tmp/market/.claude-plugin/marketplace.json "
        "&& claude plugin marketplace add /tmp/market")
    text = (result.stdout + result.stderr).lower()
    assert result.returncode != 0, text
    assert any(word in text for word in ("policy", "blocked", "not allowed", "disallowed")), text


# Step 8: the build tools

@pytest.mark.parametrize("tool", ["gcc", "make", "gawk", "chrpath", "cpio", "diffstat", "socat", "unzip",
                                  "wget", "zstd", "lz4", "git", "tmux", "python3", "makeinfo", "file", "jq",
                                  # The image build and the tests of this project
                                  "debos", "bmaptool", "qemu-img", "qemu-io", "mdir", "mtype", "mcopy",
                                  "sbverify", "virt-fw-vars", "ssh-agent", "ssh-add", "pytest"])
def test_8_01_tool_is_installed(guest_a, settings, tool):
    check_as_claude(guest_a, settings, f"command -v {tool}")


def test_8_02_locale_exists(guest_a, settings):
    assert re.search(r"en_US\.utf-?8", check_as_claude(guest_a, settings, "locale -a").stdout, re.IGNORECASE)


def test_8_03_user_namespaces_work(guest_a, settings):
    # Bitbake needs them.
    assert check_as_claude(guest_a, settings, "unshare --user --map-root-user id -u").stdout.strip() == "0"


def test_8_04_claude_can_commit(guest_a, settings):
    check_as_claude(
        guest_a, settings,
        "rm -rf /tmp/repo && git init -q /tmp/repo && cd /tmp/repo && echo x > f && git add f "
        "&& git -c user.name=t -c user.email=t@example.com commit -q -m test")


@pytest.mark.skipif(not HAS_KVM, reason="the machine that runs the tests has no /dev/kvm to pass on")
def test_8_05_claude_can_use_kvm(guest_a, settings):
    # Without nested virtualization the guest has no /dev/kvm, and a test VM or
    # runqemu falls back to slow emulation (open question Q15).
    check_as_claude(guest_a, settings, "test -r /dev/kvm -a -w /dev/kvm")
    assert guest_a.check("stat -c %G /dev/kvm").stdout.strip() == "kvm"


@pytest.mark.skipif(not HAS_KVM, reason="the machine that runs the tests has no /dev/kvm to pass on")
def test_8_06_claude_can_run_a_kvm_virtual_machine(guest_a, settings):
    check_as_claude(guest_a, settings, "command -v qemu-system-x86_64")
    # "-accel kvm" has no fallback: QEMU stops when KVM does not work. The
    # kernel has no initrd and no disk, so it stops at the missing root file
    # system. That message shows that the CPU ran the kernel to the end of its
    # start. The panic option and -no-reboot end QEMU at once.
    result = as_claude(
        guest_a, settings,
        "timeout 120 qemu-system-x86_64 -accel kvm -cpu host -m 512 -display none -no-reboot "
        "-serial stdio -kernel \"$(ls /boot/vmlinuz-* | sort -V | tail -n 1)\" "
        "-append 'console=ttyS0 panic=-1' < /dev/null",
        timeout=150)
    assert "Unable to mount root fs" in result.stdout, (
        f"exit code: {result.returncode}\nstdout: {result.stdout[-2000:]}\nstderr: {result.stderr}")


def test_8_07_test_prerequisites_exist(guest_a, settings):
    # test/run.sh makes its venv with these modules from Debian, and the test
    # machines boot with this firmware.
    check_as_claude(guest_a, settings, "python3 -c 'import ensurepip, pexpect, pytest'")
    for firmware in (OVMF_CODE, OVMF_VARS, OVMF_CODE_SECBOOT, OVMF_VARS_SECBOOT):
        check_as_claude(guest_a, settings, f"test -r {firmware}")


@pytest.mark.skipif(not HAS_KVM, reason="the machine that runs the tests has no /dev/kvm to pass on")
def test_8_08_claude_can_run_debos(guest_a, settings):
    # image/build.sh runs debos as the Claude account. The kvm backend has no
    # fallback, so a pass shows that the fakemachine of debos started with
    # KVM. The build machine of debos must fit in the 2 GiB of the test
    # machine, so it gets less than its default memory.
    recipe = "\n".join([
        "architecture: amd64",
        "actions:",
        "  - action: run",
        "    chroot: false",
        "    command: echo ok > \"$ARTIFACTDIR/fakemachine-ran\"",
    ])
    result = as_claude(
        guest_a, settings,
        "rm -rf /tmp/debos-test && mkdir -p /tmp/debos-test/out && cd /tmp/debos-test "
        f"&& printf '%s\\n' '{recipe}' > recipe.yaml "
        "&& timeout 300 debos --fakemachine-backend=kvm --memory=512MB --artifactdir=out recipe.yaml "
        "&& cat out/fakemachine-ran",
        timeout=330)
    assert result.returncode == 0 and result.stdout.splitlines()[-1:] == ["ok"], (
        f"exit code: {result.returncode}\nstdout: {result.stdout[-2000:]}\nstderr: {result.stderr[-2000:]}")


# Step 8a: the local forge (doc/design/forge.md)

FORGE_DIR = "/data/forgejo"
FORGE_URL = "http://127.0.0.1:3000"
FORGE_KEY_FINGERPRINT = "FCB7074C127F728604CBB4DD10060884EE42C833"


def wait_for_forge(machine, timeout=120):
    """Wait until the web interface of the forge answers."""
    deadline = time.monotonic() + timeout
    command = f"curl -s -o /dev/null -w '%{{http_code}}' {FORGE_URL}/user/login"
    while machine.run(command).stdout.strip() != "200":
        assert time.monotonic() < deadline, "the forge did not answer in time"
        time.sleep(3)


def forge_request(machine, path):
    """Return the status code and the text of an unauthenticated request."""
    result = machine.check(f"curl -s -w '\\n%{{http_code}}' {FORGE_URL}{path}")
    text, _, code = result.stdout.rpartition("\n")
    return int(code), text


def forge_state(machine):
    """Return the checksums of the files that the setup must not change."""
    return machine.check_sudo(f"sha256sum {FORGE_DIR}/app.ini {FORGE_DIR}/owner-credentials").stdout


@pytest.fixture(scope="module")
def forge(guest_a):
    wait_for_forge(guest_a)
    return guest_a


def test_8a_01_forgejo_is_installed_from_the_package(guest_a, settings):
    out = check_as_claude(guest_a, settings, "forgejo --version").stdout
    assert int(re.search(r"forgejo version (\d+)\.", out).group(1)) >= 17, out
    assert guest_a.check("dpkg -S /usr/bin/forgejo").stdout.startswith("forgejo-sqlite:")


def test_8a_02_repository_is_pinned_to_the_two_packages(guest_a):
    # The version line has the priority of the record for the package, and the
    # line below it has the priority of the source alone, which only the record
    # "Package: *" sets (see test_6_09).
    sqlite = guest_a.check("apt-cache policy forgejo-sqlite").stdout
    candidate = re.search(r"Candidate: (\S+)", sqlite).group(1)
    assert re.search(rf"{re.escape(candidate)} 500\n\s+-1 https://code\.forgejo\.org/", sqlite), sqlite
    for package in ("forgejo", "forgejo-bin", "forgejo-lts-hold"):
        assert "Candidate: (none)" in guest_a.check(f"apt-cache policy {package}").stdout, package
    for package in ("libc6", "openssh-server"):
        assert "code.forgejo.org" not in guest_a.check(f"apt-cache policy {package}").stdout, package


def test_8a_03_signing_key_has_the_recorded_fingerprint(guest_a):
    out = guest_a.check("gpg --show-keys --with-colons /etc/apt/keyrings/forgejo-apt.asc").stdout
    assert out.count("\npub:") + out.startswith("pub:") == 1
    assert f"fpr:::::::::{FORGE_KEY_FINGERPRINT}:" in out


def test_8a_04_updates_leave_the_repository_alone(guest_a):
    # A new version can be a new major version of a service with a database.
    config = guest_a.check("apt-config dump").stdout
    patterns = [line for line in config.splitlines() if "Origins-Pattern" in line]
    assert patterns, config
    assert not any("forgejo" in line.lower() for line in patterns), patterns


@pytest.mark.parametrize("unit", ["quarry-forgejo-setup.service", "forgejo.service"])
def test_8a_05_units_are_enabled_and_active(forge, unit):
    assert forge.check(f"systemctl is-enabled {unit}").stdout.strip() == "enabled"
    assert forge.check(f"systemctl is-active {unit}").stdout.strip() == "active"


def test_8a_06_configuration_is_private_and_complete(forge):
    assert forge.check_sudo(f"stat -c '%a %U:%G' {FORGE_DIR}").stdout.strip() == "750 forgejo:forgejo"
    assert forge.check_sudo(f"stat -c '%a %U:%G' {FORGE_DIR}/app.ini").stdout.strip() == "600 forgejo:forgejo"
    config = forge.check_sudo(f"cat {FORGE_DIR}/app.ini").stdout
    assert re.search(r"^HTTP_ADDR = 127\.0\.0\.1$", config, re.MULTILINE)
    assert re.search(r"^INSTALL_LOCK = true$", config, re.MULTILINE)
    assert re.search(r"^DISABLE_REGISTRATION = true$", config, re.MULTILINE)
    assert not re.search(r"@[A-Z_]+@", config), "a placeholder of the template is still in the file"


def test_8a_07_forge_listens_on_the_loopback_interface_only(forge):
    listeners = forge.check("ss -ltnH 'sport = :3000'").stdout.split()
    assert "127.0.0.1:3000" in listeners, listeners
    assert not [item for item in listeners if item.endswith(":3000") and item != "127.0.0.1:3000"], listeners


def test_8a_08_installer_and_registration_are_closed(forge):
    # Without INSTALL_LOCK, the package default shows the install page.
    install = forge.check(f"curl -s -o /dev/null -w '%{{http_code}} %{{redirect_url}}' {FORGE_URL}/install").stdout
    assert install.strip() == f"303 {FORGE_URL}/user/login", install
    code, text = forge_request(forge, "/user/sign_up")
    assert "Registration is disabled" in text, (code, text[:500])
    assert forge_request(forge, "/api/v1/version")[0] == 403
    assert forge_request(forge, "/api/v1/repos/search")[0] == 403


def test_8a_09_claude_cannot_read_the_forge_data(forge, settings):
    for command in (f"ls {FORGE_DIR}", f"test -r {FORGE_DIR}/app.ini", f"test -r {FORGE_DIR}/owner-credentials",
                    f"test -r {FORGE_DIR}/data/forgejo.db"):
        assert as_claude(forge, settings, command).returncode != 0, command


def test_8a_10_owner_account_exists_and_its_password_is_private(forge, settings):
    assert forge.check_sudo(f"stat -c '%a %U:%G' {FORGE_DIR}/owner-credentials").stdout.strip() == "600 root:root"
    credentials = forge.check_sudo(f"cat {FORGE_DIR}/owner-credentials").stdout
    assert f"user: {settings.admin_user}\n" in credentials
    password = re.search(r"^password: (\S+)$", credentials, re.MULTILINE).group(1)
    # The administrator cannot read the file without sudo, and the password
    # must not be in the journal.
    assert forge.run(f"cat {FORGE_DIR}/owner-credentials").returncode != 0
    journal = forge.check_sudo("journalctl --no-pager -u quarry-forgejo-setup.service -u forgejo.service").stdout
    assert password not in journal
    # The command runs as the forgejo user, because Forgejo stops for any other
    # user. The home directory of the administrator has mode 0700, so the
    # command must not start there.
    users = forge.check_sudo(
        f"-u forgejo sh -c 'cd /tmp && /usr/bin/forgejo admin user list --config {FORGE_DIR}/app.ini "
        f"--work-path {FORGE_DIR}' 2>/dev/null", timeout=60).stdout
    assert re.search(rf"^\d+\s+{re.escape(settings.admin_user)}\s+\S+\s+true\s+true\b", users, re.MULTILINE), users


def test_8a_11_second_setup_run_changes_nothing(forge):
    before = forge_state(forge)
    forge.check_sudo("systemctl restart quarry-forgejo-setup.service", timeout=120)
    assert forge.check("systemctl is-active quarry-forgejo-setup.service").stdout.strip() == "active"
    assert forge_state(forge) == before


# Step 8b: the power control of USB hubs. The test machine has a virtual USB
# controller, and its root hubs stand in for the hubs on the passthrough card.
# The test cannot switch the power of a port: a root hub of QEMU has no
# switching.

def test_8b_01_hub_devices_belong_to_plugdev(guest_a):
    # The first bus is the USB 2.0 side of the virtual controller.
    assert guest_a.check("stat -c '%G %a' /dev/bus/usb/001/001").stdout.split() == ["plugdev", "660"]


def test_8b_02_claude_can_use_a_hub(guest_a, settings):
    # /usr/sbin is not in the PATH of a normal user, so give the full path. A
    # hub that the account cannot open does not show in the output.
    result = check_as_claude(guest_a, settings, "/usr/sbin/uhubctl")
    assert "Current status for hub" in result.stdout, result.stdout


def test_8b_02a_hub_rules_file_is_valid(guest_a):
    guest_a.check("udevadm verify /etc/udev/rules.d/60-quarry-usb-hub.rules")


def test_8b_02b_port_switch_files_belong_to_plugdev(guest_a, settings):
    # Kernel 6.0 and later: uhubctl writes the file "disable" of a port. The
    # ports of a hub are below the interface of the hub driver. A virtual root
    # hub has the files only when the kernel finds that its ports can switch
    # power, so the test skips when there is none. The real hubs are in check
    # 3a.10 of test/manual/real-host.md.
    files = guest_a.check("ls /sys/bus/usb/devices/1-0:1.0/*-port*/disable 2>/dev/null; true").stdout.split()
    if not files:
        pytest.skip("the virtual hub has no port that switches power")
    for file in files:
        assert guest_a.check(f"stat -c '%G %a' {file}").stdout.split() == ["plugdev", "660"], file
        assert check_as_claude(guest_a, settings, f"test -w {file}").returncode == 0


def test_8b_03_other_usb_devices_stay_closed(guest_a, settings):
    # The rule is for hubs only. The virtual tablet (0627:0001) is not a hub, so
    # its node keeps the group and the mode of udev: no write access for the
    # Claude account.
    node = guest_a.check(r"lsusb -d 0627:0001 | sed -E 's|Bus ([0-9]+) Device ([0-9]+).*|/dev/bus/usb/\1/\2|'").stdout.strip()
    assert node.startswith("/dev/bus/usb/"), node
    assert guest_a.check(f"stat -c %G {node}").stdout.strip() == "root"
    assert check_as_claude(guest_a, settings, f"test ! -w {node}").returncode == 0


# Step 9: reboot of the first machine

@pytest.fixture(scope="module")
def before_reboot(guest_a, settings, forge):
    check_as_claude(guest_a, settings, f"echo marker > {CONFIG_DIR}/marker")
    return {"key": guest_a.check_sudo(f"ssh-keygen -lf {HOST_KEY}.pub").stdout, "forge": forge_state(guest_a)}


@pytest.fixture(scope="module")
def after_reboot(guest_a, before_reboot):
    """The reboot is a prerequisite and not a check, so a failed reboot makes
    the tests of this step error and cannot make them pass."""
    guest_a.reboot()
    return before_reboot


def test_9_01_host_key_is_kept(guest_a, after_reboot):
    assert guest_a.check_sudo(f"ssh-keygen -lf {HOST_KEY}.pub").stdout == after_reboot["key"]


def test_9_02_config_dir_is_kept(guest_a, settings, after_reboot):
    assert check_as_claude(guest_a, settings, f"cat {CONFIG_DIR}/marker").stdout.strip() == "marker"


def test_9_03_no_failed_units(guest_a, after_reboot):
    assert failed_units(guest_a) == []


def test_9_04_forge_keeps_its_secrets_and_owner(guest_a, after_reboot):
    wait_for_forge(guest_a)
    assert forge_state(guest_a) == after_reboot["forge"]


# Step 10: a reset of the system disk. The new machine has a new overlay and
# the same data disk.

@pytest.fixture(scope="module")
def forge_before_reset(guest_a, after_reboot):
    return forge_state(guest_a)


@pytest.fixture(scope="module")
def after_reset(guest_a, settings, make_vm, guest_image, after_reboot, forge_before_reset):
    check_as_claude(guest_a, settings, "echo marker > ~/home-marker")
    key = guest_a.check_sudo(f"ssh-keygen -lf {HOST_KEY}.pub").stdout
    guest_a.check("sync")
    guest_a.stop()
    machine = make_guest(make_vm, guest_image, "guest-reset", guest_a.data_disk)
    with machine.running():
        yield machine, key


def test_10_01_host_key_survives_a_reset(after_reset):
    machine, key = after_reset
    assert machine.check_sudo(f"ssh-keygen -lf {HOST_KEY}.pub").stdout == key


def test_10_02_config_dir_survives_a_reset(after_reset, settings):
    machine, _ = after_reset
    assert check_as_claude(machine, settings, f"cat {CONFIG_DIR}/marker").stdout.strip() == "marker"


def test_10_03_home_directory_does_not(after_reset, settings):
    machine, _ = after_reset
    assert as_claude(machine, settings, "test -e ~/home-marker").returncode != 0


def test_10_04_forge_survives_a_reset(after_reset, forge_before_reset):
    # The new overlay has the package files only. The configuration, the
    # secrets, and the owner are on the data disk, and the setup must keep them.
    machine, _ = after_reset
    wait_for_forge(machine)
    assert forge_state(machine) == forge_before_reset


# Step 11: no data disk. The guest must not make host keys on the overlay, and
# Claude Code must not keep its login there. So sshd does not start, and the
# console stays usable.

def test_11_01_no_login_without_the_data_disk(guest_nodata):
    deadline = time.monotonic() + BOOT_TIMEOUT
    while "login:" not in guest_nodata.serial_text():
        assert time.monotonic() < deadline, "the guest did not reach a login prompt without its data disk"
        time.sleep(3)
    assert guest_nodata.run("true", timeout=30).returncode == 255
