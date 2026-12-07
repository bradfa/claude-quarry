# Local forge in the guest

This page is a draft. It describes a Forgejo server in the guest, so that the
owner can review the work of Claude, and so that agents can coordinate through
issues and pull requests. The server serves the loopback interface only. The
owner reaches it through an SSH tunnel.

State of 2026-12-07: the recipe, the overlay files, and the setup script are
written. The pieces of the setup script and the configuration ran with the real
Forgejo 17.0.2 binary in a test directory. The image build and the tests in a
real guest have not run yet. The client `fj` and the token for Claude are not
done.

## Decisions

| Topic | Decision | Note |
| --- | --- | --- |
| Server | Forgejo, from the `forgejo-sqlite` package. | No Debian package exists. See Server install. |
| Client | `fj`, the community Forgejo client. | Open: no apt repository and no Debian package for trixie. See Client install. |
| Release line | `stable` (Forgejo 17.0.x). | The owner decided this on 2026-12-04. The `lts` line is 15.0.x. See Server install. |
| Data | `/data/forgejo` on the data disk. | The owner decided this on 2026-12-04. A re-image of the guest loses it, so the owner wants a backup and restore process. See Backup. |
| Updates | The repository is not in `unattended-upgrades`. An update is a rebuild, or an `apt` run by the administrator. | The owner agreed on 2026-12-04. |
| Owner account | The setup at the first boot makes it, with a random password in a root-only file. | The owner decided this on 2026-12-04. See Setup at boot. |
| Network | The server binds to `127.0.0.1` only. The owner uses `ssh -L 3000:127.0.0.1:3000` through the guest alias. | The owner decided on 2026-12-04 to start with this, and to look at other ways later. The tunnel is not tested. |
| Git transport | HTTP on the loopback interface with a token. The built-in SSH server of Forgejo stays off. | One service less to secure. |
| Accounts | One account for the owner and a separate account for Claude. | The owner decided this. The Claude account is not made yet. |
| Merge rights | Only the owner account can merge into the protected branches. | Claude pushes topic branches and opens pull requests. Not set up yet. |
| Token | Open. See Credentials. | |

## Server install

- Debian trixie has no `forgejo` package. The Forgejo project documents two
  install methods: the binary, and Docker. It links packages of other people
  from its list of third-party resources.
- The `forgejo-deb` project of the `forgejo-contrib` community (not the Forgejo
  project itself) publishes an apt repository on the server of the Forgejo
  project: `https://code.forgejo.org/api/packages/apt/debian`. The suites are
  `lts` and `stable`, the component is `main`, and the architectures are
  `amd64` and `arm64`. The README names Debian 13 (trixie) or later.
- The package `forgejo-sqlite` uses SQLite, so it needs no database server.
  `forgejo-common` comes with it.
- The `Release` files of both suites have the origin and label
  `Forgejo: Beyond coding. We forge.`, and the codenames `lts` and `stable`
  (read on 2026-12-03). The value has spaces and a colon, so the pin matches the
  host name of the repository (`Pin: origin code.forgejo.org`). Not tested with
  apt yet.
- The pin file `/etc/apt/preferences.d/forgejo` gives `forgejo-sqlite` and
  `forgejo-common` priority 500, and blocks every other package of the
  repository (`forgejo`, `forgejo-bin`, and `forgejo-lts-hold` conflict with
  them). Without the pin, the repository could replace a package of Debian.
- The index and the two packages were checked on 2026-12-04. The `InRelease`
  file has a good signature from the key below. The SHA-256 values of the
  `Packages` indexes match the signed `InRelease` file, and the SHA-256 values
  of the two `.deb` files match the indexes.
- `forgejo-sqlite` has only `/usr/bin/forgejo`. `forgejo-common` has the unit
  `forgejo.service`, an empty `/etc/forgejo/app.ini`, and the templates and
  assets in `/usr/share/forgejo` (the path is built into the binary). The
  `preinst` of `forgejo-common` makes the system user and group `forgejo` with
  the home `/var/lib/forgejo`. The `postinst` runs `systemctl restart` and
  `enable`, each with `|| true`, so it does not fail in a chroot.
- The package default is an empty `app.ini`. With it, Forgejo listens on
  `0.0.0.0:3000` and serves the install page (seen with 17.0.2 in a test
  directory). Anyone who can reach the guest could then make the first
  administrator. The image ships its own configuration for this reason (see
  Setup at boot).
- The `lts` line is 15.0.12 and the `stable` line is 17.0.2 (the Forgejo
  documentation, 2026-12-03). The README of `forgejo-deb` lists 16.0.x and
  15.0.x as supported, and it does not list 17.0.x yet. The owner chose
  `stable` on 2026-12-04, so the support table of the README is behind the
  choice. Watch for a problem that the table would have warned about.
- Updates: the `NEWS` file of the package says that an upgrade can move to a
  new major version, and that the owner must read the release announcement
  first. The `stable` suite holds every version, so apt follows the newest one.
  A daily `unattended-upgrades` run could therefore change the major version of
  a service that has a database, while Claude works. The image has no origin
  line for this repository, so the daily job leaves it alone. A new version
  needs a rebuild of the image, or an `apt` run by the administrator.

### Signing key

The repository README does not list a fingerprint, and the image build must
not trust a key that it only downloaded. The build stops unless the key file
holds exactly the primary key below.

| Item | Value |
| --- | --- |
| Source | `https://code.forgejo.org/api/packages/apt/debian/repository.key` |
| Primary key | `FCB7074C127F728604CBB4DD10060884EE42C833` (RSA 2048, created 2025-10-27, no expiry) |
| Subkey (encryption) | `D4734530E2DEEF915015A11ECD54817140A274B5` |
| User ID | `(Debian Registry)` |
| SHA-256 of the file | `834cfad7f78b91939a961db7c631a891a7083a5de3d11aee20665ecec286e814` |
| First seen | 2026-12-03, through the web fetch tool of Claude Code, and not through a direct download |
| Verified again | 2026-12-04, through the same web fetch tool. The SHA-256, both fingerprints, and the user ID matched. |
| Direct download | 2026-12-04, with `curl` from the machine of the owner, outside the web fetch tool. The SHA-256 matched. |

- The user ID is the generic name that the package registry of Forgejo gives
  to its signing key. The match of a fingerprint shows that the key is the
  same key. It does not show who published the packages. Whether the registry
  uses one key for all owners on the server, or one key for each owner, is
  not checked.
- Three downloads on two days, by two paths, gave the same file (the same
  SHA-256, so the same fingerprint). The key is stable, and it does not come
  from a path that only the fetch tool saw. The key still has no second source
  from the maintainers: ask the maintainers of `forgejo-deb` to publish the
  fingerprint.
- The build step checks the fingerprint, in the same way as the step of `gh`.
  Change it only after a new verification.

## Setup at boot

The base image is read-only and shared, and the data disk is per guest. So the
secrets and the owner account cannot be in the image. The unit
`quarry-forgejo-setup.service` runs `/usr/sbin/quarry-forgejo-setup` as root
at each boot, before `forgejo.service`. Each run does only the steps that are
not done yet.

- The script makes `/data/forgejo` with mode 0750 for the user `forgejo`. The
  Claude account is not in that group, so it cannot read the configuration, the
  database, or the repositories.
- The script writes `/data/forgejo/app.ini` (mode 0600) from the template
  `/usr/share/quarry/forgejo/app.ini.in`, with three secrets that
  `forgejo generate secret` makes. The file is written once and never again.
- The configuration binds `127.0.0.1:3000`, locks the installer
  (`INSTALL_LOCK`), turns off registration, requires a sign-in to view
  anything, turns off the SSH server, Gravatar, and Actions, and uses SQLite
  in `/data/forgejo/data`. In a test directory with the real binary, the server
  listened on `127.0.0.1:3000` only, a request to the API without a login got
  403, `/install` redirected to the sign-in page, and a sign-up was refused.
- The script runs `forgejo migrate` at each boot. It does nothing when the
  database is current.
- The script makes the owner account once. The name is the administrator
  account of the build (`ADMIN_USER`), and the email is
  `<name>@<guest name>.localdomain`. The password is random, and the script
  writes it to `/data/forgejo/owner-credentials` (mode 0600, owned by root).
  The administrator reads it with `sudo`. The script does not print the
  password. Forgejo asks for a new password at the first login, so the file
  keeps the old one.
- If the account exists but the file is missing (an interrupted run), the next
  run fails because the account exists. Reset the password with
  `forgejo admin user change-password`.
- The drop-in `/etc/systemd/system/forgejo.service.d/10-quarry.conf` changes
  the paths of the package unit to the data disk. The service does not start
  without the data disk, and it does not start if the setup failed.
- Forgejo stops if the user that runs it is not the `RUN_USER` of the
  configuration, so the script runs every Forgejo command as `forgejo`.

## Backup

The data disk holds the only copy of the forge. A re-image of the guest, or a
re-image of the host with a restore of the guest, loses it. The owner decided
on 2026-12-04 that this must not happen by accident. The backup and restore
process is not designed yet. It must keep the data off the data disk, because
a bad disk or a prompt injection must not reach the backup, and it must give a
consistent copy of the SQLite database. Options to compare: `forgejo dump`, a
snapshot of the data disk from the host, or a copy of the directory after a
stop of the service.

## Client install

`fj` (`codeberg.org/forgejo-contrib/forgejo-cli`) is the community client for
Forgejo. It is not the project client, because the Forgejo documentation says
that user CLIs are separate from the `forgejo` server binary. The repository
had a commit on 2026-11-25.

- Debian has `forgejo-cli` 0.3.0-9 in unstable only. It is not in testing, and
  its build dependencies cannot be installed. Debian trixie has no package.
- The repository has no apt repository. Its README says that prebuilt
  `x86_64` Linux binaries are on the releases page.
- Options:
  1. Download a pinned release binary in the build, and check a SHA-256 value
     that is written in the recipe. Not checked: whether the releases have
     signatures or checksum files.
  2. Build with `cargo install --locked` in the image build. This needs Rust
     in the build, and the crates come from crates.io.
  3. Wait for the Debian package.
- No option updates automatically. A new version needs a rebuild.
- `fj` is for Forgejo. Gitea has its own client. Do not use `fj` against Gitea
  servers (not tested).

## Credentials

The guest holds no credentials today (see `claude-code.md`, Decisions). The
local forge changes this row, and the change is limited to the local forge.

- The forge listens on the loopback interface, so a token for it is of no use
  outside the guest.
- The Claude account can read any file that it owns, and so a prompt injection
  can read the token. The damage is limited to the content of the forge. The
  owner protects the branches and reviews each merge.
- Patterns to compare: a token in a file with mode 0600 on the data disk, or a
  root-owned helper that holds the token and offers narrow commands. The
  second pattern needs more work. Choose one before the build.
- Give the token the smallest scope that Forgejo allows: the repository
  and issue scopes of the Claude account, and no administration scope. The
  owner can revoke it from the web interface.
- Keep the token out of the managed `CLAUDE.md`, because that file goes into
  every prompt and every transcript.

## Push rule

Today a push fails because the guest holds no git credential. With a forge,
the managed auto mode rules must allow a push to the local forge and to no
other place. The rule text would say: push only to the local forge at the
loopback address; never push to another URL; never add or change a remote.
The rule needs the final address and port.

## Tests

The tests are in step 9 of `test/test_guest_image.py`. They need a built guest.

- The server package is installed, and `forgejo --version` shows 17.0.2 or
  newer.
- The repository key has the recorded fingerprint, and the pin limits the
  repository to the two packages.
- The repository has no origin line for `unattended-upgrades`.
- The setup unit and `forgejo.service` are active, and the setup made the
  configuration with mode 0600.
- The server listens on `127.0.0.1:3000` only.
- A request without a login does not show the install page, and a sign-up is
  refused.
- The Claude account cannot read `/data/forgejo`, and cannot read the file
  with the credentials of the owner.
- The owner account exists, and the credentials file has the right mode and
  owner.
- A second run of the setup script changes nothing.
- Later: an authenticated request of the Claude account works, the Claude
  account cannot merge into a protected branch, and `fj` runs.

## Open points

- Ask the maintainers of `forgejo-deb` to publish the key fingerprint.
- Build the image and run the tests in a real guest. Check in the build log
  that the `postinst` of the package does not fail in the chroot, and that
  `forgejo.service` is enabled. Check that the pin works with apt.
- Choose the install method of `fj`.
- Choose the token pattern, and update the Credentials row in `claude-code.md`.
- Design the backup and restore process (see Backup).
- Decide whether to turn on more hardening in the unit. The package unit has
  none.
- Write the auto mode push rule when the address is final.
- Test the SSH tunnel from the daily machine of the owner. The owner may look
  at other ways to reach the forge later, and the host has no bridge to the
  guest.
