# Native installers

Firefly Nexus can be installed without pipx or a `.py` file. GitHub Actions
builds:

- Windows: `FireflyNexus-windows-x64.exe` (Python embedded)
- macOS: `FireflyNexus-macos.dmg` and `FireflyNexus-macos.app.zip`
- Linux: `FireflyNexus-linux-x86_64.AppImage`

Each job smoke-tests `--version` and `wake detect --json`, then writes SHA-256
checksums. Pull requests upload the files as workflow artifacts. The workflow
attaches them to a GitHub Release only when a release is published.

The workflow is `.github/workflows/native-installers.yml`. It does not publish
to PyPI, tag a release, or merge anything.

## Code signing

These builds are **not** signed with a paid certificate.

- **Windows SmartScreen** may warn that the publisher is unknown. Choose
  “More info” → “Run anyway” only if you downloaded the file from the official
  GitHub Release and the checksum matches.
- **macOS Gatekeeper** may block an unsigned app. Right-click the app, choose
  Open, and confirm. If macOS still refuses, run
  `xattr -d com.apple.quarantine "/Applications/Firefly Nexus.app"` after you
  have checked the checksum.

Always compare the downloaded file with `SHA256SUMS-*.txt` from the same
release.

## Family install

1. Download the installer for this computer.
2. Check the checksum.
3. Run the `.exe`, open the `.dmg`, or mark the AppImage executable and start it.
4. Follow the Firefly Nexus Connect steps, or run `firefly-nexus hello --as NAME`.
