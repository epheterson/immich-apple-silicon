#!/bin/bash
# Build Immich's @immich/native-core addon for macOS arm64.
#
# Immich 4.0 replaced Sharp with this Rust addon and ships only Linux builds
# of it in the server image; Immich publishes no macOS build. The crate lists
# aarch64-apple-darwin as a target and builds against Homebrew's libvips.
#
#   scripts/build-native-core.sh <immich-ref> <commit> <out-dir>
#
# native-core/IMMICH_REF holds the ref and its commit. Tags can move, so the
# build refuses a checkout that is not that commit. Writes
# <out-dir>/native-core.darwin-arm64.node and native-core.build.json. Needs
# cargo, git, jq, and Homebrew vips (8.19+) with its pkg-config files.
set -euo pipefail

ref="${1:?immich ref, e.g. v4.0.0-rc.3}"
commit="${2:?commit the ref must point at}"
out="${3:?output directory}"
prefix="$(brew --prefix)"

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

git clone -q --depth 1 --branch "$ref" --filter=blob:none --sparse \
    https://github.com/immich-app/immich.git "$work/immich"
git -C "$work/immich" sparse-checkout set native
got="$(git -C "$work/immich" rev-parse HEAD)"
if [ "$got" != "$commit" ]; then
    echo "$ref is $got, expected $commit; refusing to build" >&2
    exit 1
fi

# rs-vips finds libvips through pkg-config, but the link line names -lvips
# without a search path, so Homebrew's lib dir has to be on LIBRARY_PATH.
export PKG_CONFIG_PATH="$prefix/lib/pkgconfig:${PKG_CONFIG_PATH:-}"
export LIBRARY_PATH="$prefix/lib:${LIBRARY_PATH:-}"
(cd "$work/immich/native" && cargo build -p native_core_node --release --locked)

mkdir -p "$out"
cp "$work/immich/native/target/release/libnative_core_node.dylib" \
    "$out/native-core.darwin-arm64.node"
# What it was built from, installed beside it: a server it misbehaves on can
# be traced to the Immich code it came from. native_tree changes only when
# Immich's native/ does, which is what decides whether a rebuild is needed.
tree="$(git -C "$work/immich" rev-parse HEAD:native)"
jq -n --arg ref "$ref" --arg commit "$commit" --arg tree "$tree" \
    '{immich_ref: $ref, commit: $commit, native_tree: $tree}' \
    > "$out/native-core.build.json"
echo "$out/native-core.darwin-arm64.node"
