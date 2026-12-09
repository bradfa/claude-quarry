"""Tests of the guest setup on the host image: libvirt, the quarry network, the
quarry-guest command, and the firewall of the guest traffic.

The tests boot the host image in QEMU, as the other tests do. Run only this
file with:

    test/run.sh guest-setup
"""

import re
import shlex
import time

import pytest

from helpers import failed_units

PACKAGES = ("libvirt-daemon-system", "libvirt-clients", "qemu-system-x86", "qemu-utils", "ovmf", "nftables")
# virtlockd.service is in libvirt-daemon-lock, which the image does not install.
LIBVIRT_UNITS = ("libvirtd.service", "virtlogd.service", "libvirt-guests.service")
VIRSH = "virsh -c qemu:///system"
NETWORK = "quarry"
BRIDGE = "virbr-quarry"
IMAGES_DIR = "/var/lib/libvirt/images"
GUEST_ADDRESS = "10.250.0.10"
PCI_LIST = "/etc/quarry/guest-pci-devices"

# The test host gets the guest image as a second, read-only disk, and
# quarry-guest uses it as the base image of the guest. Virtio drives get their
# names in the order of the command line, so the disk of the host stays vda.
# A disk that is made with -device gets a lower PCI slot, and then the firmware
# boots the guest image instead of the host.
BASE_DISK = "/dev/vdb"

# The login goes from the test host to the guest, with the agent of the test.
# The guest is a new machine each time, so its host key is not checked.
SSH = ("ssh -o BatchMode=yes -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null "
       "-o LogLevel=ERROR -o ConnectTimeout=10")
# The guest runs inside a virtual machine that runs in a virtual machine.
GUEST_BOOT_TIMEOUT = 900


@pytest.fixture(scope="module")
def host(make_vm, host_image, guest_image):
    machine = make_vm("setup-host", host_image, resize="100G", memory=4096)
    # The virtual IOMMU gives each PCI device an IOMMU group, and the USB
    # controller is a device that the guest may have. quarry-guest does not give
    # a device without a group to the guest. The caching mode is the one that VFIO
    # needs in a nested guest. Neither device is a disk, so the disk order
    # above stays.
    machine.extra_args = ["-drive", f"if=virtio,format=raw,readonly=on,file={guest_image}",
                          "-device", "intel-iommu,caching-mode=on", "-device", "qemu-xhci"]
    with machine.running():
        yield machine


def wait_for_output(machine, command, text, timeout=120):
    """Run a command as root until its output has the text. Return the output.
    Libvirt starts the autostart network a few seconds after the boot."""
    deadline = time.monotonic() + timeout
    while True:
        result = machine.sudo(command)
        if result.returncode == 0 and text in result.stdout:
            return result.stdout
        if time.monotonic() > deadline:
            raise AssertionError(f"'{command}' did not show '{text}' in {timeout} s\n"
                                 f"return code: {result.returncode}\nstdout: {result.stdout}\nstderr: {result.stderr}")
        time.sleep(3)


def guest_run(machine, settings, user, command, timeout=60):
    """Run a command in the guest. Return the finished process."""
    return machine.run(f"{SSH} {user}@{settings.guest_name} {shlex.quote(command)}",
                       forward_agent=True, timeout=timeout)


def guest_check(machine, settings, user, command, timeout=60):
    result = guest_run(machine, settings, user, command, timeout)
    assert result.returncode == 0, (
        f"'{command}' in the guest returned {result.returncode}\nstdout: {result.stdout}\nstderr: {result.stderr}")
    return result


def wait_for_guest(machine, settings, timeout=GUEST_BOOT_TIMEOUT):
    """Wait until a login to the guest works."""
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        last = guest_run(machine, settings, settings.admin_user, "true", timeout=30)
        if last.returncode == 0:
            return
        time.sleep(5)
    state = machine.sudo(f"{VIRSH} domstate {settings.guest_name}").stdout.strip()
    raise AssertionError(f"No login to the guest in {timeout} s. The state of the guest is '{state}'. "
                         f"Last SSH error: {last.stderr if last else None}")


# Step 1: libvirt in the image

def test_1_01_packages_installed(host):
    out = host.check("dpkg-query -W -f='${db:Status-Abbrev}${Package}\\n' " + " ".join(PACKAGES)).stdout
    lines = out.splitlines()
    assert sorted(lines) == sorted(f"ii {name}" for name in PACKAGES), lines


@pytest.mark.parametrize("unit", LIBVIRT_UNITS)
def test_1_02_units_wait_for_vmdata(host, unit):
    out = host.check(f"systemctl show -p RequiresMountsFor --value {unit}").stdout
    assert "/var/lib/libvirt" in out.split(), f"{unit} does not require the mount: {out!r}"


def test_1_03_libvirt_runs_with_qemu(host):
    out = host.check_sudo(f"{VIRSH} version").stdout
    assert "Running hypervisor: QEMU" in out, out


def test_1_04_state_is_on_vmdata(host):
    # The vmdata mount hides the directories that the package made. Libvirt
    # must make its own on the XFS file system, and not on the root.
    wait_for_output(host, "ls /var/lib/libvirt", "qemu")
    target = host.check_sudo("findmnt -no TARGET -T /var/lib/libvirt/qemu").stdout.strip()
    assert target == "/var/lib/libvirt"


def test_1_05_images_directory_exists_before_the_first_guest(host):
    # The README copies the base image here before "quarry-guest create" runs.
    # Step 3 is the first test that makes a guest, so this check runs first.
    # Libvirt makes the directory when it starts, a few seconds after the boot.
    wait_for_output(host, "stat -c '%U:%G %a' " + IMAGES_DIR, "root:root 755")
    target = host.check("findmnt -no TARGET -T " + IMAGES_DIR).stdout.strip()
    assert target == "/var/lib/libvirt"


# Step 2: the quarry network

def test_2_01_only_the_quarry_network_exists(host):
    wait_for_output(host, f"{VIRSH} net-list --name", NETWORK)
    names = host.check_sudo(f"{VIRSH} net-list --all --name").stdout.split()
    assert names == [NETWORK], names


def test_2_02_quarry_network_starts_at_boot(host):
    out = wait_for_output(host, f"{VIRSH} net-info {NETWORK}", "Autostart")
    assert re.search(r"Active:\s+yes", out), out
    assert re.search(r"Autostart:\s+yes", out), out
    assert re.search(r"Persistent:\s+yes", out), out


def test_2_03_bridge_has_the_gateway_address(host):
    # A bridge with no guest has no carrier, so its state is not checked.
    wait_for_output(host, f"ip -4 -br addr show {BRIDGE}", "10.250.0.1/24")


def test_2_04_libvirt_uses_nftables(host):
    # Libvirt makes its own nftables table for the network. The iptables
    # backend makes the tables "filter", "nat", and "mangle" instead.
    out = host.check_sudo("nft list tables").stdout
    assert "libvirt_network" in out, out
    assert "table ip filter" not in out, out


# Step 3: the quarry-guest command. The tests depend on their order: they make
# the guest, start it, reset it, and stop it.

def test_3_01_command_and_name(host, settings):
    host.check("test -x /usr/sbin/quarry-guest")
    assert host.check("cat /etc/quarry/guest-name").stdout.strip() == settings.guest_name
    fields = host.check(f"getent hosts {settings.guest_name}").stdout.split()
    assert fields[0] == GUEST_ADDRESS, fields


def test_3_01a_messages_say_to_use_sudo(host):
    # /usr/sbin is not in the PATH of a normal user, so give the full path.
    assert "Usage: sudo quarry-guest" in host.check("/usr/sbin/quarry-guest --help").stdout
    result = host.run("/usr/sbin/quarry-guest status")
    assert result.returncode != 0
    assert "use sudo" in result.stderr, result.stderr


# Runs the completion function of the command in LINE (argument 1) and prints
# the candidates. A trailing space in LINE means an empty last word. The script
# loads the completion files by hand, because the lazy loader needs an
# interactive shell.
COMPLETE_SCRIPT = r"""
source /usr/share/bash-completion/bash_completion
source /usr/share/bash-completion/completions/quarry-guest
line=$1
read -r -a COMP_WORDS <<<"$line"
[[ $line == *" " ]] && COMP_WORDS+=("")
COMP_LINE=$line
COMP_POINT=${#line}
COMP_CWORD=$((${#COMP_WORDS[@]} - 1))
COMPREPLY=()
complete -p "${COMP_WORDS[0]}" &>/dev/null || source "/usr/share/bash-completion/completions/${COMP_WORDS[0]}"
fn=$(complete -p "${COMP_WORDS[0]}" | sed -n 's/.*-F \([^ ]*\) .*/\1/p')
"$fn" "${COMP_WORDS[0]}" "${COMP_WORDS[COMP_CWORD]}" "${COMP_WORDS[COMP_CWORD - 1]}"
printf '%s\n' "${COMPREPLY[@]}"
"""


def complete(host, line):
    out = host.check(f"bash -c {shlex.quote(COMPLETE_SCRIPT)} bash {shlex.quote(line)}").stdout
    return out.split()


@pytest.mark.parametrize("line, expected", [
    ("quarry-guest st", ["start", "status", "stop"]),
    ("quarry-guest create --", ["--base", "--data-size", "--memory", "--pci", "--vcpus"]),
    ("quarry-guest start --", ["--pci"]),
    ("quarry-guest reset --", ["--base"]),
    ("quarry-guest stop --", ["--timeout"]),
    ("quarry-guest reset --base /etc/quarry/guest-n", ["/etc/quarry/guest-name"]),
    ("sudo quarry-guest st", ["start", "status", "stop"]),
    ("sudo quarry-guest reset --b", ["--base"]),
])
def test_3_01b_completion(host, line, expected):
    assert sorted(complete(host, line)) == expected


def test_3_01c_completion_matches_the_usage_text(host):
    usage = host.check("/usr/sbin/quarry-guest --help").stdout
    commands = set(re.findall(r"^  ([a-z]+)\b", usage, re.MULTILINE))
    options = set(re.findall(r"--[a-z-]+", usage))
    offered = set(complete(host, "quarry-guest ")) - {"help", "-h", "--help"}
    assert offered == commands, (offered, commands)
    offered_options = set()
    for command in commands:
        offered_options |= set(complete(host, f"quarry-guest {command} --"))
    assert offered_options == options, (offered_options, options)


def test_3_01d_pci_list_file_has_no_device_by_default(host):
    lines = host.check(f"cat {PCI_LIST}").stdout.splitlines()
    devices = [line for line in lines if line.strip() and not line.startswith("#")]
    assert devices == [], devices


@pytest.mark.parametrize("address, message", [
    ("02:00.9", "not a PCI address"),
    ("ff:00.0", "does not exist"),
])
def test_3_01e_create_checks_the_pci_devices_first(host, settings, address, message):
    result = host.sudo(f"quarry-guest create --base {BASE_DISK} --pci {address}")
    assert result.returncode != 0
    assert message in result.stderr, result.stderr
    assert host.sudo(f"{VIRSH} dominfo {settings.guest_name}").returncode != 0, "the guest is defined"
    assert host.sudo(f"ls {IMAGES_DIR}/{settings.guest_name}-system.qcow2").returncode != 0, "a disk file exists"


def test_3_02_create(host, settings):
    host.check_sudo(f"quarry-guest create --base {BASE_DISK} --memory 1024 --vcpus 1 --data-size 2")
    status = host.check_sudo("quarry-guest status").stdout
    assert "state: shut off" in status, status
    assert "base image: /dev/" in status, status
    label = host.check_sudo(f"blkid -s LABEL -o value {IMAGES_DIR}/{settings.guest_name}-data.img").stdout
    assert label.strip() == "data"


USB_CONTROLLER = re.compile(r"<controller type='usb'[^>]*>")


def usb_controllers(host, settings):
    xml = host.check_sudo(f"{VIRSH} dumpxml --inactive {settings.guest_name}").stdout
    return USB_CONTROLLER.findall(xml)


def test_3_02a_guest_has_no_virtual_usb_controller(host, settings):
    # Libvirt adds a qemu-xhci controller when the XML has none.
    controllers = usb_controllers(host, settings)
    assert len(controllers) == 1 and "model='none'" in controllers[0], controllers


def test_3_03_create_twice_fails(host):
    result = host.sudo(f"quarry-guest create --base {BASE_DISK}")
    assert result.returncode != 0
    assert "exists already" in result.stderr, result.stderr


def test_3_03a_status_has_no_pci_device(host):
    status = host.check_sudo("quarry-guest status").stdout
    assert "pci devices: none" in status, status


# The test host is a q35 machine. Its host bridge (00:00.0) and its SATA
# controller (00:1f.2) are always there.
@pytest.mark.parametrize("address, message", [
    ("02:00.9", "not a PCI address"),
    ("ff:00.0", "does not exist"),
    ("00:00.0", "is a bridge"),
    ("00:1f.2", "is a storage controller"),
])
def test_3_03b_start_refuses_a_device_that_the_guest_must_not_have(host, address, message):
    result = host.sudo(f"quarry-guest start --pci {address}")
    assert result.returncode != 0
    assert message in result.stderr, result.stderr
    assert "state: shut off" in host.check_sudo("quarry-guest status").stdout


def test_3_03c_start_refuses_the_card_of_the_default_route(host):
    interface = host.check(r"ip -o -4 route show default | sed -n 's/.* dev \([^ ]*\).*/\1/p' | head -n 1").stdout.strip()
    # The device link of a virtio interface ends in a virtio device. The PCI
    # device is the last PCI address in the path.
    address = host.check(f"readlink -f /sys/class/net/{interface}/device | grep -oE '[0-9a-f]{{4}}:[0-9a-f]{{2}}:[0-9a-f]{{2}}\\.[0-7]' | tail -n 1").stdout.strip()
    result = host.sudo(f"quarry-guest start --pci {address}")
    assert result.returncode != 0
    assert "default route" in result.stderr, result.stderr
    assert "state: shut off" in host.check_sudo("quarry-guest status").stdout


def test_3_04_start_and_log_in(host, settings):
    host.check_sudo("quarry-guest start")
    wait_for_guest(host, settings)
    for user in (settings.admin_user, settings.claude_user):
        assert guest_check(host, settings, user, "id -un").stdout.strip() == user
    claude = settings.claude_user
    assert guest_check(host, settings, claude, "hostname").stdout.strip() == settings.guest_name
    assert guest_check(host, settings, claude, "findmnt -no FSTYPE /data").stdout.strip() == "ext4"
    assert GUEST_ADDRESS in guest_check(host, settings, claude, "ip -4 -br addr show").stdout


def test_3_05_reset_keeps_the_data_disk(host, settings):
    claude, admin = settings.claude_user, settings.admin_user
    key = "cat /data/etc/ssh/ssh_host_ed25519_key.pub"
    key_before = guest_check(host, settings, admin, key).stdout
    guest_check(host, settings, claude, "echo kept > /data/claude-config/marker && echo gone > ~/marker")
    host.check_sudo("quarry-guest stop", timeout=240)
    assert "state: shut off" in host.check_sudo("quarry-guest status").stdout
    host.check_sudo("quarry-guest reset")
    host.check_sudo("quarry-guest start")
    wait_for_guest(host, settings)
    assert guest_check(host, settings, claude, "cat /data/claude-config/marker").stdout.strip() == "kept"
    assert guest_run(host, settings, claude, "test -e ~/marker").returncode != 0, "the home directory was not reset"
    assert guest_check(host, settings, admin, key).stdout == key_before, "the SSH host key changed"


def test_3_06_snapshot_copies_the_data_disk(host, settings):
    host.check_sudo("quarry-guest stop", timeout=240)
    copy = host.check_sudo("quarry-guest snapshot").stdout.strip()
    data = f"{IMAGES_DIR}/{settings.guest_name}-data.img"
    assert copy.startswith(f"{IMAGES_DIR}/{settings.guest_name}-data-"), copy
    sizes = [host.check_sudo(f"stat -c %s {path}").stdout.strip() for path in (data, copy)]
    assert sizes[0] == sizes[1], sizes
    assert host.check_sudo(f"blkid -s LABEL -o value {copy}").stdout.strip() == "data"


# The tests of the PCI list change the list file. They end with a stopped guest
# that has no PCI device, as step 4 needs it.

def set_pci_list(host, *lines):
    text = "".join(f"{line}\n" for line in lines)
    # The forwarded agent is for the agent mode of sudo.
    host.check(f"printf %s {shlex.quote(text)} | sudo tee {PCI_LIST} >/dev/null", forward_agent=True)


def usb_controller(host):
    """The PCI address of the virtual USB controller of the test host."""
    return host.check("lspci -D -d 1b36:000d").stdout.split()[0]


def test_3_07_the_list_file_puts_a_device_in_the_definition(host, settings):
    address = usb_controller(host)
    # The list file takes the short form of lspci and comments.
    set_pci_list(host, "# the USB controller", address.removeprefix("0000:"), "")
    # The nested guest may not start with a device, because the test host is a
    # virtual machine. The definition must have the device anyway.
    host.sudo("quarry-guest start", timeout=240)
    host.sudo(f"{VIRSH} destroy {settings.guest_name}")
    _, bus, rest = address.split(":")
    slot, function = rest.split(".")
    xml = host.check_sudo(f"{VIRSH} dumpxml --inactive {settings.guest_name}").stdout
    assert f"<address domain='0x0000' bus='0x{bus}' slot='0x{slot}' function='0x{function}'/>" in xml, xml
    assert "<hostdev mode='subsystem' type='pci' managed='yes'>" in xml, xml


def test_3_08_status_shows_the_device(host):
    address = usb_controller(host)
    status = host.check_sudo("quarry-guest status").stdout
    assert f"address {address}, IOMMU group " in status, status
    assert "in the definition of the guest: yes" in status, status


def test_3_09_a_list_without_devices_removes_the_device(host, settings):
    set_pci_list(host, "# no device")
    host.check_sudo("quarry-guest start")
    wait_for_guest(host, settings)
    xml = host.check_sudo(f"{VIRSH} dumpxml --inactive {settings.guest_name}").stdout
    assert "<hostdev" not in xml, xml
    assert "pci devices: none" in host.check_sudo("quarry-guest status").stdout
    # No USB bus: the guest has no virtual USB controller, and no passthrough
    # controller in this test.
    assert guest_check(host, settings, settings.claude_user, "ls /sys/bus/usb/devices 2>/dev/null; true").stdout.strip() == ""
    host.check_sudo("quarry-guest stop", timeout=240)
    assert "state: shut off" in host.check_sudo("quarry-guest status").stdout


def test_3_10_start_replaces_a_virtual_usb_controller(host, settings):
    # A guest that an older create made has the controller that libvirt adds.
    xml = host.check_sudo(f"{VIRSH} dumpxml --inactive {settings.guest_name}").stdout
    old = USB_CONTROLLER.search(xml).group(0)
    new = "<controller type='usb' index='0' model='qemu-xhci'/>"
    host.check(f"printf %s {shlex.quote(xml.replace(old, new))} > /tmp/usb-old.xml")
    host.check_sudo(f"{VIRSH} define /tmp/usb-old.xml")
    host.check("rm -f /tmp/usb-old.xml")
    controllers = usb_controllers(host, settings)
    assert "model='qemu-xhci'" in controllers[0], controllers
    host.check_sudo("quarry-guest start")
    host.check_sudo(f"{VIRSH} destroy {settings.guest_name}")
    controllers = usb_controllers(host, settings)
    assert len(controllers) == 1 and "model='none'" in controllers[0], controllers


# Step 4: the firewall of the guest traffic. The test host has the QEMU user
# network as its uplink. Its gateway, 10.0.2.2, stands in for a machine on the
# office LAN, and a dummy interface with the name tailscale0 stands in for the
# tailnet. The real LAN and tailnet are not testable here.
#
# Each block test has a control: the same probe must work while the firewall
# unit is stopped. Without the control, a probe could fail for another reason,
# for example because the test network has no route.

FIREWALL_UNIT = "quarry-firewall.service"
LAN_STAND_IN = "10.0.2.2"
# Each probe has its own exit code for "no answer". The SSH login to the guest
# fails with 255, so a broken login cannot look like a blocked probe.
PROBE_TCP = "timeout 5 bash -c '</dev/tcp/{address}/{port}'"
TCP_BLOCKED = 124  # timeout(1) stops the connect that gets no answer
PROBE_PING = "ping -c 1 -W 3 {address}"
PING_BLOCKED = 1  # ping(8) exit code for no reply
# A UDP datagram to a port with no listener gets an ICMP port unreachable from
# the host, and then the probe ends with 0. A dropped datagram gets no answer.
PROBE_UDP = (
    "python3 -c \"\n"
    "import socket, sys\n"
    "s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)\n"
    "s.settimeout(3)\n"
    "s.connect(('{address}', {port}))\n"
    "s.send(b'x')\n"
    "try:\n"
    "    s.recv(1)\n"
    "except ConnectionRefusedError:\n"
    "    pass\n"
    "except socket.timeout:\n"
    "    sys.exit(3)\n"
    "\"")
UDP_BLOCKED = 3
# One address in each blocked range that the guest can reach through its
# default route. The ranges 0.0.0.0/8, 127.0.0.0/8, and the multicast range
# never reach the forward chain from a guest ping. None of these is a real
# machine.
BLOCKED_ADDRESSES = ("10.99.99.99", "100.64.0.1", "169.254.7.7", "172.16.5.5", "192.0.0.8",
                     "192.168.254.254", "240.0.0.1")
# A public address that the test network answers. The probe uses the number, so
# it does not depend on DNS.
PUBLIC_ADDRESS = "1.1.1.1"


def counter_packets(machine, name):
    out = machine.check_sudo(f"nft list counter inet claude_guest {name}").stdout
    match = re.search(r"packets (\d+)", out)
    assert match, out
    return int(match.group(1))


def probe_blocked_by_firewall(machine, settings, probe, blocked_code):
    """Run a probe in the guest. It must work without the firewall and end with
    the code for "no answer" with it. The caller checks the counters."""
    claude = settings.claude_user
    machine.check_sudo(f"systemctl stop {FIREWALL_UNIT}")
    try:
        control = guest_run(machine, settings, claude, probe)
    finally:
        machine.check_sudo(f"systemctl start {FIREWALL_UNIT}")
    assert control.returncode == 0, (
        f"the control probe '{probe}' failed with no firewall\nstdout: {control.stdout}\nstderr: {control.stderr}")
    blocked = guest_run(machine, settings, claude, probe)
    assert blocked.returncode == blocked_code, (
        f"the firewall did not block '{probe}' in the expected way: exit code {blocked.returncode}, "
        f"not {blocked_code}\nstdout: {blocked.stdout}\nstderr: {blocked.stderr}")


def test_4_01_rules_are_loaded_and_work_beside_libvirt(host):
    host.check_sudo(f"systemctl is-active {FIREWALL_UNIT}")
    # The stock service starts with "flush ruleset". It would delete the tables
    # of libvirt and Tailscale.
    assert host.run("systemctl is-enabled nftables.service").stdout.strip() == "disabled"
    wait_for_output(host, "nft list tables", "libvirt_network")
    # A restart of libvirt and a reload of the rules must keep both tables.
    host.check_sudo("systemctl restart libvirtd.service")
    host.check_sudo(f"systemctl reload {FIREWALL_UNIT}")
    tables = host.check_sudo("nft list tables").stdout
    assert "table inet claude_guest" in tables, tables
    wait_for_output(host, "nft list tables", "libvirt_network")


def test_4_02_guest_boots_and_uses_the_network_under_the_firewall(host, settings):
    # The guest was stopped by the last test of step 3. The DHCP exchange of
    # this boot runs under the firewall.
    host.check_sudo("quarry-guest start")
    wait_for_guest(host, settings)
    claude = settings.claude_user
    assert GUEST_ADDRESS in guest_check(host, settings, claude, "ip -4 -br addr show").stdout
    guest_check(host, settings, claude, "getent hosts deb.debian.org")
    guest_check(host, settings, claude, "curl -sS -o /dev/null --max-time 20 http://deb.debian.org/", timeout=60)


def test_4_03_guest_reaches_a_public_address(host, settings):
    # The probe uses the number, so a DNS fallback in the guest cannot hide a
    # broken rule. It also shows that the en* rule lets the uplink through.
    guest_check(host, settings, settings.claude_user, PROBE_TCP.format(address=PUBLIC_ADDRESS, port=443))


def test_4_04_guest_cannot_reach_host_services(host, settings):
    # The SSH port of the host answers on every host address, so it shows
    # whether the input chain drops the traffic of the guest.
    host_lan = host.check("ip -4 route get 1.1.1.1 | sed -n 's/.* src \\([0-9.]*\\).*/\\1/p'").stdout.strip()
    assert host_lan, "the test host has no uplink address"
    for address in ("10.250.0.1", host_lan):
        probe_blocked_by_firewall(host, settings, PROBE_TCP.format(address=address, port=22), TCP_BLOCKED)
        # The control restarts the firewall unit, and with it the counters. So
        # the counter shows only the packets of the blocked probe.
        assert counter_packets(host, "host_input") > 0, address


def test_4_05_dns_is_open_on_the_bridge_address_only(host, settings):
    # The first probe is to the DNS port of another host address. The dnsmasq
    # of libvirt listens on the bridge address only, so the guest must reach
    # that address and no other.
    host_lan = host.check("ip -4 route get 1.1.1.1 | sed -n 's/.* src \\([0-9.]*\\).*/\\1/p'").stdout.strip()
    probe_blocked_by_firewall(host, settings, PROBE_UDP.format(address=host_lan, port=53), UDP_BLOCKED)
    assert counter_packets(host, "host_input") > 0
    guest_check(host, settings, settings.claude_user, "getent hosts deb.debian.org")


def test_4_06_guest_cannot_reach_the_lan(host, settings):
    probe_blocked_by_firewall(host, settings, PROBE_PING.format(address=LAN_STAND_IN), PING_BLOCKED)
    assert counter_packets(host, "private_ranges") > 0


@pytest.mark.parametrize("address", BLOCKED_ADDRESSES)
def test_4_07_every_blocked_range_is_dropped(host, settings, address):
    before = counter_packets(host, "private_ranges")
    result = guest_run(host, settings, settings.claude_user, PROBE_PING.format(address=address))
    assert result.returncode == PING_BLOCKED, (result.returncode, result.stdout, result.stderr)
    assert counter_packets(host, "private_ranges") - before == 1, address


def test_4_08_guest_traffic_leaves_only_through_the_uplink(host, settings):
    # The address is in a documentation range, so no other rule drops it.
    address = "198.51.100.7"
    # A crashed earlier run can leave the interface.
    host.sudo("ip link del tailscale0")
    host.check_sudo("ip link add tailscale0 type dummy")
    try:
        host.check_sudo("ip link set tailscale0 up")
        host.check_sudo(f"ip route add {address}/32 dev tailscale0")
        before = counter_packets(host, "not_uplink")
        before_ranges = counter_packets(host, "private_ranges")
        result = guest_run(host, settings, settings.claude_user, PROBE_PING.format(address=address))
        assert result.returncode == PING_BLOCKED, (result.returncode, result.stdout, result.stderr)
        assert counter_packets(host, "not_uplink") - before == 1
        assert counter_packets(host, "private_ranges") == before_ranges
    finally:
        host.check_sudo("ip link del tailscale0")


# Last, because the other tests start the services.

def test_9_01_no_failed_units(host):
    assert failed_units(host) == []
