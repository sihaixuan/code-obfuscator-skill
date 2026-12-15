#!/usr/bin/env python3
"""Recursively obfuscate the Python files of a directory with pyarmor.

Requires pyarmor 9.x (`pyarmor>=9,<10`); older major versions are rejected.

Workflow
--------
1. Recursively collect ``*.py`` files in the target directory.
2. If none are found, terminate with a clear message and no output.
3. Copy the whole directory to ``<target>/<basename>_混淆`` (default).
4. Split any file larger than 30 KiB (or over the code-object budget) into
   ``<stem>_n.py`` shards; the original path becomes an aggregation entry.
5. Obfuscate every Python file in the copy with pyarmor.

The script never modifies the source directory except for creating the
output directory inside it.
"""

from __future__ import annotations

import argparse
import ast
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Iterable, List, Sequence, Tuple

DEFAULT_SIZE_KIB = 30
DEFAULT_MAX_OBJECTS = 150  # pyarmor trial refuses >~200 code objects per file
DEFAULT_SUFFIX = "_混淆"
SKIP_DIRS = {
    "__pycache__",
    ".git",
    ".hg",
    ".svn",
    ".venv",
    "venv",
    "env",
    "node_modules",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".tox",
    "site-packages",
}
IMPORT_TEMPLATE = (
    "try:\n"
    "    from .{stem}_{idx} import *\n"
    "except ImportError:\n"
    "    from {stem}_{idx} import *\n"
)


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #
def find_pyarmor(explicit: str | None = None) -> str:
    """Locate the pyarmor CLI executable."""
    if explicit:
        found = Path(explicit)
        if not found.is_file():
            raise RuntimeError(f"pyarmor not found at: {found}")
        return str(found)

    found = shutil.which("pyarmor")
    if found:
        return found

    candidates = [
        Path(sys.executable).parent / "Scripts" / "pyarmor.exe",
        Path(sys.executable).parent / "Scripts" / "pyarmor",
        Path(sys.executable).parent / "bin" / "pyarmor",
        Path(sys.executable).parent / "pyarmor.exe",
    ]
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)

    raise RuntimeError(
        "pyarmor CLI not found. Install pyarmor 9.x with "
        '`python -m pip install -i https://pypi.org/simple "pyarmor>=9,<10"` '
        "or pass --pyarmor <path>."
    )


def parse_pyarmor_version(text: str) -> Tuple[int, int, int]:
    """Extract the first dotted version number from pyarmor --version output."""
    match = re.search(r"\b(\d+)\.(\d+)(?:\.(\d+))?", text)
    if not match:
        raise RuntimeError(f"Cannot parse pyarmor version from: {text!r}")
    return int(match.group(1)), int(match.group(2)), int(match.group(3) or 0)


def check_pyarmor_version(pyarmor: str) -> None:
    """Abort unless the resolved pyarmor CLI is a 9.x release."""
    completed = subprocess.run(
        [pyarmor, "--version"],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if completed.returncode != 0:
        raise RuntimeError(
            f"Failed to read pyarmor version: {completed.stdout.strip()}"
        )
    version = parse_pyarmor_version(completed.stdout)
    if version[0] != 9:
        major, minor, patch = version
        raise RuntimeError(
            f"pyarmor 9.x is required, but {major}.{minor}.{patch} was found at "
            f"{pyarmor}. Install it with "
            '`python -m pip install -i https://pypi.org/simple "pyarmor>=9,<10"` '
            "or pass --pyarmor <path> pointing to a 9.x executable."
        )


def collect_py_files(root: Path, excluded: set[Path]) -> List[Path]:
    """Return every .py file under *root*, skipping excluded directories."""
    result: List[Path] = []
    for dirpath, dirnames, filenames in os.walk(root):
        current = Path(dirpath).resolve()
        dirnames[:] = [
            d
            for d in dirnames
            if d not in SKIP_DIRS
            and not (current / d).resolve() in excluded
        ]
        for filename in filenames:
            if filename.endswith(".py"):
                result.append(Path(dirpath) / filename)
    return sorted(result)


def count_code_objects(node: ast.AST) -> int:
    """Approximate the number of code objects compiled from an AST node."""
    types = (
        ast.FunctionDef,
        ast.AsyncFunctionDef,
        ast.ClassDef,
        ast.Lambda,
        ast.ListComp,
        ast.DictComp,
        ast.SetComp,
        ast.GeneratorExp,
    )
    return sum(1 for child in ast.walk(node) if isinstance(child, types))


def is_main_guard(node: ast.AST) -> bool:
    """Detect ``if __name__ == '__main__':`` style top-level blocks."""
    if not isinstance(node, ast.If):
        return False
    test = node.test
    if not isinstance(test, ast.Compare) or len(test.ops) != 1:
        return False
    if not isinstance(test.ops[0], ast.Eq):
        return False
    left, right = test.left, test.comparators[0]
    names = {
        n.id
        for n in (left, right)
        if isinstance(n, ast.Name)
    }
    values = {
        n.value
        for n in (left, right)
        if isinstance(n, ast.Constant) and isinstance(n.value, str)
    }
    return "__name__" in names and "__main__" in values


def defines_dunder_all(node: ast.AST) -> bool:
    """Detect a top-level assignment to ``__all__``."""
    if isinstance(node, ast.Assign):
        return any(
            isinstance(t, ast.Name) and t.id == "__all__" for t in node.targets
        )
    if isinstance(node, ast.AnnAssign):
        return isinstance(node.target, ast.Name) and node.target.id == "__all__"
    return False


def is_docstring(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Expr)
        and isinstance(node.value, ast.Constant)
        and isinstance(node.value.value, str)
    )


# --------------------------------------------------------------------------- #
# splitting
# --------------------------------------------------------------------------- #
def build_chunks(
    source: str,
    filename: str,
    size_limit: int,
    object_limit: int,
) -> Tuple[List[str], str, str] | None:
    """Split source into chunks at complete top-level syntax boundaries.

    Returns ``(chunks, head_text, main_guard_text)`` or ``None`` when the file
    does not need splitting.
    """
    tree = ast.parse(source, filename=filename)
    lines = source.splitlines(keepends=True)
    nodes = tree.body
    if not nodes:
        return None

    head_indices: set[int] = set()
    if is_docstring(nodes[0]):
        head_indices.add(0)
    main_indices: set[int] = set()
    for index, node in enumerate(nodes):
        if isinstance(node, ast.ImportFrom) and node.module == "__future__":
            head_indices.add(index)
        if defines_dunder_all(node):
            head_indices.add(index)
        if is_main_guard(node):
            main_indices.add(index)

    split_indices = [
        i for i in range(len(nodes)) if i not in head_indices and i not in main_indices
    ]
    if not split_indices:
        return None

    total_bytes = len(source.encode("utf-8"))
    total_objects = sum(count_code_objects(nodes[i]) for i in split_indices)
    if total_bytes <= size_limit and total_objects <= object_limit:
        return None

    def start_line(index: int) -> int:
        return nodes[index - 1].end_lineno + 1 if index > 0 else 1

    def segment(index: int) -> str:
        begin = start_line(index)
        end = nodes[index].end_lineno
        return "".join(lines[begin - 1 : end])

    chunks: List[str] = []
    current: List[str] = []
    current_bytes = 0
    current_objects = 0
    for index in split_indices:
        text = segment(index)
        text_bytes = len(text.encode("utf-8"))
        text_objects = count_code_objects(nodes[index])
        if current and (
            current_bytes + text_bytes > size_limit
            or current_objects + text_objects > object_limit
        ):
            chunks.append("".join(current))
            current, current_bytes, current_objects = [], 0, 0
        current.append(text)
        current_bytes += text_bytes
        current_objects += text_objects
    if current:
        chunks.append("".join(current))
    if len(chunks) < 2:
        # A single unsplittable statement; leave it untouched rather than
        # producing a pointless shard.
        return None

    head_text = ""
    if head_indices:
        head_text = "".join(
            "".join(lines[start_line(i) - 1 : nodes[i].end_lineno])
            for i in sorted(head_indices)
        )
    main_text = ""
    if main_indices:
        main_text = "".join(
            "".join(lines[start_line(i) - 1 : nodes[i].end_lineno])
            for i in sorted(main_indices)
        )
    return chunks, head_text, main_text


def split_file(
    path: Path,
    size_limit: int,
    object_limit: int,
) -> bool:
    """Split one file in place. Return True when the file was split."""
    try:
        source = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        import tokenize

        with tokenize.open(path) as handle:
            source = handle.read()

    try:
        result = build_chunks(source, str(path), size_limit, object_limit)
    except SyntaxError as exc:
        raise RuntimeError(f"Cannot parse {path}: {exc}") from exc
    if result is None:
        return False

    chunks, head_text, main_text = result
    stem = path.stem
    future_lines = [
        line
        for line in head_text.splitlines(keepends=True)
        if line.lstrip().startswith("from __future__ import")
    ]

    for index, chunk in enumerate(chunks, start=1):
        shard_path = path.with_name(f"{stem}_{index}.py")
        parts = ["# -*- coding: utf-8 -*-\n"]
        parts.append(
            f"# Generated by python-obfuscator: shard {index}/{len(chunks)} "
            f"of {path.name}\n"
        )
        parts.extend(future_lines)
        if index > 1:
            for previous in range(1, index):
                parts.append(IMPORT_TEMPLATE.format(stem=stem, idx=previous))
        parts.append(chunk)
        if not chunk.endswith("\n"):
            parts.append("\n")
        shard_path.write_text("".join(parts), encoding="utf-8")

    aggregation = ["# -*- coding: utf-8 -*-\n"]
    aggregation.append(
        f"# Generated by python-obfuscator: aggregation entry for {path.name} "
        f"({len(chunks)} shards)\n"
    )
    aggregation.append(head_text)
    if head_text and not head_text.endswith("\n"):
        aggregation.append("\n")
    for index in range(1, len(chunks) + 1):
        aggregation.append(IMPORT_TEMPLATE.format(stem=stem, idx=index))
    aggregation.append(main_text)
    path.write_text("".join(aggregation), encoding="utf-8")
    return True


# --------------------------------------------------------------------------- #
# pipeline
# --------------------------------------------------------------------------- #
def run_pyarmor(pyarmor: str, stage: Path, obf_tmp: Path) -> Path:
    """Obfuscate the staged tree; return the path to its mirrored output."""
    command = [pyarmor, "gen", "-r", "-O", str(obf_tmp), str(stage)]
    completed = subprocess.run(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if completed.returncode != 0:
        details = "\n".join(
            line
            for line in completed.stderr.splitlines()
            if "ERROR" in line or "Traceback" in line
        )
        raise RuntimeError(
            "pyarmor failed with exit code "
            f"{completed.returncode}:\n{details or completed.stderr[-2000:]}"
        )
    mirrored = obf_tmp / stage.name
    if not mirrored.is_dir():
        raise RuntimeError(f"Unexpected pyarmor output layout: {mirrored}")
    return mirrored


def copy_tree(src: Path, dst: Path) -> None:
    """Copy every file (including non-Python assets) from src to dst."""
    for dirpath, dirnames, filenames in os.walk(src):
        relative = Path(dirpath).relative_to(src)
        target_dir = dst / relative
        target_dir.mkdir(parents=True, exist_ok=True)
        for dirname in dirnames:
            (target_dir / dirname).mkdir(parents=True, exist_ok=True)
        for filename in filenames:
            shutil.copy2(Path(dirpath) / filename, target_dir / filename)


def ensure_pyarmor_requirement(output_dir: Path) -> None:
    """Ensure output_dir/requirements.txt declares pyarmor 9.x.

    Never touches the source directory: the requirement is written only into
    the obfuscated output copy that is actually shipped.
    """
    req = output_dir / "requirements.txt"
    line = "pyarmor>=9,<10"
    if not req.exists():
        req.write_text(line + "\n", encoding="utf-8")
        print(f"  已创建 {req.name}：{line}")
        return

    text = req.read_text(encoding="utf-8")
    lines = text.splitlines()
    pattern = re.compile(r"^\s*pyarmor\b", re.IGNORECASE)
    for index, existing in enumerate(lines):
        if pattern.match(existing):
            if existing.strip() != line:
                lines[index] = line
                new_text = "\n".join(lines)
                if text.endswith(("\n", "\r")):
                    new_text += "\n"
                req.write_text(new_text, encoding="utf-8")
                print(f"  已更新 {req.name}：{line}")
            return
    lines.append(line)
    new_text = "\n".join(lines)
    if text.endswith(("\n", "\r")):
        new_text += "\n"
    req.write_text(new_text, encoding="utf-8")
    print(f"  已追加 {req.name}：{line}")


def obfuscate_directory(
    target: Path,
    *,
    output_suffix: str,
    size_limit: int,
    object_limit: int,
    pyarmor_path: str,
    force: bool,
    output_path: Path | None = None,
) -> int:
    """Execute the full workflow. Return the number of Python files found."""
    if not target.is_dir():
        raise RuntimeError(f"Target is not a directory: {target}")

    output = (
        output_path.expanduser().resolve()
        if output_path is not None
        else target / f"{target.name}{output_suffix}"
    )
    # Never let --force delete the source tree by pointing the output at it
    # or at any of its ancestors.
    if output == target or output in target.parents:
        raise RuntimeError(
            "Output directory must not be the target directory or any of its "
            f"ancestors: {output}"
        )
    if output.exists() and not output.is_dir():
        raise RuntimeError(f"Output path exists but is not a directory: {output}")
    if output.exists() and not force:
        raise RuntimeError(
            f"Output already exists: {output}\n"
            "Remove it first or rerun with --force to overwrite it."
        )

    # Exclude this run's output plus any previous obfuscated copies left under
    # target (they carry a pyarmor_runtime_* dir), otherwise a re-run would
    # treat the old output's .py files as new source.
    excluded = {output.resolve()}
    for child in target.iterdir():
        if child.is_dir() and any(child.glob("pyarmor_runtime_*")):
            excluded.add(child.resolve())
    py_files = collect_py_files(target, excluded)
    if not py_files:
        print(f"未在目录中找到 Python 文件：{target}\n流程终止。", file=sys.stderr)
        return 0

    print(f"找到 {len(py_files)} 个 Python 文件，开始混淆 ...")

    with tempfile.TemporaryDirectory(prefix="pyobf_stage_") as stage_tmp:
        stage_root = Path(stage_tmp)
        stage = stage_root / target.name
        # Skip the output directory while staging. It is usually a child of
        # target (the default), but --output may point outside it, in which
        # case there is nothing inside target to exclude.
        ignore_names = list(SKIP_DIRS)
        for child in target.iterdir():
            if child.is_dir() and any(child.glob("pyarmor_runtime_*")):
                ignore_names.append(child.name)
        try:
            rel_output = output.relative_to(target)
        except ValueError:
            rel_output = None
        if rel_output is not None and rel_output.parts:
            ignore_names.append(rel_output.parts[0])
        shutil.copytree(
            target,
            stage,
            ignore=shutil.ignore_patterns(*ignore_names),
        )

        staged_py = collect_py_files(stage, set())
        split_count = 0
        for path in staged_py:
            if split_file(path, size_limit, object_limit):
                split_count += 1
                print(f"  拆分：{path.relative_to(stage)}")
        if split_count:
            print(f"共拆分 {split_count} 个大文件。")

        with tempfile.TemporaryDirectory(prefix="pyobf_out_") as obf_tmp_raw:
            obf_tmp = Path(obf_tmp_raw)
            mirrored = run_pyarmor(pyarmor_path, stage, obf_tmp)

            # pyarmor writes the runtime package as a sibling of the mirrored
            # source tree, so it must be copied explicitly.
            expected_py = sorted(
                p.relative_to(stage) for p in collect_py_files(stage, set())
            )
            available_py = {
                p.relative_to(mirrored) for p in collect_py_files(mirrored, set())
            }
            missing = [p for p in expected_py if p not in available_py]
            if missing:
                raise RuntimeError(
                    "pyarmor did not produce obfuscated files for: "
                    + ", ".join(str(p) for p in missing)
                )

            if output.exists():
                shutil.rmtree(output)
            output.mkdir(parents=True, exist_ok=True)
            copy_tree(stage, output)
            # Overlay obfuscated Python files.
            for dirpath, _, filenames in os.walk(mirrored):
                relative = Path(dirpath).relative_to(mirrored)
                target_dir = output / relative
                target_dir.mkdir(parents=True, exist_ok=True)
                for filename in filenames:
                    shutil.copy2(Path(dirpath) / filename, target_dir / filename)
            # Overlay the runtime package(s), e.g. pyarmor_runtime_000000.
            for runtime_dir in obf_tmp.glob("pyarmor_runtime_*"):
                if runtime_dir.is_dir():
                    shutil.copytree(runtime_dir, output / runtime_dir.name, dirs_exist_ok=True)

    ensure_pyarmor_requirement(output)
    print(f"混淆完成：{output}")
    return len(py_files)


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Recursively obfuscate Python files with pyarmor."
    )
    parser.add_argument("directory", help="Directory containing Python files")
    parser.add_argument(
        "--suffix",
        default=DEFAULT_SUFFIX,
        help=f"Output directory suffix (default: {DEFAULT_SUFFIX})",
    )
    parser.add_argument(
        "-o",
        "--output",
        default=None,
        help=(
            "Explicit output directory. Default: <directory>/<dirname>"
            "<suffix>. Relative paths are resolved from the current directory."
        ),
    )
    parser.add_argument(
        "--size-kib",
        type=int,
        default=DEFAULT_SIZE_KIB,
        help=f"Split files larger than this many KiB (default: {DEFAULT_SIZE_KIB})",
    )
    parser.add_argument(
        "--max-objects",
        type=int,
        default=DEFAULT_MAX_OBJECTS,
        help=(
            "Split files with more than this many code objects "
            f"(default: {DEFAULT_MAX_OBJECTS}; pyarmor trial needs this)"
        ),
    )
    parser.add_argument(
        "--no-code-cap",
        action="store_true",
        help="Disable the code-object budget (only split by file size)",
    )
    parser.add_argument(
        "--pyarmor",
        default=None,
        help="Explicit path to the pyarmor executable",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Overwrite the output directory if it already exists",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        pyarmor = find_pyarmor(args.pyarmor)
        check_pyarmor_version(pyarmor)
        count = obfuscate_directory(
            Path(args.directory).expanduser().resolve(),
            output_suffix=args.suffix,
            output_path=Path(args.output) if args.output else None,
            size_limit=args.size_kib * 1024,
            object_limit=10**9 if args.no_code_cap else args.max_objects,
            pyarmor_path=pyarmor,
            force=args.force,
        )
    except (RuntimeError, OSError) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1
    return 0 if count else 0


if __name__ == "__main__":
    sys.exit(main())
