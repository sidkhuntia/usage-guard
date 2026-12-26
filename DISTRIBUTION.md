# Distribution

## Alpha releases

1. Set the marketing version and increment the numeric bundle build in `scripts/build-app.sh`. Run `scripts/test.sh` **before** packaging because its native build replaces the app in the build directory.
2. Run `scripts/package.sh`, then `tests/package_flow.sh`. The package test uses a disposable HOME and synthetic readings. It tests connecting, reconnecting, enforcement, migration and removal. It does not launch a live Claude session.
3. Run `scripts/cask.sh 0.2.0-alpha.1` with the desired version, followed by `tests/cask_flow.sh`. The test uses a temporary tap, isolated Homebrew trust settings and a cached copy of the archive. Commit the cask and publish the **exact tested ZIP** with its SHA256SUMS. Rebuilding can change the checksum.
4. Verify the digest on GitHub against the cask. The tag workflow creates prereleases when one does not exist. For a workflow-built release, regenerate the cask using its downloaded ZIP. Then copy `Casks/usage-guard.rb` to `Casks/` in [sidkhuntia/homebrew-tap](https://github.com/sidkhuntia/homebrew-tap) and push it, so `brew install` picks up the release.

## Signed automatic updates for public stable releases

The app integrates [Sparkle](https://sparkle-project.org/documentation/). Without a configured public key the update action opens GitHub Releases. Prereleases cannot serve the stable feed. No automatic binary replacement is enabled in alpha builds.

On a trusted release Mac, run `scripts/dependencies.sh`, then `build/deps/sparkle/bin/generate_keys` once. Keep the signing identity in the release owner's Keychain. Back it up securely. Never put the private key in the repository. Record the **public** key and reuse it for all subsequent builds.

```bash
export SPARKLE_PUBLIC_KEY="$(build/deps/sparkle/bin/generate_keys -p)"
scripts/package.sh
tests/package_flow.sh
scripts/appcast.sh v0.2.0
```

Use the actual stable tag matching the bundle version. Publish the ZIP, checksum and signed appcast.xml together on the latest public stable GitHub release. The appcast points to a versioned ZIP. Sparkle verifies the update signature with the public key embedded in the installed app. Test an upgrade between two builds with increasing build numbers before enabling this channel. Sparkle signing is separate from Apple Developer ID signing and notarization. The latter remain release gates for general distribution.

## Dependencies

`scripts/dependencies.sh` pins the GitHub release archives and SHA-256 hashes for [Python Build Standalone](https://github.com/astral-sh/python-build-standalone) and [Sparkle](https://github.com/sparkle-project/Sparkle). When updating Python, refresh the license files in `third-party/python` from the matching full distribution's python/licenses directory. Sparkle's license is copied directly from its archive. Delete build/deps to discard the download cache.
