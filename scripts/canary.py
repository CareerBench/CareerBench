"""Add and check the CareerBench canary string.

The canary lives in CANARY.txt at the repo root. Every markdown, YAML and Python file under
evals/, personas/, goals/ and candidates/ carries it, plus the root-level markdown files.

    uv run python scripts/canary.py check [ROOT]   # exit 1 and list files missing the canary
    uv run python scripts/canary.py add [ROOT]     # insert it into files that lack it

The form depends on the file, because crawlers and prompts see different text:

- Markdown: an HTML comment on the first line of the body (after the frontmatter, if any).
  The runner sends the body to the model, so the sent text carries the marker too.
- YAML and Python: a leading ``#`` comment.
- Root-level markdown (README, explainer): a visible line at the top, because rendered views
  and HTML text extractors drop comments.

JSON files are skipped: they have no comments, and output schemas are forwarded to providers.
"""

from __future__ import annotations

import sys
from pathlib import Path

CANARY_FILENAME = "CANARY.txt"
CONTENT_DIRS = ("evals", "personas", "goals", "candidates")
SUFFIXES = (".md", ".yml", ".yaml", ".py")
SKIPPED_DIR_NAMES = ("__pycache__", ".venv", ".pytest_cache", ".git")
FRONTMATTER_FENCE = "---"


def read_canary(root: Path) -> str:
    text = (root / CANARY_FILENAME).read_text(encoding="utf-8")
    return text.strip()


def is_skipped(path: Path, root: Path) -> bool:
    relative_parts = path.relative_to(root).parts
    for name in SKIPPED_DIR_NAMES:
        if name in relative_parts:
            return True
    return False


def find_files(root: Path) -> list[Path]:
    """Every file that must carry the canary, in a stable order."""
    found = []
    for content_dir in CONTENT_DIRS:
        folder = root / content_dir
        if not folder.is_dir():
            continue
        for path in sorted(folder.rglob("*")):
            if not path.is_file():
                continue
            if path.suffix not in SUFFIXES:
                continue
            if is_skipped(path, root):
                continue
            found.append(path)

    root_markdown = sorted(root.glob("*.md"))
    found.extend(root_markdown)
    return found


def find_missing(root: Path, canary: str) -> list[Path]:
    missing = []
    for path in find_files(root):
        text = path.read_text(encoding="utf-8")
        if canary not in text:
            missing.append(path)
    return missing


def insert_into_markdown(text: str, canary: str) -> str:
    comment = f"<!-- {canary} -->"
    stripped = text.lstrip("\ufeff")
    first_line = stripped.split("\n", 1)[0].strip()
    if first_line != FRONTMATTER_FENCE:
        return f"{comment}\n\n{text}"

    lines = stripped.split("\n")
    closing_index = None
    for index in range(1, len(lines)):
        if lines[index].strip() == FRONTMATTER_FENCE:
            closing_index = index
            break
    if closing_index is None:
        return f"{comment}\n\n{text}"

    head = lines[: closing_index + 1]
    rest = lines[closing_index + 1 :]
    next_line_is_blank = len(rest) > 0 and rest[0].strip() == ""
    if next_line_is_blank:
        new_lines = head + [comment] + rest
    else:
        new_lines = head + [comment, ""] + rest
    return "\n".join(new_lines)


def prepend_visible_line(text: str, canary: str) -> str:
    return f"{canary}\n\n{text.lstrip()}"


def insert_into_hash_comment_file(text: str, canary: str) -> str:
    comment = f"# {canary}"
    if not text.startswith("#!"):
        return f"{comment}\n{text}"

    # A shebang has to stay on line 1.
    shebang, _, remainder = text.partition("\n")
    return f"{shebang}\n{comment}\n{remainder}"


def add_canary(path: Path, root: Path, canary: str) -> bool:
    """Insert the canary into one file. Returns False when it was already there."""
    text = path.read_text(encoding="utf-8")
    if canary in text:
        return False

    is_root_level = path.parent == root
    if is_root_level:
        new_text = prepend_visible_line(text, canary)
    elif path.suffix == ".md":
        new_text = insert_into_markdown(text, canary)
    else:
        new_text = insert_into_hash_comment_file(text, canary)

    path.write_text(new_text, encoding="utf-8")
    return True


def run_check(root: Path) -> int:
    canary = read_canary(root)
    missing = find_missing(root, canary)
    if not missing:
        total = len(find_files(root))
        print(f"canary check passed: {total} files carry the canary")
        return 0

    print(f"{len(missing)} files are missing the canary from {CANARY_FILENAME}:")
    for path in missing:
        print(f"  {path.relative_to(root)}")
    print("Run: uv run python scripts/canary.py add")
    return 1


def run_add(root: Path) -> int:
    canary = read_canary(root)
    changed = 0
    for path in find_files(root):
        was_added = add_canary(path, root, canary)
        if was_added:
            changed += 1
    print(f"added the canary to {changed} files")
    return 0


def main(argv: list[str]) -> int:
    if len(argv) < 2 or argv[1] not in ("check", "add"):
        print(__doc__)
        return 2

    command = argv[1]
    root_argument = argv[2] if len(argv) > 2 else "."
    root = Path(root_argument).resolve()
    if command == "check":
        return run_check(root)
    return run_add(root)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
