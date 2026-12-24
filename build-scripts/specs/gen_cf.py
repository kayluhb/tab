"""Builds specs/cf.ts from the help output of cf, the Cloudflare CLI. To regenerate after a cf release:

    npm install --prefix /tmp/cf cf@latest
    python3 build-scripts/specs/gen_cf.py crawl /tmp/cf/node_modules/.bin/cf > /tmp/cf-tree.json
    python3 build-scripts/specs/gen_cf.py gen /tmp/cf-tree.json specs
    npx prettier --write specs/cf.ts "specs/cf/*.ts" --parser typescript

cf mirrors the whole Cloudflare API (about 3,900 commands), so `gen` writes one file per top-level command
group to specs/cf/ and specs/cf.ts loads each with loadSpec, as upstream's aws spec does. Descriptions are
cut to MAX_DESCRIPTION_LENGTH characters to keep each file small.

cf is yargs-based like wrangler, so the positional parsing and the emit step come from gen_wrangler.py.
`crawl` is cf's own because its help differs: section headers are in sentence case, there are no command
categories, and both columns of every list wrap (a long option name is split mid-word, and a
long usage puts the subcommand's name on the line below "cf <path>").

cf prints an extra banner for AI agents, so `crawl` drops the environment variables that mark one, and
stops if a help text still does not start with its usage line.

This spec replaces upstream withfig's `cf`, which describes the Cloud Foundry CLI."""

import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import threading
from collections import Counter
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

# `python3 -I` leaves this script's directory off sys.path; add it back for gen_wrangler
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from gen_wrangler import (  # noqa: E402
    USAGE_ARG_RE,
    Paths,
    emit_command,
    flag_key,
    parse_positionals,
    split_annotations,
    subtree_flags,
)

CLI_NAME = "cf"
# cf prints its agent banner before the help text when a variable such as AI_AGENT, CURSOR_AGENT or CLAUDECODE
# is set
AGENT_ENV_MARKERS = ("AGENT", "CLAUDE")
ENV = {
    **{name: value for name, value in os.environ.items() if not any(marker in name for marker in AGENT_ENV_MARKERS)},
    "NO_COLOR": "1",
    "FORCE_COLOR": "0",
}
COMMANDS, POSITIONALS, GLOBAL_FLAGS, OPTIONS = "Commands", "Positionals", "Global flags", "Options"
EXAMPLES = "Examples"
HEADERS = {COMMANDS, POSITIONALS, GLOBAL_FLAGS, OPTIONS, EXAMPLES}
MAX_PROCESSES = 8
HELP_TIMEOUT_SECONDS, VERSION_TIMEOUT_SECONDS = 120, 60
MAX_DESCRIPTION_LENGTH = 200
ELLIPSIS = "…"

# Option and positional names whose values are local files or directories. Most cf commands mirror the
# Cloudflare API, where names such as --path, --key and --cert carry API values, not local paths.
CF_PATHS = Paths(
    files={"--file"},
    folders={"--persist-to", "--dir", "directory"},
    excluded=set(),
)

MARKDOWN_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]*\)")
# Text that follows two or more spaces: the start of a help list's description column
COLUMN_GAP_RE = re.compile(r"(?<=\S) {2,}(?=\S)")
# The first column starts at indent 2 ("-q, --quiet", "cf d1 list") or 6 ("--file"); deeper text is description
FIRST_COLUMN_MAX_INDENT = 6
ANNOTATION_OPEN, ANNOTATION_CLOSE = "[", "]"
# "[choices: " or "[default: ": the start of an annotation that has a value, the only kind long enough to wrap
VALUE_ANNOTATION_START_RE = re.compile(r"\[[a-z]+: ")
# The bracket that opens an optional positional in a usage line, as in "[name]"
OPTIONAL_ARG_OPEN = "["
# "[options]" in a usage line stands for the option list, not for a positional
USAGE_OPTIONS_PLACEHOLDER = "options"
# Separates the names of one option, and the aliases of one command
NAME_SEPARATOR = ","
# A usage line names a positional in camel case ("<watermarkId>"); the Positionals list uses "watermark-id"
CAMEL_CASE_BOUNDARY_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
# The gap before an annotation that shares a line with first-column text
INLINE_ANNOTATION_RE = re.compile(r"(?<=\S) {2,}(?=\[)")
# "-q, --quiet", "--file" or "-q": the start of an option's names, as opposed to the rest of a wrapped name
OPTION_START_RE = re.compile(r"(?:-\w, )?--[\w.-]|-\w(?:,|$)")

Node = dict[str, Any]

# One cf process per slot, however deep the command tree recurses
process_slots = threading.BoundedSemaphore(MAX_PROCESSES)


def run_cf(cf: str, args: list[str], timeout: int) -> str:
    """Return the output of one cf call.

    Raises:
        RuntimeError: cf failed or printed nothing. Otherwise the crawl would silently drop a subtree.
    """
    result = subprocess.run(
        [cf, *args], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout, env=ENV
    )
    if result.returncode != 0 or not result.stdout.strip():
        raise RuntimeError(f"`{' '.join([cf, *args])}` failed with code {result.returncode}: {result.stderr.strip()}")
    return result.stdout


def run_help(cf: str, path: list[str]) -> str:
    """Return the help text of one cf command.

    Raises:
        RuntimeError: The text does not start with the command's usage line, as when cf prints its agent banner.
    """
    with process_slots:
        text = run_cf(cf, [*path, "--help"], HELP_TIMEOUT_SECONDS)
    usage_start = " ".join([CLI_NAME, *path])
    if not text.startswith(usage_start):
        raise RuntimeError(f"The help of `{usage_start}` does not start with its usage: {text.splitlines()[0]!r}")
    return text


def sections(text: str) -> dict[str, list[str]]:
    """Split help output into {header: lines}; the usage line and description go under ''."""
    out, current = {"": []}, ""
    for line in text.splitlines():
        if line in HEADERS:
            current = line
            out.setdefault(current, [])
        else:
            out[current].append(line)
    return out


def plain(description: str) -> str:
    """Make help text fit a suggestion: one line, a markdown link's text only, cut at a word boundary.

    Help text is hard-wrapped at 80 columns, which splits long URLs, and some API descriptions run to
    thousands of characters.
    """
    text = MARKDOWN_LINK_RE.sub(r"\1", " ".join(description.split()))
    if len(text) <= MAX_DESCRIPTION_LENGTH:
        return text
    return text[:MAX_DESCRIPTION_LENGTH].rsplit(" ", 1)[0].rstrip(".,;:") + ELLIPSIS


def indent(line: str) -> int:
    """Count the whitespace characters that a line starts with."""
    return len(line) - len(line.lstrip())


def description_column(lines: list[str]) -> int | None:
    """Find where the description column of a two-column help list starts.

    Only a line that starts in the first column counts, and only its first gap: annotation lines and long
    choice lists have gaps of their own.

    Returns:
        The most common position at which text follows a gap of two or more spaces, or None when no line
        has such a gap. In a tie the leftmost position wins: a right-aligned annotation starts further right.
    """
    first_gaps = (COLUMN_GAP_RE.search(line) for line in lines if indent(line) <= FIRST_COLUMN_MAX_INDENT)
    starts = Counter(gap.end() for gap in first_gaps if gap)
    return max(starts, key=lambda start: (starts[start], -start)) if starts else None


def split_columns(line: str, column: int | None) -> tuple[str, str]:
    """Split one line of a help list into its first-column text and its description text."""
    stripped = line.strip()
    # A right-aligned annotation line such as "[array] [choices: ...]" can start inside the first column
    if indent(line) > FIRST_COLUMN_MAX_INDENT or stripped.startswith(ANNOTATION_OPEN):
        return "", stripped
    if column is None:
        return stripped, ""
    # After a long option name, a right-aligned annotation starts before the description column
    annotation_gap = INLINE_ANNOTATION_RE.search(line)
    if annotation_gap and annotation_gap.end() < column:
        return line[: annotation_gap.start()].strip(), line[annotation_gap.end() :].strip()
    return line[:column].strip(), line[column:].strip()


def in_annotation(description_fragments: list[str]) -> bool:
    """A long annotation such as [choices: ...] spans the full line width, so its lines start in any column.

    Only the last annotation that has a value can be open. A bracket in the prose before it, as in
    "range [0, 1)", does not count.
    """
    description = " ".join(description_fragments)
    annotation_starts = list(VALUE_ANNOTATION_START_RE.finditer(description))
    if not annotation_starts:
        return False
    annotation = description[annotation_starts[-1].start() :]
    return annotation.count(ANNOTATION_OPEN) > annotation.count(ANNOTATION_CLOSE)


def two_column_rows(lines: list[str], is_start: Callable[[str, list[str]], bool]) -> list[tuple[list[str], list[str]]]:
    """Group the lines of a two-column help list into rows. Both columns wrap, each inside its own column.

    Args:
        lines: The lines of one help section. Unindented text after the list is the epilogue and ends it.
        is_start: Given a line's first-column text and the first-column fragments of the row before it,
            says whether the line starts a new row.

    Returns:
        One (first-column fragments, description fragments) pair per row.
    """
    column = description_column(lines)
    rows: list[tuple[list[str], list[str]]] = []
    for line in lines:
        if not line.strip():
            continue
        if not line.startswith(" "):
            break
        first, description = ("", line.strip()) if rows and in_annotation(rows[-1][1]) else split_columns(line, column)
        if first and is_start(first, rows[-1][0] if rows else []):
            rows.append(([], []))
        if not rows:
            continue
        rows[-1][0].extend([first] if first else [])
        rows[-1][1].extend([description] if description else [])
    return rows


def is_option_start(first: str, previous: list[str]) -> bool:
    """A name list that ended in a comma wrapped between names, so the next line continues it."""
    wraps_between_names = bool(previous) and previous[-1].endswith(NAME_SEPARATOR)
    return not wraps_between_names and OPTION_START_RE.match(first) is not None


def join_option_names(fragments: list[str]) -> str:
    """Join a wrapped name list: a long name is split mid-word, a list of names is split after a comma."""
    joined = ""
    for fragment in fragments:
        joined += (" " if joined.endswith(NAME_SEPARATOR) else "") + fragment
    return joined


def parse_options(lines: list[str]) -> list[Node]:
    """Parse an Options or Global flags section."""
    options = []
    for name_fragments, description_fragments in two_column_rows(lines, is_option_start):
        description, annotations = split_annotations(" ".join(description_fragments))
        names = [name.strip() for name in join_option_names(name_fragments).split(NAME_SEPARATOR) if name.strip()]
        options.append({"names": names, "description": plain(description), **annotations})
    return options


def parse_children(lines: list[str], path: list[str]) -> list[tuple[str, str, list[str]]]:
    """Parse a Commands section, whose rows are "cf <path> <name> [args]  description".

    A long usage wraps, so "cf <path>" can stand alone on the first line with the subcommand's name below it.

    Returns:
        One (name, description, aliases) tuple per subcommand. A row that names no subcommand is left out.
    """
    parent = " ".join([CLI_NAME, *path])
    rows = two_column_rows(lines, lambda first, _previous: first == parent or first.startswith(parent + " "))
    children = []
    for usage_fragments, description_fragments in rows:
        usage = " ".join(usage_fragments)[len(parent) :].split()
        if not usage:
            continue
        description, annotations = split_annotations(" ".join(description_fragments))
        aliases = [
            alias.strip() for alias in str(annotations.get("aliases", "")).split(NAME_SEPARATOR) if alias.strip()
        ]
        children.append((usage[0], plain(description), aliases))
    return children


def usage_args(usage: str, positionals: dict[str, Node]) -> list[Node]:
    """List the positionals that a usage line such as "cf kv keys put <key-name> [value]" names."""
    args = []
    for bracket, name, dots in USAGE_ARG_RE.findall(usage):
        kebab_name = CAMEL_CASE_BOUNDARY_RE.sub("-", name).lower()
        positional = positionals.get(name) or positionals.get(kebab_name)
        if name == USAGE_OPTIONS_PLACEHOLDER and not positional:
            continue
        args.append(
            {
                **(positional or {"name": name, "description": ""}),
                "optional": bracket == OPTIONAL_ARG_OPEN,
                "variadic": bool(dots),
            }
        )
    for arg in args:
        arg["description"] = plain(arg["description"])
    return args


def crawl(cf: str, path: list[str], description: str) -> Node:
    """Read `cf <path> --help` and, through its subcommands, the whole command tree below it."""
    text = run_help(cf, path)
    help_sections = sections(text)
    positionals = parse_positionals(help_sections.get(POSITIONALS, []))
    # The usage is the first paragraph, e.g. "cf kv keys put <key-name>"; the root's "cf <command> [options]"
    # names no positionals
    usage = " ".join(text.split("\n\n", 1)[0].split()) if path else ""
    node = {
        "name": path[-1] if path else CLI_NAME,
        "description": description,
        "args": usage_args(usage, positionals),
        "options": parse_options(help_sections.get(OPTIONS, [])),
        "globalFlags": parse_options(help_sections.get(GLOBAL_FLAGS, [])),
        "subcommands": [],
    }

    children = parse_children(help_sections.get(COMMANDS, []), path)
    with ThreadPoolExecutor(MAX_PROCESSES) as pool:
        pending = [
            (aliases, pool.submit(crawl, cf, [*path, name], child_description))
            for name, child_description, aliases in children
        ]
        for aliases, future in pending:
            node["subcommands"].append({**future.result(), "aliases": aliases})
    print(" ".join(path) or CLI_NAME, file=sys.stderr)
    return node


def spec_source(generated_from: str, spec: str) -> str:
    """Wrap an emitted command in a spec module."""
    header = f"// Generated by build-scripts/specs/gen_cf.py from {generated_from}; don't edit by hand"
    return f"{header}\nconst completionSpec: Fig.Spec = {spec};\n\nexport default completionSpec;\n"


def write_specs(tree: Node, specs_dir: pathlib.Path) -> None:
    """Write specs/cf.ts and one specs/cf/<group>.ts per top-level command that has subcommands.

    The root keeps a stub for each group. A stub lists only the root's persistent flags, so the root's own
    flags are emitted as if the whole tree were in one file. The parser does not carry persistent options
    into a spec that loadSpec loads, so each group file lists the root's persistent flags again.

    All specs are emitted before the first write, so a failure leaves the old files in place.
    """
    generated_from = f"cf {tree['version']}"
    root_flags = subtree_flags(tree)

    stubs, groups = [], {}
    for command in tree["subcommands"]:
        name = command["name"]
        if not command["subcommands"]:
            stubs.append(command)
            continue
        groups[name] = emit_command(command, CF_PATHS, (name,))
        stubs.append(
            {
                "name": name,
                "aliases": command.get("aliases", []),
                "description": command["description"],
                "loadSpec": f"{CLI_NAME}/{name}",
                "args": [],
                "options": [],
                "globalFlags": [flag for flag in command["globalFlags"] if flag_key(flag) in root_flags],
                "subcommands": [],
            }
        )
    root = emit_command({**tree, "subcommands": stubs}, CF_PATHS)

    groups_dir = specs_dir / CLI_NAME
    shutil.rmtree(groups_dir, ignore_errors=True)
    groups_dir.mkdir(parents=True)
    for name, group in groups.items():
        (groups_dir / f"{name}.ts").write_text(spec_source(generated_from, group))
    (specs_dir / f"{CLI_NAME}.ts").write_text(spec_source(generated_from, root))


def main() -> None:
    """Run `crawl <cf binary>`, which prints the tree, or `gen <tree.json> <specs dir>`, which writes specs."""
    match sys.argv[1:]:
        case ["crawl", cf]:
            version = run_cf(cf, ["--version"], VERSION_TIMEOUT_SECONDS).split()[-1]
            tree = crawl(cf, [], "Cloudflare CLI")
            print(json.dumps({"version": version, **tree}, indent=1, ensure_ascii=False))
        case ["gen", tree_path, specs_dir]:
            write_specs(json.loads(pathlib.Path(tree_path).read_text()), pathlib.Path(specs_dir))
        case _:
            sys.exit(__doc__)


if __name__ == "__main__":
    main()
