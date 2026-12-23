#!/usr/bin/env bash
# Remove the tools that scripts/setup.sh installed. Leaves everything else alone.
#
# Usage: scripts/cleanup.sh [--dry-run | --yes]
#   --dry-run  list what would be removed, then stop
#   --yes      do not ask for confirmation

set -euo pipefail

cd "$(dirname "$0")/.."
# shellcheck source=scripts/setup-common.sh
. scripts/setup-common.sh
# In the repository, rustup would reinstall the pinned toolchain when cargo runs
cd /

# Each kind comes before the tool that removes it
REMOVAL_ORDER=("$KIND_CARGO" "$KIND_TOOLCHAIN" "$KIND_RUSTUP" "$KIND_MISE" "$KIND_BREW" "$KIND_SHELL_LINE")

dry_run=''
assume_yes=''
for arg in "$@"; do
  case "$arg" in
    --dry-run) dry_run=1 ;;
    --yes) assume_yes=1 ;;
    *)
      echo "Usage: scripts/cleanup.sh [--dry-run | --yes]" >&2
      exit 2
      ;;
  esac
done

keep() {
  echo "Kept: $1" >&2
  return 1
}

# The remove_* functions return 0 when the item is gone, including when it was already gone.

remove_cargo() {
  has_command rustup || return 0
  local toolchains toolchain crates
  toolchains="$(rustup toolchain list)"
  toolchain="${toolchains%%[[:space:]]*}"
  crates="$(cargo "+$toolchain" install --list)" || return 1
  grep -q "^$1 " <<<"$crates" || return 0
  cargo "+$toolchain" uninstall "$1"
}

remove_toolchain() {
  has_command rustup || return 0
  has_toolchain "$1" || return 0
  rustup toolchain uninstall "$1"
}

remove_rustup() {
  has_command rustup || return 0
  local crates_file="${CARGO_HOME:-$HOME/.cargo}/.crates.toml" toolchains
  toolchains="$(rustup toolchain list)" || return 1
  if [ -n "$toolchains" ] && [[ "$toolchains" != "no installed toolchains"* ]]; then
    keep "rustup, because it has other toolchains: ${toolchains//$'\n'/, }"
    return 1
  fi
  # Uninstalling rustup deletes ~/.cargo/bin, with every program that cargo installed there
  if grep -q '^"' "$crates_file" 2>/dev/null; then
    keep "rustup, because $crates_file lists other installed programs"
    return 1
  fi
  rustup self uninstall -y
}

remove_mise() {
  if ! has_command mise; then
    keep "$1, because the mise command was not found"
    return 1
  fi
  mise where "$1" >/dev/null 2>&1 || return 0
  mise uninstall "$1"
}

remove_brew() {
  local login_shell tools
  brew list --formula "$1" >/dev/null 2>&1 || return 0
  login_shell="$(dscl . -read "/Users/$(id -un)" UserShell | awk '{print $2}')" || return 1
  if [ "$login_shell" = "$(brew --prefix)/bin/$1" ]; then
    keep "$1, because it is your login shell"
    return 1
  fi
  if [ "$1" = mise ]; then
    tools="$(mise ls --installed)" || return 1
    if [ -n "$tools" ]; then
      keep "mise, because it has other tools installed. See: mise ls"
      return 1
    fi
  fi
  # Homebrew refuses when another formula depends on this one
  brew uninstall --formula "$1"
}

remove_shell_line() {
  [ -f "$1" ] || return 0
  if is_recorded "$KIND_BREW" mise; then
    keep "the mise line in $1, because mise is still installed"
    return 1
  fi
  remove_line "$1" "$2"
}

remove_entry() {
  case "$1" in
    "$KIND_CARGO") remove_cargo "$2" ;;
    "$KIND_TOOLCHAIN") remove_toolchain "$2" ;;
    "$KIND_RUSTUP") remove_rustup ;;
    "$KIND_MISE") remove_mise "$2" ;;
    "$KIND_BREW") remove_brew "$2" ;;
    "$KIND_SHELL_LINE") remove_shell_line "$2" "$3" ;;
  esac
}

if [ ! -s "$MANIFEST" ]; then
  echo "Nothing to remove: setup.sh has no recorded installs in $MANIFEST"
  exit 0
fi

echo "setup.sh installed these. Other projects may use them now:"
while IFS=$'\t' read -r kind name detail; do
  echo "  $kind: $name${detail:+  ($detail)}"
done <"$MANIFEST"
echo "To keep one, delete its line from $MANIFEST"

[ -z "$dry_run" ] || exit 0

if [ -z "$assume_yes" ]; then
  if [ ! -t 0 ]; then
    echo "No terminal to confirm on. Use --yes to remove these." >&2
    exit 1
  fi
  read -r -p "Remove all of these? [y/N] " answer
  [[ "$answer" == [yY] ]] || { echo "Nothing removed"; exit 0; }
fi

load_cargo_env
entries=()
while IFS= read -r entry; do
  entries+=("$entry")
done <"$MANIFEST"

failed=()
for current_kind in "${REMOVAL_ORDER[@]}"; do
  for entry in "${entries[@]}"; do
    IFS=$'\t' read -r kind name detail <<<"$entry"
    [ "$kind" = "$current_kind" ] || continue
    if remove_entry "$kind" "$name" "$detail"; then
      forget "$kind" "$name" "$detail"
      echo "Removed: $kind $name"
    else
      failed+=("$kind $name")
    fi
  done
done

if ((${#failed[@]})); then
  echo >&2
  echo "Not removed, still recorded in $MANIFEST:" >&2
  printf '  %s\n' "${failed[@]}" >&2
  exit 1
fi

rm -f "$MANIFEST"
echo "Cleanup complete. Open a new terminal to refresh your PATH."
