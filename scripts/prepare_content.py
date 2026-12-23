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
import posixpath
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
CUDA_SOURCE = ROOT / "cuda-guide"
CUDA = CONTENT / "cuda-programming-guide"
WORK = ROOT / ".work"

# Order used by the original MkDocs navigation.  Chapter files are flat in
# cuda-guide/chapters/; the landing page groups them into the five parts.
CUDA_PARTS = [
    (
        "part1-intro",
        "第一部分：CUDA 简介",
        ["01-introduction", "02-programming-model", "03-cuda-platform"],
    ),
    (
        "part2-basics",
        "第二部分：CUDA GPU 编程",
        [
            "04-cuda-cpp-intro",
            "05-simt-kernels",
            "06-async-execution",
            "07-unified-memory",
            "08-nvcc",
        ],
    ),
    (
        "part3-advanced",
        "第三部分：高级 CUDA",
        [
            "09-advanced-apis",
            "10-advanced-kernel",
            "11-driver-api",
            "12-multi-gpu",
            "13-feature-survey",
        ],
    ),
    (
        "part4-special",
        "第四部分：CUDA 高级特性",
        [
            "14-unified-memory",
            "15-cuda-graphs",
            "16-stream-memory",
            "17-cooperative-groups",
            "18-dependent-launch",
            "19-green-contexts",
            "20-lazy-loading",
            "21-error-log",
            "22-async-barriers",
            "23-pipelines",
            "24-async-copies",
            "25-cluster-launch",
            "26-l2-cache",
            "27-memory-sync",
            "28-ipc",
            "29-virtual-memory",
            "30-extended-gpu-memory",
            "31-dynamic-parallelism",
            "32-interop",
            "33-driver-entry",
        ],
    ),
    (
        "part5-appendices",
        "第五部分：技术附录",
        [
            "34-compute-capabilities",
            "35-env-variables",
            "36-cpp-support",
            "37-language-extensions",
            "38-floating-point",
            "39-device-apis",
            "40-memory-model",
            "41-execution-model",
        ],
    ),
]

CUDA_CHAPTER_PART = {
    slug: part_slug for part_slug, _title, slugs in CUDA_PARTS for slug in slugs
}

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
    r"""Convert \[ ... \] blocks to $$ ... $$ lines, keeping blockquotes.

    Handles all three shapes used by the notes:
      * a one-line ``\[ x = y \]``;
      * ``\[`` and ``\]`` on their own lines;
      * an opening line that already contains the first formula line, and a
        closing line that contains the last formula line (common in the CUDA
        guide's ``\begin{split}`` blocks).
    """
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
            elif stripped.endswith(r"\]"):
                before = stripped[:-2].rstrip()
                if before:
                    out.append(prefix + before + nl)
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
        elif stripped.startswith(r"\["):
            after = stripped[2:].strip()
            out.append(prefix + "$$" + nl)
            if after:
                out.append(prefix + after + nl)
            in_display = True
            opened_line = lineno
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


def escape_wikilinks(text: str) -> str:
    r"""Stop Quartz from treating literal [[...]] as wiki links.

    The CUDA translation contains C++ attributes such as ``[[deprecated]]``,
    C++ draft references such as ``[[intro.progress]]``, and footnote-style
    labels such as ``[[1]](#fn-...)``.  Quartz resolves ``[[...]]`` as wiki
    links, which produces wrong links and warnings.  Convert real Markdown
    links to single-bracket labels and escape the remaining literal pairs.
    """
    title = re.compile(r"\[\[([^\]]+)\]\]\(")
    text = title.sub(r"[\1](", text)
    literal = re.compile(r"\[\[([^\]]+)\]\]")
    return literal.sub(r"\\[\\[\1\\]\\]", text)


def convert_math(text: str) -> str:
    protected, placeholders = protect_code(text)
    protected = normalize_dollar_display(protected)
    protected = convert_display_math(protected)
    protected = convert_inline_math(protected)
    protected = escape_wikilinks(protected)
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


# ---------------------------------------------------------------------------
# CUDA Programming Guide
#
# The guide is committed as source in cuda-guide/ and copied to the separate
# /cuda-programming-guide/ section.  Unlike papers, it is not managed through
# inbox/: its pages, images and navigation all live in the repository.
# ---------------------------------------------------------------------------

CUDA_TRAILING_TOC_RE = re.compile(
    r"^\s*(?:本页内容|本页|在本页面|在本页|On this page|在此页面上)\s*$"
)
CUDA_LINK_RE = re.compile(r'(?<!!)\[([^\]]*)\]\(([^)\s]+)(\s+"[^"]*")?\)')


def _cuda_h1_indices(lines: list[str]) -> list[int]:
    """Line indexes of H1 headings outside fenced code blocks."""
    indices: list[int] = []
    in_fence = False
    fence_char = ""
    for i, raw in enumerate(lines):
        line = raw.rstrip("\n")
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
        if re.match(r"^#\s+", rest):
            indices.append(i)
    return indices


def strip_cuda_page_header(text: str) -> str:
    """Remove the per-page translation banner and the duplicated first H1.

    Every chapter/part page starts with:
        # short title
        > 本文档为 [...](...) 官方文档中文翻译版
        > 原文地址：[...](...)
        ---
        本页面是否有帮助？
        # real page title
        ...
    The reader only needs the real page title and the body.
    """
    lines = text.splitlines(keepends=True)
    h1s = _cuda_h1_indices(lines)
    if len(h1s) >= 2:
        between = "".join(lines[h1s[0]:h1s[1]])
        if "本文档为" in between and "官方文档中文翻译版" in between:
            return "".join(lines[h1s[1]:])
    return text


def strip_cuda_trailing_toc(text: str) -> str:
    """Drop the MkDocs ``本页内容``/``On this page`` stand-alone footer."""
    lines = text.splitlines(keepends=True)
    while lines and not lines[-1].strip():
        lines.pop()
    while lines and CUDA_TRAILING_TOC_RE.match(lines[-1].rstrip("\n")):
        lines.pop()
        while lines and not lines[-1].strip():
            lines.pop()
    return "".join(lines).rstrip() + "\n"


_ADMONITION_TITLES = {
    "note": "注意",
    "tip": "提示",
    "hint": "提示",
    "warning": "警告",
    "important": "重要",
    "info": "信息",
    "caution": "小心",
    "danger": "危险",
    "example": "示例",
    "question": "问题",
    "quote": "引用",
    "success": "成功",
    "failure": "失败",
    "bug": "缺陷",
    "abstract": "摘要",
    "todo": "待办",
}


def convert_admonitions(text: str) -> str:
    """Convert MkDocs ``!!! note "注意"`` blocks to readable blockquotes."""
    lines = text.splitlines(keepends=True)
    out: list[str] = []
    i = 0
    while i < len(lines):
        raw = lines[i]
        body = raw.rstrip("\n")
        m = re.match(r'^([ \t]*)!!!\s+([A-Za-z]+)(?:\s+"([^"]*)")?\s*$', body)
        if not m:
            out.append(raw)
            i += 1
            continue

        indent = m.group(1)
        kind = m.group(2).lower()
        title = m.group(3) or _ADMONITION_TITLES.get(kind, kind)
        i += 1
        body_lines: list[tuple[str, str]] = []
        while i < len(lines):
            raw2 = lines[i]
            line2 = raw2.rstrip("\n")
            if not line2.strip():
                body_lines.append(("", raw2))
                i += 1
                continue
            rest2 = line2[len(indent):] if indent and line2.startswith(indent) else line2
            if re.match(r"^(?: {4}|\t)", rest2) and (not indent or line2.startswith(indent)):
                content = rest2[4:] if rest2.startswith("    ") else rest2[1:]
                body_lines.append((content, raw2))
                i += 1
                continue
            break

        while body_lines and not body_lines[-1][0].strip():
            body_lines.pop()

        out.append(f"{indent}> **{title}**\n")
        out.append(f"{indent}>\n")
        for content, _ in body_lines:
            if content.strip():
                out.append(f"{indent}> {content}\n")
            else:
                out.append(f"{indent}>\n")
        out.append("\n")

    return "".join(out)


def build_cuda_link_map(source_dir: Path) -> dict[str, str]:
    """Map old NVIDIA/MkDocs basenames to targets relative to the guide root.

    Chapter targets are nested under their part, e.g.
    ``part1-intro/01-introduction``; part targets are just ``part1-intro``.
    """
    mapping: dict[str, str] = {}
    for p in sorted((source_dir / "chapters").glob("*.md")):
        raw = p.read_text(encoding="utf-8", errors="replace")
        part_slug = CUDA_CHAPTER_PART.get(p.stem)
        target = f"{part_slug}/{p.stem}" if part_slug else p.stem
        m = re.search(
            r"原文地址：\[https://docs\.nvidia\.com/cuda/cuda-programming-guide/([^\]\s]+)\]",
            raw,
        )
        if m:
            mapping[Path(m.group(1)).name] = target
        # Links from the guide landing page (chapters/01-introduction.md).
        mapping[p.name] = target
    # A handful of legacy links in the device API appendix use index.html for
    # the language-extensions page's warp-vote section.
    mapping.setdefault("index.html", "part5-appendices/37-language-extensions")
    # Spelling variants left behind by the upstream translation.
    mapping.setdefault("interprocess-communication.html", "part4-special/28-ipc")
    mapping.setdefault(
        "__shared__-memory.html", "part5-appendices/37-language-extensions"
    )
    return mapping


def _relative_from_guide_root(target: str, current_dir: str) -> str:
    rel = posixpath.relpath(target.rstrip("/"), start=current_dir or ".")
    if not rel.startswith("."):
        rel = "./" + rel
    return rel + "/"


def rewrite_cuda_links(text: str, current_dir: str, mapping: dict[str, str]) -> str:
    """Point old chapter links at the nested part/chapter pages.

    Page links are rewritten; old English section anchors are dropped because
    the translated headings have new Quartz-generated anchors.  Same-page
    #anchors and external links are left untouched.
    """
    def repl(m: re.Match[str]) -> str:
        label, target, title = m.group(1), m.group(2), m.group(3) or ""
        if re.match(r"^(?:https?:|mailto:|//|#)", target):
            return m.group(0)
        path = target.split("#", 1)[0]
        if not path:
            return m.group(0)
        base = path.rstrip("/").rsplit("/", 1)[-1]
        slug = mapping.get(base)
        if not slug and base.lower().endswith(".md"):
            slug = mapping.get(base[:-3] + ".md") or mapping.get(base[:-3])
        if not slug:
            return m.group(0)
        return f"[{label}]({_relative_from_guide_root(slug, current_dir)}{title})"

    return CUDA_LINK_RE.sub(repl, text)


def rewrite_cuda_images(text: str, current_dir: str) -> str:
    """Rewrite ../images/... for pages that now sit two levels below the root."""

    def repl(m: re.Match[str]) -> str:
        alt, target = m.group(1), m.group(2)
        if not (target.startswith("../images/") or target.startswith("images/")):
            return m.group(0)
        name = Path(target).name
        return f"![{alt}]({_relative_from_guide_root(f'images/{name}', current_dir).rstrip('/')})"

    return re.sub(r"!\[([^\]]*)\]\(([^)\s]+)\)", repl, text)


def cuda_page_title(raw: str) -> str:
    stripped = strip_cuda_page_header(raw)
    return title_from_markdown(stripped) or "CUDA 编程指南"


def add_cuda_alias(text: str, alias: str) -> str:
    """Add an old flat URL as an alias so existing bookmarks keep working."""
    fm, body = split_frontmatter(text)
    if fm is None:
        return text
    lines = fm.splitlines(keepends=True)
    if not lines or lines[-1].strip() != "---":
        return text
    lines.insert(len(lines) - 1, f"aliases: [{yaml_quote(alias)}]\n")
    return "".join(lines) + body


def fix_cuda_function_examples(text: str) -> str:
    r"""Protect pseudo-links in the floating-point conversion tables.

    The source writes ``__fadd_[rn,rz,ru,rd](x, y)`` outside backticks; in
    Markdown this becomes a link whose target is ``x``.  It is a C/C++
    function signature, not a link, so wrap the whole call in inline code.
    """
    pattern = re.compile(r"(?<!`)(__[A-Za-z0-9]+_)\[rn,rz,ru,rd\]\(([^)\n]*)\)")
    return pattern.sub(
        lambda m: f"`{m.group(1)}[rn,rz,ru,rd]({m.group(2)})`",
        text,
    )


def build_cuda_toc(source_dir: Path) -> str:
    lines = ["## 📚 文档目录", ""]
    for part_slug, part_title, slugs in CUDA_PARTS:
        lines.append(f"### {part_title}")
        lines.append("")
        lines.append(f"- [概述](./{part_slug}/)")
        for slug in slugs:
            p = source_dir / "chapters" / f"{slug}.md"
            title = cuda_page_title(p.read_text(encoding="utf-8", errors="replace"))
            safe_title = title.replace("[", r"\[").replace("]", r"\]")
            lines.append(f"- [{safe_title}](./{part_slug}/{slug}/)")
        lines.append("")
    lines.append("- [项目说明（README）](./about/)")
    lines.append("")
    return "\n".join(lines)


def prepare_cuda_guide() -> int:
    """Copy and transform the CUDA guide into content/cuda-programming-guide/."""
    if not CUDA_SOURCE.exists() or not (CUDA_SOURCE / "chapters").exists():
        raise RuntimeError(f"CUDA guide source not found: {CUDA_SOURCE}")

    if CUDA.exists():
        shutil.rmtree(CUDA)
    (CUDA / "images").mkdir(parents=True, exist_ok=True)

    mapping = build_cuda_link_map(CUDA_SOURCE)

    # All images referenced by the guide live at
    # /cuda-programming-guide/images/; image paths in nested chapter pages are
    # rewritten below to ../../images/....
    for img in sorted((CUDA_SOURCE / "images").iterdir()):
        if img.is_file() and img.name not in IGNORED_NAMES:
            shutil.copy2(img, CUDA / "images" / img.name)

    # Landing page: keep the original intro / concepts / translation notes,
    # replace its MkDocs HTML cards with a complete, Quartz-friendly contents.
    landing = (CUDA_SOURCE / "index.md").read_text(encoding="utf-8", errors="replace")
    toc = build_cuda_toc(CUDA_SOURCE)
    landing = re.sub(
        r"## 📚 文档结构.*?(?=## 🔑 核心概念速查)",
        lambda _m: toc + "\n---\n\n",
        landing,
        flags=re.S,
    )
    landing = re.sub(r"</?div[^>]*>\s*\n?", "", landing)
    landing = re.sub(r"\{\s*\.md-button[^}]*\}", "", landing)
    landing = rewrite_cuda_links(landing, "", mapping)
    landing = rewrite_cuda_images(landing, "")
    landing = convert_math(landing)
    landing, _ = add_title(landing, "CUDA 编程指南（中文版）")
    (CUDA / "index.md").write_text(landing, encoding="utf-8", newline="\n")

    # README is kept as a small "about" page so every Markdown file from the
    # project is represented, without mixing project instructions into the guide.
    readme = CUDA_SOURCE / "README.md"
    if readme.exists():
        raw = readme.read_text(encoding="utf-8", errors="replace")
        raw = rewrite_cuda_links(raw, "about", mapping)
        raw = rewrite_cuda_images(raw, "about")
        raw = convert_math(raw)
        raw, _ = add_title(raw, "项目说明")
        about_dir = CUDA / "about"
        about_dir.mkdir(parents=True, exist_ok=True)
        (about_dir / "index.md").write_text(raw, encoding="utf-8", newline="\n")

    chapter_count = 0
    for part_slug, _part_title, slugs in CUDA_PARTS:
        # The part overview is the folder index, so Explorer can show it as a
        # collapsible parent of its chapters (1. -> 1.1, 1.2, 1.3).
        part_path = CUDA_SOURCE / "chapters" / f"{part_slug}.md"
        raw = part_path.read_text(encoding="utf-8", errors="replace")
        raw = strip_cuda_page_header(raw)
        raw = strip_cuda_trailing_toc(raw)
        raw = rewrite_cuda_links(raw, part_slug, mapping)
        raw = rewrite_cuda_images(raw, part_slug)
        raw = convert_admonitions(raw)
        raw = convert_math(raw)
        raw, _ = add_title(raw, part_slug)
        part_dir = CUDA / part_slug
        part_dir.mkdir(parents=True, exist_ok=True)
        (part_dir / "index.md").write_text(raw, encoding="utf-8", newline="\n")

        for slug in slugs:
            p = CUDA_SOURCE / "chapters" / f"{slug}.md"
            raw = p.read_text(encoding="utf-8", errors="replace")
            raw = strip_cuda_page_header(raw)
            raw = strip_cuda_trailing_toc(raw)
            raw = rewrite_cuda_links(raw, f"{part_slug}/{slug}", mapping)
            raw = rewrite_cuda_images(raw, f"{part_slug}/{slug}")
            raw = convert_admonitions(raw)
            raw = fix_cuda_function_examples(raw)
            raw = convert_math(raw)
            raw, _ = add_title(raw, p.stem)
            # The /index suffix makes alias-redirects emit
            # <old-slug>/index.html (a directory URL), matching the old URL.
            raw = add_cuda_alias(raw, f"/cuda-programming-guide/{slug}/index")
            dest = part_dir / slug
            dest.mkdir(parents=True, exist_ok=True)
            (dest / "index.md").write_text(raw, encoding="utf-8", newline="\n")
            chapter_count += 1

    log(
        f"OK  CUDA guide -> /cuda-programming-guide/  | "
        f"{chapter_count} chapters + landing + about"
    )
    return chapter_count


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

    cuda_chapters = 0
    try:
        cuda_chapters = prepare_cuda_guide()
    except Exception as exc:  # keep the paper library available if the guide is broken
        errors.append(f"CUDA guide: {exc}")
        log(f"ERR CUDA guide: {exc}")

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
        "论文阅读库与 CUDA 编程指南。",
        "",
        "## 📚 论文库",
        "",
        f"共 {len(papers)} 篇。",
        "",
        *paper_lines,
        "",
    ]
    if cuda_chapters:
        home_lines += [
            "---",
            "",
            "## 📘 CUDA 编程指南（中文版）",
            "",
            "NVIDIA CUDA Programming Guide 官方文档中文翻译版。",
            "",
            f"共 {cuda_chapters} 个章节页面 · [进入阅读 →](./cuda-programming-guide/)",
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
