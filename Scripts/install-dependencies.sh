#!/usr/bin/env bash
set -euo pipefail
# GitHub hosted Ubuntu 24.04 only. No remote init scripts or broad disk deletion.
lock=${1:?build lock required}
sudo apt-get update
sudo apt-get install -y --no-install-recommends \
  build-essential bison ccache clang cmake curl device-tree-compiler file flex \
  g++-multilib gawk gcc-multilib gettext git help2man jq libelf-dev libfuse-dev \
  libgmp-dev libmpc-dev libmpfr-dev libncurses-dev libssl-dev libtool-bin llvm \
  ninja-build p7zip-full patch pkgconf protobuf-compiler python3 python3-setuptools \
  qemu-utils rsync squashfs-tools subversion swig time unzip wget xsltproc xz-utils zlib1g-dev zstd

# Target-specific tools are declared by the locked device profile.
targets=$(jq -er '(.profile.rust_targets // []) | join(" ")' "$lock")
for target in $targets; do
  [[ "$target" =~ ^[a-z0-9_]+(-[a-z0-9_]+)+$ ]] || exit 1
  rustup target add "$target"
done
