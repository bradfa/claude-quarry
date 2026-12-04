# Local forge in the guest

This page is a draft of 2026-12-03. Nothing on it is built or tested. It
describes a Forgejo server in the guest, so that the owner can review the work
of Claude, and so that agents can coordinate through issues and pull requests.
The server serves the loopback interface only. The owner reaches it through an
SSH tunnel.

## Decisions

These are proposals. The owner has not decided them yet, except where a note
says so.

| Topic | Proposal | Note |
| --- | --- | --- |
| Server | Forgejo, from the `forgejo-sqlite` package. | No Debian package exists. See Server install. |
| Client | `fj`, the community Forgejo client. | No apt repository and no Debian package for trixie. See Client install. |
| Release line | `stable` (Forgejo 17.0.x). | The owner decided this on 2026-12-04. The `lts` line is 15.0.x. See Server install. |
| Network | The server binds to `127.0.0.1` only. The owner uses `ssh -L 3000:127.0.0.1:3000` through the guest alias. | The tunnel is not tested. |
| Git transport | HTTP on the loopback interface with a token. The built-in SSH server of Forgejo stays off. | One service less to secure. |
| Accounts | One account for the owner and a separate account for Claude. | The owner decided this. |
| Merge rights | Only the owner account can merge into the protected branches. | Claude pushes topic branches and opens pull requests. |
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
  (read on 2026-12-03). The value has spaces and a colon. A pin on the
  repository host (`Pin: origin code.forgejo.org`) is simpler than a pin on the
  origin string, and `unattended-upgrades` can match on `site=`. Test both in
  the guest.
- Pin the repository to the `forgejo*` packages, in the same way as the pin
  file of `gh` (see `claude-code.md`). Without the pin, the repository could
  replace a package of Debian.
- The `lts` line is 15.0.12 and the `stable` line is 17.0.2 (the Forgejo
  documentation, 2026-12-03). The README of `forgejo-deb` lists 16.0.x and
  15.0.x as supported, and it does not list 17.0.x yet. The owner chose
  `stable` on 2026-12-04, so the support table of the README is behind the
  choice. Watch for a problem that the table would have warned about.
- Updates: a daily `unattended-upgrades` run could update a service that has a
  database, while Claude works. The proposal is to leave the repository out of
  `unattended-upgrades`, and to rebuild the image for a new version.

### Signing key

The repository README does not list a fingerprint, and the image build must
not trust a key that it only downloaded. The record below is a first sighting.
It is not verified yet.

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

- The server package is installed, and `forgejo --version` runs.
- The repository key has the recorded fingerprint, and the pin limits the
  repository to `forgejo*` packages (see tests 6.9 and 6.10 of
  `test_guest_image.py` for the pattern of `gh`).
- The server listens on `127.0.0.1` only. No other socket is open.
- The Claude account cannot read the admin configuration and the database.
- An unauthenticated request for a private repository fails, and an
  authenticated request of the Claude account succeeds.
- The Claude account cannot merge into a protected branch.
- `fj` runs, and its version matches the pinned version.

## Open points

- Ask the maintainers of `forgejo-deb` to publish the key fingerprint.
- Choose the install method of `fj`.
- Choose the token pattern, and update the Credentials row in `claude-code.md`.
- Decide where the forge data lives (the data disk, or the overlay), and what
  happens to it when the guest is reset or rebuilt.
- Decide how the server starts (`systemd` unit of the package), and whether
  the data setup unit must make its directories first.
- Write the auto mode push rule when the address is final.
- Test the SSH tunnel from the daily machine of the owner.
