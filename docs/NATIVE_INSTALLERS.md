# Native installers

Firefly Nexus can be installed without pipx or a `.py` file. GitHub Actions
builds:

- Windows: `FireflyNexus-windows-x64.exe` (Python embedded)
- macOS Apple Silicon: `FireflyNexus-macos-arm64.dmg` and `FireflyNexus-macos-arm64.app.zip`
- Linux: `FireflyNexus-linux-x86_64.AppImage`

The macOS build from `macos-latest` is **Apple Silicon only**. It does not run
on Intel Macs. An Intel or universal macOS build is not produced.

Each job smoke-tests `--version` and `wake detect --json`, then writes SHA-256
checksums. Pull requests upload the files as workflow artifacts. The workflow
attaches them to a GitHub Release only when a release is published.

The workflow is `.github/workflows/native-installers.yml`. It does not publish
to PyPI, tag a release, or merge anything.

Opening the native app with no arguments starts a guided setup page on
`127.0.0.1`. Command-line arguments keep the normal CLI.

## Code signing

These builds are **not** signed with a paid certificate.

- **Windows SmartScreen** may warn that the publisher is unknown. Choose
  “More info” → “Run anyway” only if you downloaded the file from the official
  GitHub Release and the checksum matches.
- **macOS Gatekeeper** may block an unsigned app. On current macOS the supported
  way to open it is **System Settings → Privacy & Security → Open Anyway**.
  Confirm only after the checksum matches.

Always compare the downloaded file with `SHA256SUMS-*.txt` from the same
release.

## Family install

1. Download the installer for this computer.
2. Check the checksum.
3. Run the `.exe`, open the `.dmg`, or mark the AppImage executable and start it.
4. If the app opens with no extra arguments, follow the guided setup page.
5. Confirm setup so Firefly Nexus can load the wake service for this user.
