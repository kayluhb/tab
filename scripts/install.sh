#!/usr/bin/env bash
# Set up, build and install Tab in one command. Safe to run again, for example after `git pull`.
#
# Usage: scripts/install.sh [extra scripts/build-local.sh args]
#   e.g. scripts/install.sh --skip-tests --skip-lints
#
# Runs, in order:
#   1. scripts/setup.sh                installs the tools that are missing
#   2. cargo install tauri-cli         only if cargo-tauri is missing
#   3. scripts/create-signing-cert.sh  only if the certificate is missing
#   4. scripts/build-local.sh          builds and signs the app
#   5. scripts/install-local.sh        installs the app to /Applications and opens it

set -euo pipefail

cd "$(dirname "$0")/.."

# Keep in step with build-scripts/build-macos.sh
TAURI_CLI_VERSION=1.6.6

step() {
  echo
  echo "==> $1"
}

# setup.sh installs into ~/.cargo and mise. This shell started before that, so its PATH lacks them.
load_new_tools() {
  if [ -f "$HOME/.cargo/env" ]; then
    # shellcheck disable=SC1091
    . "$HOME/.cargo/env"
  fi
  command -v mise >/dev/null 2>&1 || return 0
  eval "$(mise env -s bash)"
}

ensure_tauri_cli() {
  if command -v cargo-tauri >/dev/null 2>&1; then
    echo "cargo-tauri: already installed"
    return 0
  fi
  # Runs in the repository, so that it uses the Rust that rust-toolchain.toml pins
  cargo install "tauri-cli@$TAURI_CLI_VERSION" --locked
}

step "Tools"
scripts/setup.sh
load_new_tools
ensure_tauri_cli

step "Signing certificate"
scripts/create-signing-cert.sh

step "Build"
scripts/build-local.sh "$@"

step "Install"
scripts/install-local.sh
