#!/usr/bin/env python3
r"""Build Quartz content from the inbox.

Upload one paper per zip (or a standalone .md) to inbox/.  This script:
  1. safely extracts each zip,
  2. picks the main Markdown file,
  3. copies the paper's folder (Markdown + assets) into content/papers/<slug>/,
  4. converts LaTeX delimiters \(...\) / \[...\] to Quartz's $...$ / $$...$$,
  5. adds a YAML frontmatter title if it is missing.

The source zip is never modified.  The generated content/ directory is disposable.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import sys
import unicodedata
import uuid
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
INBOX = ROOT / "inbox"
CONTENT = ROOT / "content"
PAPERS = CONTENT / "papers"
WORK = ROOT / ".work"

# Safety limits for zips uploaded through GitHub's web UI.
MAX_ZIP_FILES = 600
MAX_ZIP_UNCOMPRESSED = 250 * 1024 * 1024  # 250 MiB
MAX_SINGLE_FILE = 50 * 1024 * 1024  # 50 MiB
IGNORED_NAMES = {".DS_Store", "Thumbs.db", "__MACOSX", ".git", ".obsidian", ".trash"}


def log(message: str) -> None:
    print(message, flush=True)


def split_blockquote(line: str) -> tuple[str, str]:
    """Return (blockquote prefix, rest) for a line without its newline."""
    m = re.match(r"^((?:[ \t]{0,3}>[ \t]?)*)(.*)$", line)
    if not m:
        return "", line
    return m.group(1), m.group(2)


def slugify(stem: str) -> str:
    normalized = unicodedata.normalize("NFKD", stem)
    ascii_only = normalized.encode("ascii", "ignore").decode("ascii")
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", ascii_only).strip("-").lower()
    if not slug:
        slug = "paper-" + hashlib.sha1(stem.encode("utf-8")).hexdigest()[:8]
    return slug


def title_from_markdown(body: str) -> str | None:
    """First level-1 heading, outside fenced code blocks."""
    in_fence = False
    fence_char = ""
    for raw_line in body.splitlines():
        line = raw_line.rstrip("\n")
        _, rest = split_blockquote(line)
        if in_fence:
            if re.match(r"^\s{0,3}" + re.escape(fence_char) + r"{3,}\s*$", rest):
                in_fence = False
            continue
        fence = re.match(r"^\s{0,3}(`{3,}|~{3,})", rest)
        if fence:
            in_fence = True
            fence_char = fence.group(1)[0]
            continue
        m = re.match(r"^\s{0,3}#\s+(.+?)\s*#*\s*$", rest)
        if m:
            title = m.group(1).strip()
            # strip common inline Markdown around the heading text
            title = re.sub(r"!\[([^\]]*)\]\([^)]*\)", r"\1", title)
            title = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", title)
            title = re.sub(r"[*_`~]+", "", title)
            return title.strip() or None
    return None


def split_frontmatter(text: str) -> tuple[str | None, str]:
    """Return (frontmatter including delimiters, body). Only YAML --- is handled."""
    if text.startswith("\ufeff"):
        text = text[1:]
    if not text.startswith("---"):
        return None, text
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].strip() != "---":
        return None, text
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            return "".join(lines[: i + 1]), "".join(lines[i + 1 :])
    return None, text


def yaml_quote(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def clean_inline_heading(value: str) -> str:
    value = re.sub(r"!\[([^\]]*)\]\([^)]*\)", r"\1", value)
    value = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", value)
    value = re.sub(r"[*_`~]+", "", value)
    return value.strip()


def remove_first_h1(body: str, title: str) -> str:
    """Drop the first H1 when it duplicates the frontmatter title.

    Quartz renders the frontmatter title as the page's article title, so keeping
    the Markdown H1 as well would show the title twice.
    """
    lines = body.splitlines(keepends=True)
    in_fence = False
    fence_char = ""
    for i, raw_line in enumerate(lines):
        line = raw_line[:-1] if raw_line.endswith("\n") else raw_line
        _, rest = split_blockquote(line)
        if in_fence:
            if re.match(r"^\s{0,3}" + re.escape(fence_char) + r"{3,}\s*$", rest):
                in_fence = False
            continue
        fence = re.match(r"^\s{0,3}(`{3,}|~{3,})", rest)
        if fence:
            in_fence = True
            fence_char = fence.group(1)[0]
            continue
        m = re.match(r"^\s{0,3}#\s+(.+?)\s*#*\s*$", rest)
        if m:
            heading = clean_inline_heading(m.group(1))
            if heading.casefold() == title.strip().casefold():
                del lines[i]
                if i < len(lines) and not lines[i].strip():
                    del lines[i]
                return "".join(lines)
            return body
    return body


def add_title(text: str, fallback: str) -> tuple[str, str]:
    """Ensure the Markdown has a title in YAML frontmatter. Return (text, title)."""
    fm, body = split_frontmatter(text)
    title = None
    if fm is not None:
        m = re.search(r"^title\s*:\s*(.+?)\s*$", fm, flags=re.M)
        if m:
            raw = m.group(1).strip()
            if raw and not raw.startswith(("|", ">")):
                # The title we wrote ourselves is a JSON-quoted YAML scalar.
                # Decode it so a second add_title() call (or an existing
                # hand-written quoted title) returns the real title instead of
                # a string containing backslash escapes.
                if raw.startswith('"') and raw.endswith('"'):
                    try:
                        decoded = json.loads(raw)
                        title = decoded if isinstance(decoded, str) else raw[1:-1]
                    except json.JSONDecodeError:
                        title = raw[1:-1].replace('\\"', '"').replace("\\\\", "\\")
                elif raw.startswith("'") and raw.endswith("'"):
                    title = raw[1:-1].replace("''", "'")
                else:
                    title = raw
    if title is None:
        title = title_from_markdown(body) or fallback

    if fm is None:
        new_fm = "---\n" + f"title: {yaml_quote(title)}\n" + "---\n\n"
        return new_fm + remove_first_h1(body, title), title

    if not re.search(r"^title\s*:", fm, flags=re.M):
        # Insert the title just before the closing delimiter.
        fm_lines = fm.splitlines(keepends=True)
        if fm_lines and fm_lines[-1].strip() == "---":
            fm_lines.insert(len(fm_lines) - 1, f"title: {yaml_quote(title)}\n")
            fm = "".join(fm_lines)
    return fm + remove_first_h1(body, title), title


def protect_code(text: str) -> tuple[str, dict[str, str]]:
    """Replace fenced code blocks and inline code spans with placeholders."""
    placeholders: dict[str, str] = {}
    lines = text.splitlines(keepends=True)
    out: list[str] = []
    i = 0

    def token(original: str) -> str:
        key = f"\x00CODE{len(placeholders)}\x00"
        placeholders[key] = original
        return key

    while i < len(lines):
        line = lines[i]
        no_nl = line[:-1] if line.endswith("\n") else line
        _, rest = split_blockquote(no_nl)
        fence = re.match(r"^\s{0,3}(`{3,}|~{3,})", rest)
        if fence:
            fence_char = fence.group(1)[0]
            block = [line]
            i += 1
            while i < len(lines):
                block.append(lines[i])
                inner_no_nl = lines[i][:-1] if lines[i].endswith("\n") else lines[i]
                _, inner_rest = split_blockquote(inner_no_nl)
                if re.match(r"^\s{0,3}" + re.escape(fence_char) + r"{3,}\s*$", inner_rest):
                    i += 1
                    break
                i += 1
            out.append(token("".join(block)))
        else:
            # Inline code spans cannot contain a newline. Protect them per line.
            def inline_repl(m: re.Match[str]) -> str:
                return token(m.group(0))

            out.append(re.sub(r"`[^`\n]+`", inline_repl, line))
            i += 1
    return "".join(out), placeholders


def convert_display_math(text: str) -> str:
    r"""Convert standalone \[ ... \] blocks to $$ ... $$ lines, keeping blockquotes."""
    lines = text.splitlines(keepends=True)
    out: list[str] = []
    in_display = False
    opened_line = 0

    for lineno, line in enumerate(lines, 1):
        nl = "\n" if line.endswith("\n") else ""
        body = line[:-1] if nl else line
        prefix, rest = split_blockquote(body)
        stripped = rest.strip()

        if in_display:
            if stripped == r"\]":
                out.append(prefix + "$$" + nl)
                in_display = False
            else:
                out.append(line)
            continue

        if stripped == r"\[":
            out.append(prefix + "$$" + nl)
            in_display = True
            opened_line = lineno
        elif stripped.startswith(r"\[") and stripped.endswith(r"\]") and len(stripped) >= 4:
            inner = stripped[2:-2].strip()
            # Quartz expects $$ delimiters on their own lines for block math.
            out.append(prefix + "$$" + nl)
            out.append(prefix + inner + nl)
            out.append(prefix + "$$" + nl)
        else:
            out.append(line)

    if in_display:
        log(f"WARNING: display math opened at line {opened_line} has no closing \\]")
    return "".join(out)


def normalize_dollar_display(text: str) -> str:
    r"""Put single-line $$...$$ display math on its own lines.

    Quartz (remark-math) expects block math delimiters on separate lines.
    Several papers in this repository write display equations as
    ``$$...$$`` on one line, sometimes indented inside a list.  Convert those
    to the multi-line form while leaving already-multi-line $$ blocks alone.
    Code has already been replaced by placeholders before this runs.
    """
    lines = text.splitlines(keepends=True)
    out: list[str] = []
    in_display = False

    for line in lines:
        nl = "\n" if line.endswith("\n") else ""
        body = line[:-1] if nl else line
        prefix, rest = split_blockquote(body)
        stripped = rest.strip()

        if in_display:
            out.append(line)
            if stripped == "$$":
                in_display = False
            continue

        if stripped == "$$":
            out.append(line)
            in_display = True
            continue

        # Single-line $$...$$ (possibly indented inside a list item).
        if (
            stripped.startswith("$$")
            and stripped.endswith("$$")
            and stripped.count("$$") == 2
            and len(stripped) > 4
        ):
            indent_match = re.match(r"^[ \t]*", rest)
            indent = indent_match.group(0) if indent_match else ""
            inner = stripped[2:-2].strip()
            out.append(prefix + indent + "$$" + nl)
            out.append(prefix + indent + inner + nl)
            out.append(prefix + indent + "$$" + nl)
        else:
            out.append(line)
    return "".join(out)


def convert_inline_math(text: str) -> str:
    r"""Convert \(...\) to $...$ (after code protection)."""

    def repl(m: re.Match[str]) -> str:
        inner = m.group(1).strip().replace("\n", " ")
        return "$" + inner + "$"

    return re.sub(r"\\\((.+?)\\\)", repl, text, flags=re.S)


def convert_math(text: str) -> str:
    protected, placeholders = protect_code(text)
    protected = normalize_dollar_display(protected)
    protected = convert_display_math(protected)
    protected = convert_inline_math(protected)
    for key, original in placeholders.items():
        protected = protected.replace(key, original)
    return protected


def safe_extract(zf: zipfile.ZipFile, destination: Path, label: str) -> None:
    infos = zf.infolist()
    if len(infos) > MAX_ZIP_FILES:
        raise ValueError(f"{label}: too many files in zip ({len(infos)} > {MAX_ZIP_FILES})")
    total = 0
    for info in infos:
        name = info.filename.replace("\\", "/")
        if not name or name.endswith("/"):
            continue
        if name.startswith("/") or re.match(r"^[A-Za-z]:", name):
            raise ValueError(f"{label}: absolute path in zip: {info.filename!r}")
        parts = [p for p in name.split("/") if p not in ("", ".")]
        if any(p == ".." for p in parts):
            raise ValueError(f"{label}: path traversal in zip: {info.filename!r}")
        mode = (info.external_attr >> 16) & 0o170000
        if mode == 0o120000:
            raise ValueError(f"{label}: symlink in zip: {info.filename!r}")
        if info.file_size > MAX_SINGLE_FILE:
            raise ValueError(f"{label}: file too large ({info.file_size} bytes): {info.filename!r}")
        total += info.file_size
        if total > MAX_ZIP_UNCOMPRESSED:
            raise ValueError(f"{label}: zip expands beyond {MAX_ZIP_UNCOMPRESSED} bytes")
        normalized = "/".join(parts)
        target = destination / normalized
        target.parent.mkdir(parents=True, exist_ok=True)
        with zf.open(info) as src, open(target, "wb") as dst:
            shutil.copyfileobj(src, dst)


def find_main_markdown(extracted: Path, zip_stem: str) -> Path:
    candidates = [
        p
        for p in extracted.rglob("*")
        if p.is_file()
        and p.suffix.lower() in {".md", ".markdown"}
        and not any(part in IGNORED_NAMES for part in p.parts)
    ]
    if not candidates:
        raise ValueError(f"{zip_stem}: no Markdown file found")
    if len(candidates) == 1:
        return candidates[0]

    wanted = {zip_stem.lower(), "index", "readme"}
    exact = [p for p in candidates if p.stem.lower() in wanted]
    if exact:
        # Prefer index.md, then a file matching the zip name, then README.
        for key in ("index", zip_stem.lower(), "readme"):
            for p in exact:
                if p.stem.lower() == key:
                    return p
    return max(candidates, key=lambda p: p.stat().st_size)


def copy_paper_tree(src_dir: Path, dest: Path) -> None:
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True, exist_ok=True)
    for item in sorted(src_dir.iterdir()):
        if item.name in IGNORED_NAMES or item.name.startswith("."):
            continue
        if item.is_dir():
            shutil.copytree(
                item,
                dest / item.name,
                ignore=shutil.ignore_patterns(*IGNORED_NAMES, ".git", ".obsidian", "__MACOSX"),
                dirs_exist_ok=True,
            )
        elif item.is_file():
            shutil.copy2(item, dest / item.name)


def process_zip(path: Path, used_slugs: set[str]) -> tuple[str, str, str]:
    zip_stem = path.stem
    slug = slugify(zip_stem)
    base = slug
    n = 2
    while slug in used_slugs:
        slug = f"{base}-{n}"
        n += 1
    used_slugs.add(slug)

    WORK.mkdir(parents=True, exist_ok=True)
    extracted = WORK / f"paper-store-{uuid.uuid4().hex}"
    extracted.mkdir(parents=True, exist_ok=True)
    try:
        with zipfile.ZipFile(path) as zf:
            safe_extract(zf, extracted, path.name)
        main_md = find_main_markdown(extracted, zip_stem)
        dest = PAPERS / slug
        copy_paper_tree(main_md.parent, dest)

        # Publish the main note at /papers/<slug>/ by making it the folder index.
        main_dest = dest / "index.md"
        original_main = dest / main_md.name
        if original_main != main_dest:
            original_main.replace(main_dest)

        # Convert every Markdown in the bundle, but only the main file gets
        # the zip-derived fallback title.
        for md in sorted(dest.rglob("*")):
            if not md.is_file() or md.suffix.lower() not in {".md", ".markdown"}:
                continue
            raw = md.read_text(encoding="utf-8", errors="replace")
            converted = convert_math(raw)
            is_main = md == main_dest
            converted, title = add_title(converted, zip_stem if is_main else md.stem)
            md.write_text(converted, encoding="utf-8", newline="\n")
        _, title = add_title(main_dest.read_text(encoding="utf-8"), zip_stem)
        return slug, title, str(main_dest.relative_to(ROOT))
    finally:
        shutil.rmtree(extracted, ignore_errors=True)


def process_markdown(path: Path, used_slugs: set[str]) -> tuple[str, str, str]:
    stem = path.stem
    slug = slugify(stem)
    base = slug
    n = 2
    while slug in used_slugs:
        slug = f"{base}-{n}"
        n += 1
    used_slugs.add(slug)
    dest = PAPERS / slug
    dest.mkdir(parents=True, exist_ok=True)
    raw = path.read_text(encoding="utf-8", errors="replace")
    converted = convert_math(raw)
    converted, title = add_title(converted, stem)
    md = dest / "index.md"
    md.write_text(converted, encoding="utf-8", newline="\n")
    return slug, title, str(md.relative_to(ROOT))


def main() -> int:
    if not INBOX.exists():
        INBOX.mkdir(parents=True, exist_ok=True)

    # Rebuild content from scratch so deleting an inbox zip removes its paper.
    if CONTENT.exists():
        shutil.rmtree(CONTENT)
    PAPERS.mkdir(parents=True, exist_ok=True)

    used_slugs: set[str] = set()
    papers: list[tuple[str, str, str]] = []
    errors: list[str] = []

    for path in sorted(INBOX.iterdir(), key=lambda p: p.name.lower()):
        if path.name in IGNORED_NAMES or path.name.startswith("."):
            continue
        try:
            if path.is_file() and path.suffix.lower() == ".zip":
                result = process_zip(path, used_slugs)
            elif path.is_file() and path.suffix.lower() in {".md", ".markdown"}:
                result = process_markdown(path, used_slugs)
            else:
                continue
            papers.append(result)
            log(f"OK  {path.name} -> /papers/{result[0]}/  | {result[1]}")
        except Exception as exc:  # keep going so one bad zip doesn't hide others
            errors.append(f"{path.name}: {exc}")
            log(f"ERR {path.name}: {exc}")

    # A small hand-built library index, used on both the home page and /papers/.
    paper_lines: list[str] = []
    if papers:
        for slug, title, _ in sorted(papers, key=lambda p: p[1].casefold()):
            safe_title = title.replace("[", r"\[").replace("]", r"\]")
            paper_lines.append(f"- [{safe_title}](./{slug}/)")
    else:
        paper_lines.append("还没有论文。把 Markdown + 图片的 zip 上传到 GitHub 仓库的 `inbox/` 即可。")

    home_lines = [
        "---",
        "title: Paper Store",
        "---",
        "",
        "论文阅读库。",
        "",
        f"共 {len(papers)} 篇。",
        "",
        *paper_lines,
        "",
    ]
    (CONTENT / "index.md").write_text("\n".join(home_lines), encoding="utf-8", newline="\n")

    library_lines = [
        "---",
        "title: 论文库",
        "---",
        "",
        f"共 {len(papers)} 篇。",
        "",
        *paper_lines,
        "",
    ]
    (PAPERS / "index.md").write_text("\n".join(library_lines), encoding="utf-8", newline="\n")

    log(f"Prepared {len(papers)} paper(s) in {CONTENT}")
    if errors:
        log("Some inbox files failed:")
        for err in errors:
            log(f"  - {err}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
