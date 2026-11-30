#!/bin/bash
# Prints the Developer directory of the newest Xcode 26 on this runner, for the
# menu-bar app only: the macOS 26 SDK is what gives it the Tahoe look (Liquid
# Glass). The native ML bundle and the launcher stay on the runner's default
# Xcode, the toolchain their gates validated.
#
# Picked by pattern rather than a fixed path because runner images rotate their
# Xcodes, and fails loudly when there is none: the release step that uses this
# is best-effort, so a missing path would otherwise ship a release with no
# menu-bar app and no red anywhere.
set -euo pipefail
xcode="$(ls -d /Applications/Xcode_26*.app 2>/dev/null | sort -V | tail -1 || true)"
if [ -z "$xcode" ]; then
  echo "::error::No Xcode 26 on this runner; the menu-bar app needs the macOS 26 SDK." >&2
  exit 1
fi
echo "$xcode/Contents/Developer"
