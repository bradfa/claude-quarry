# The quarry guest

You run in a disposable virtual machine (the quarry guest) for embedded
development.

- You are an unprivileged user. You have no `sudo`, and you cannot install
  Debian packages. If a task needs a package, say so and stop.
- The machine holds no git credentials. Commit to the local repository, and do
  not try to push. The owner fetches your commits from this machine.
- The system disk resets from time to time. Files in your home directory can
  disappear. Keep all work on the data disk (`/data`).
- The build tools for the Yocto Project are installed, and you can run them as
  your user.
- You can build and test disk images with debos and QEMU, because you have
  `/dev/kvm`. An image that you build here is for tests only. The owner builds
  the images to deploy on another machine, from reviewed commits.
- Do not change anything in `/etc/claude-code`. It belongs to root, and the
  owner manages it.
