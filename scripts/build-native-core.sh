#!/bin/bash
# Build Immich's @immich/native-core addon for macOS arm64.
#
# Immich 4.0 replaced Sharp with this Rust addon and ships only Linux builds
# of it in the server image; Immich publishes no macOS build. The crate lists
# aarch64-apple-darwin as a target and builds against Homebrew's libvips.
#
#   scripts/build-native-core.sh <immich-ref> <out-dir>
#
# Writes <out-dir>/native-core.darwin-arm64.node. Needs cargo, git, and
# Homebrew vips (8.19+) with its pkg-config files.
set -euo pipefail

ref="${1:?immich ref, e.g. v4.0.0-rc.3}"
out="${2:?output directory}"
prefix="$(brew --prefix)"

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

git clone -q --depth 1 --branch "$ref" --filter=blob:none --sparse \
    https://github.com/immich-app/immich.git "$work/immich"
git -C "$work/immich" sparse-checkout set native

# rs-vips finds libvips through pkg-config, but the link line names -lvips
# without a search path, so Homebrew's lib dir has to be on LIBRARY_PATH.
export PKG_CONFIG_PATH="$prefix/lib/pkgconfig:${PKG_CONFIG_PATH:-}"
export LIBRARY_PATH="$prefix/lib:${LIBRARY_PATH:-}"
(cd "$work/immich/native" && cargo build -p native_core_node --release --locked)

mkdir -p "$out"
cp "$work/immich/native/target/release/libnative_core_node.dylib" \
    "$out/native-core.darwin-arm64.node"
echo "$out/native-core.darwin-arm64.node"
