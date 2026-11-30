#!/usr/bin/env bash
# Run the image tests in QEMU. Run test/run.sh -h for the usage, and see
# test/README.md for the details.
#
# The script does not build images. The tests read the settings of the images
# from the file that BUILD_CONF names, so the default here is the test file and
# not image/build.conf. Otherwise a missing BUILD_CONF would test with the
# personal settings.

set -euo pipefail

test_dir=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
repo_dir=$(dirname "$test_dir")

# The order of the help text.
suites=(host installer enroll-keys guest-setup guest-image)
declare -A files=(
    [host]=test_host_image.py
    [installer]=test_installer.py
    [enroll-keys]=test_enroll_keys.py
    [guest-setup]=test_guest_setup.py
    [guest-image]=test_guest_image.py
)
declare -A about=(
    [host]="The host image"
    [installer]="The USB installer. It writes the host image to a disk and boots it"
    [enroll-keys]="The Secure Boot key enrollment script of the host image"
    [guest-setup]="libvirt, the network, quarry-guest, and the firewall on the host.
                Needs the guest image and nested KVM"
    [guest-image]="The guest image"
)

die() {
    echo "run.sh: $*" >&2
    exit 1
}

usage() {
    local suite
    cat <<'EOF'
Usage: test/run.sh [-h] [SUITE...] [-- PYTEST_ARGS...]

Run the image tests in QEMU. With no SUITE, run all suites.

Suites:
EOF
    for suite in "${suites[@]}"; do
        printf '  %-13s %s\n' "$suite" "${about[$suite]}"
    done
    cat <<'EOF'

PYTEST_ARGS go to pytest. For example, run one test, or stop at the first
failure:
  test/run.sh host -- -k test_4_03
  test/run.sh -- -x

The tests do not build images. Build them with the test settings in
test/test.conf. Run these commands in the top directory of the repository.
Make the test key once:
  mkdir -p image/build
  ssh-keygen -t ed25519 -N '' -C quarry-test -f image/build/test-key
Build all images, or only the images that changed:
  BUILD_CONF=test/test.conf image/build.sh
  BUILD_CONF=test/test.conf image/build.sh host installer
The installer carries the host image, so build both after a change of the
host recipe.

Results: image/build/junit.xml for all suites, image/build/junit-SUITE.xml
for some suites. Logs: image/build/test-logs/.

Environment: BUILD_CONF names another settings file. A setting such as
SUDO_MODE overrides the file, for the build and for the tests. The
QUARRY_TEST_* variables are in test/README.md.
EOF
}

selected=()
while (($#)); do
    case $1 in
        -h | --help)
            usage
            exit 0
            ;;
        --)
            shift
            break
            ;;
        -*) die "unknown option: $1. Put pytest options after --" ;;
        *)
            [[ -v files[$1] ]] || die "unknown suite: $1. See test/run.sh -h"
            selected+=("$1")
            ;;
    esac
    shift
done

cd "$repo_dir"

export BUILD_CONF=${BUILD_CONF:-test/test.conf}
[[ -r $BUILD_CONF ]] || die "cannot read $BUILD_CONF"

if ((${#selected[@]} == 0)); then
    targets=(test)
    junit=image/build/junit.xml
else
    targets=()
    for suite in "${selected[@]}"; do
        targets+=("test/${files[$suite]}")
    done
    junit=image/build/junit-$(IFS=-; echo "${selected[*]}").xml
fi

if [[ ! -x test/.venv/bin/python ]]; then
    echo "run.sh: making the venv test/.venv"
    python3 -m venv --system-site-packages test/.venv
fi

exec test/.venv/bin/python -m pytest "${targets[@]}" -v --junitxml="$junit" "$@"
