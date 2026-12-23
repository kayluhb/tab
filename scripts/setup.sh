#!/usr/bin/env bash
# Install the tools needed to build Tab. Skips each one that is already present.
#
# Records what it installs, so that scripts/cleanup.sh can remove those things and nothing else.

set -euo pipefail

cd "$(dirname "$0")/.."
# shellcheck source=scripts/setup-common.sh
. scripts/setup-common.sh

# Pinned: newer nightlies reformat the existing code
FMT_TOOLCHAIN=nightly-2025-11-01
# Keep in step with .github/workflows/typos.yml
TYPOS_VERSION=1.51.1

read_pin() {
  sed -n "s/^$1 = \"\(.*\)\"\$/\1/p" "$2"
}

NODE_VERSION="$(read_pin node .mise.toml)"
PYTHON_VERSION="$(read_pin python .mise.toml)"
RUST_VERSION="$(read_pin channel rust-toolchain.toml)"

ensure_xcode_tools() {
  xcode-select -p >/dev/null 2>&1 && return 0
  xcode-select --install
  echo "Finish the Xcode command line tools install, then run this script again" >&2
  exit 1
}

# Usage: ensure_formula <command> [formula]
ensure_formula() {
  local tool="$1" formula="${2:-$1}"
  if has_command "$tool"; then
    echo "$tool: already installed"
    return 0
  fi
  brew install "$formula"
  record "$KIND_BREW" "$formula"
}

ensure_rustup() {
  load_cargo_env
  if has_command rustup; then
    echo "rustup: already installed"
    return 0
  fi
  # No default toolchain: ensure_toolchain installs and records each one
  curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh -s -- -y --default-toolchain none
  load_cargo_env
  record "$KIND_RUSTUP" self
}

# Usage: ensure_toolchain <name> [rustup toolchain install args]
ensure_toolchain() {
  local name="$1"
  shift
  if has_toolchain "$name"; then
    echo "Rust $name: already installed"
    return 0
  fi
  rustup toolchain install "$name" "$@"
  record "$KIND_TOOLCHAIN" "$name"
}

ensure_default_toolchain() {
  rustup default >/dev/null 2>&1 && return 0
  ensure_toolchain stable
  rustup default stable
}

ensure_fmt_toolchain() {
  ensure_toolchain "$FMT_TOOLCHAIN" --component rustfmt
  # The toolchain can predate this script and lack rustfmt. Does nothing when it is present.
  rustup component add rustfmt --toolchain "$FMT_TOOLCHAIN"
}

ensure_pinned_toolchain() {
  ensure_toolchain "$RUST_VERSION" --profile minimal
  # Adds the components and targets that rust-toolchain.toml lists, if any are missing
  rustup toolchain install --no-update
}

ensure_typos() {
  if [ "$(typos --version 2>/dev/null)" = "typos-cli $TYPOS_VERSION" ]; then
    echo "typos: already installed"
    return 0
  fi
  # typos needs a newer rustc than rust-toolchain.toml pins
  ensure_toolchain stable
  local crates
  crates="$(cargo +stable install --list)"
  cargo +stable install --locked typos-cli --version "$TYPOS_VERSION"
  # An upgrade of a copy that was already there is not ours to remove
  grep -q '^typos-cli ' <<<"$crates" || record "$KIND_CARGO" typos-cli
}

activate_mise() {
  local shell_name rc line
  shell_name="$(basename "${SHELL:-}")"
  line="eval \"\$(mise activate $shell_name)\""
  case "$shell_name" in
    zsh) rc="${ZDOTDIR:-$HOME}/.zshrc" ;;
    bash) rc="$HOME/.bashrc" ;;
    fish)
      rc="$HOME/.config/fish/config.fish"
      line="mise activate fish | source"
      ;;
    *)
      echo "Unknown shell '$shell_name'. Add mise to your shell config yourself." >&2
      return 0
      ;;
  esac

  if grep -qE '^[^#]*mise activate' "$rc" 2>/dev/null; then
    echo "mise: already active in $rc"
    return 0
  fi
  mkdir -p "$(dirname "$rc")"
  # Do not join our line to a last line that has no newline
  if [ -s "$rc" ] && [ -n "$(tail -c 1 "$rc")" ]; then
    echo >>"$rc"
  fi
  printf '%s\n' "$line" >>"$rc"
  record "$KIND_SHELL_LINE" "$rc" "$line"
}

# Usage: ensure_mise_tool <tool> <version>
ensure_mise_tool() {
  local tool="$1" request="$1@$2"
  if mise where "$request" >/dev/null 2>&1; then
    echo "$request: already installed"
    return 0
  fi
  mise install "$request"
  # Record the exact version, for example node@22.24.0
  record "$KIND_MISE" "$tool@$(basename "$(mise where "$request")")"
}

has_node() {
  [[ "$(node --version 2>/dev/null)" == "v$NODE_VERSION".* ]]
}

ensure_node_and_python() {
  local need_node='' need_python=''
  has_node || need_node=1
  has_command "python$PYTHON_VERSION" || need_python=1
  if [ -z "$need_node$need_python" ]; then
    echo "Node $NODE_VERSION and Python $PYTHON_VERSION: already installed"
    return 0
  fi

  ensure_formula mise
  activate_mise
  mise trust
  [ -z "$need_node" ] || ensure_mise_tool node "$NODE_VERSION"
  [ -z "$need_python" ] || ensure_mise_tool python "$PYTHON_VERSION"
}

if [ "$(uname -s)" != Darwin ]; then
  echo "Unsupported OS: $(uname -s) (only macOS is supported)" >&2
  exit 1
fi

ensure_xcode_tools
if ! has_command brew; then
  echo "Homebrew is required: https://brew.sh" >&2
  exit 1
fi

ensure_formula pnpm
ensure_formula protoc protobuf
for tool in zsh bash fish shellcheck jq; do
  ensure_formula "$tool"
done

ensure_rustup
ensure_default_toolchain
ensure_fmt_toolchain
ensure_pinned_toolchain
ensure_typos

ensure_node_and_python

pnpm install --ignore-scripts

echo
echo "Setup complete. Open a new terminal so that it finds the new tools, then see the README."
echo "To remove what this script installed: scripts/cleanup.sh"
