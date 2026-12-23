# shellcheck shell=bash disable=SC2034
# Shared by setup.sh and cleanup.sh: the record of what setup.sh installed on this machine.
#
# One tab-separated entry per line: kind, name, detail. It lives outside the repository because
# the tools do too, so it survives a fresh clone.

MANIFEST="${XDG_STATE_HOME:-$HOME/.local/state}/tab-setup/installed.tsv"

# Otherwise `rustup toolchain list` reinstalls the default toolchain after cleanup.sh removes it
export RUSTUP_AUTO_INSTALL=0

KIND_BREW=brew
KIND_CARGO=cargo
KIND_MISE=mise
KIND_RUSTUP=rustup
KIND_SHELL_LINE=shell-line
KIND_TOOLCHAIN=toolchain

has_command() {
  command -v "$1" >/dev/null 2>&1
}

load_cargo_env() {
  [ -f "$HOME/.cargo/env" ] || return 0
  # shellcheck disable=SC1091
  . "$HOME/.cargo/env"
}

has_toolchain() {
  local installed
  installed="$(rustup toolchain list)"
  grep -qE "^${1//./\\.}(-|[[:space:]]|\$)" <<<"$installed"
}

manifest_entry() {
  printf '%s\t%s\t%s' "$1" "$2" "${3:-}"
}

is_recorded() {
  [ -f "$MANIFEST" ] && grep -qxF -- "$(manifest_entry "$@")" "$MANIFEST"
}

record() {
  is_recorded "$@" && return 0
  mkdir -p "$(dirname "$MANIFEST")"
  printf '%s\n' "$(manifest_entry "$@")" >>"$MANIFEST"
}

# Delete every exact match of a line. Writes through the file, so a symlinked dotfile stays a symlink.
remove_line() {
  local file="$1" line="$2" kept
  kept="$(mktemp)"
  # grep exits 1 when no lines are left, and 2 on a real error
  if grep -vxF -- "$line" "$file" >"$kept" || [ $? -eq 1 ]; then
    cat "$kept" >"$file"
    rm -f "$kept"
    return 0
  fi
  rm -f "$kept"
  return 1
}

forget() {
  remove_line "$MANIFEST" "$(manifest_entry "$@")"
}
