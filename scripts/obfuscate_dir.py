#!/usr/bin/env python3
"""Recursively obfuscate the Python and/or JavaScript files of a directory.

- ``*.py`` -> pyarmor 9.x (``pyarmor>=9,<10``); older majors are rejected.
- ``*.js`` -> javascript-obfuscator, with light/balanced/high presets.

Both toolchains run in one pass over a staged copy of the tree. A language
with no source files is skipped entirely (no CLI lookup, no runtime written),
so a Python-only, JavaScript-only, or mixed directory all work. If neither
language has source files, the script terminates without producing anything.

Workflow
--------
1. Recursively collect ``*.py`` and ``*.js`` in the target directory.
2. If both sets are empty, terminate with a clear message and no output.
3. Copy the whole directory to ``<target>/<basename>_混淆`` (default).
4. Python: split files over 30 KiB / the code-object budget into
   ``<stem>_n.py`` shards, then obfuscate every .py with pyarmor 9.x.
5. JavaScript: obfuscate every .js with javascript-obfuscator.
6. Overlay the obfuscated files (and pyarmor runtime) onto the output.

The script never modifies the source directory.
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
DEFAULT_JS_PRESET = "balanced"
OUTPUT_MARKER = ".obfuscator-output"  # hidden marker on every obfuscated output

# javascript-obfuscator option presets (passed via --config JSON file).
# Deliberately keep renameGlobals/renameProperties off: they can break module
# entry points and property access. "target" is set to node by default since a
# mixed Python directory usually ships server-side JS; override with --js-target.
JS_PRESETS: dict[str, dict] = {
    "light": {
        "compact": True,
        "controlFlowFlattening": False,
        "deadCodeInjection": False,
        "identifierNamesGenerator": "hexadecimal",
        "renameGlobals": False,
        "rotateStringArray": False,
        "selfDefending": False,
        "stringArray": True,
        "stringArrayEncoding": [],
        "stringArrayThreshold": 0.5,
        "unicodeEscapeSequence": False,
    },
    "balanced": {
        "compact": True,
        "controlFlowFlattening": True,
        "controlFlowFlatteningThreshold": 0.5,
        "deadCodeInjection": True,
        "deadCodeInjectionThreshold": 0.3,
        "identifierNamesGenerator": "hexadecimal",
        "renameGlobals": False,
        "rotateStringArray": True,
        "selfDefending": True,
        "stringArray": True,
        "stringArrayEncoding": ["base64"],
        "stringArrayThreshold": 0.6,
        "unicodeEscapeSequence": False,
    },
    "high": {
        "compact": True,
        "controlFlowFlattening": True,
        "controlFlowFlatteningThreshold": 1,
        "deadCodeInjection": True,
        "deadCodeInjectionThreshold": 0.7,
        "debugProtection": True,
        "identifierNamesGenerator": "hexadecimal",
        "renameGlobals": False,
        "rotateStringArray": True,
        "selfDefending": True,
        "stringArray": True,
        "stringArrayEncoding": ["rc4"],
        "stringArrayThreshold": 1,
        "splitStrings": True,
        "splitStringsChunkLength": 10,
        "transformObjectKeys": True,
        "unicodeEscapeSequence": True,
    },
}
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


def check_pyarmor_version(pyarmor: str) -> str:
    """Abort unless the resolved pyarmor CLI is a 9.x release; return its path."""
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
    return pyarmor


def find_js_obfuscator(explicit: str | None = None) -> str:
    """Locate the javascript-obfuscator CLI executable/script."""
    if explicit:
        found = Path(explicit)
        if not found.is_file():
            raise RuntimeError(f"javascript-obfuscator not found at: {found}")
        return str(found)

    found = shutil.which("javascript-obfuscator")
    if found:
        return found

    node_bin = Path(sys.executable).parent
    candidates = [
        node_bin / "javascript-obfuscator",
        node_bin / "javascript-obfuscator.cmd",
        node_bin / "node_modules" / ".bin" / "javascript-obfuscator",
        node_bin / "node_modules" / ".bin" / "javascript-obfuscator.cmd",
    ]
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)

    raise RuntimeError(
        "javascript-obfuscator CLI not found. Install it with "
        "`npm install -g javascript-obfuscator` or pass "
        "--js-obfuscator <path>."
    )


def check_js_obfuscator(js_obf: str) -> str:
    """Verify the CLI responds to --version; return the version text."""
    completed = subprocess.run(
        [js_obf, "--version"],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if completed.returncode != 0:
        raise RuntimeError(
            f"Failed to read javascript-obfuscator version: {completed.stdout.strip()}"
        )
    return completed.stdout.strip()


def collect_files_by_ext(
    root: Path, excluded: set[Path], extensions: set[str]
) -> List[Path]:
    """Return every file under *root* whose suffix is in *extensions*."""
    result: List[Path] = []
    for dirpath, dirnames, filenames in os.walk(root):
        current = Path(dirpath).resolve()
        dirnames[:] = [
            d
            for d in dirnames
            if d not in SKIP_DIRS and (current / d).resolve() not in excluded
        ]
        for filename in filenames:
            if Path(filename).suffix.lower() in extensions:
                result.append(Path(dirpath) / filename)
    return sorted(result)


def collect_js_files(root: Path, excluded: set[Path]) -> List[Path]:
    """Return every .js/.mjs/.cjs file under *root*, skipping excluded dirs."""
    return collect_files_by_ext(root, excluded, {".js", ".mjs", ".cjs"})


def write_js_config(config_path: Path, preset: str, target: str) -> None:
    """Materialize the chosen preset as a JSON config file for the CLI."""
    import json

    if preset not in JS_PRESETS:
        raise RuntimeError(
            f"Unknown JS preset: {preset}. Choose from {', '.join(JS_PRESETS)}"
        )
    options = dict(JS_PRESETS[preset])
    options["target"] = target
    config_path.write_text(
        json.dumps(options, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def is_obfuscated_output(path: Path) -> bool:
    """True for a directory produced by a previous run of this tool."""
    return path.is_dir() and (
        (path / OUTPUT_MARKER).exists() or any(path.glob("pyarmor_runtime_*"))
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
            f"# Generated by code-obfuscator-skill: shard {index}/{len(chunks)} "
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
        f"# Generated by code-obfuscator-skill: aggregation entry for {path.name} "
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


def run_js_obfuscator(
    js_obf: str,
    stage: Path,
    js_tmp: Path,
    js_files: Sequence[Path],
    preset: str,
    target: str,
) -> Path:
    """Obfuscate every staged JS file; return the mirrored output root.

    javascript-obfuscator's directory mode writes obfuscated files directly
    under ``-O`` (preserving relative paths) and does not copy non-JS assets,
    so the caller overlays only the JS files back onto the output tree.
    """
    config_path = js_tmp.parent / "js_obfuscator_config.json"
    write_js_config(config_path, preset, target)
    command = [
        js_obf,
        str(stage),
        "--output",
        str(js_tmp),
        "--config",
        str(config_path),
    ]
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
            for line in (completed.stderr + "\n" + completed.stdout).splitlines()
            if line.strip()
        )
        raise RuntimeError(
            "javascript-obfuscator failed with exit code "
            f"{completed.returncode}:\n{details[-2000:]}"
        )

    expected = sorted(p.relative_to(stage) for p in js_files)
    missing = [p for p in expected if not (js_tmp / p).is_file()]
    if missing:
        raise RuntimeError(
            "javascript-obfuscator did not produce files for: "
            + ", ".join(str(p) for p in missing)
        )
    return js_tmp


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


# pyarmor injects ``from pyarmor_runtime_<id> import __pyarmor__`` at the top of
# every obfuscated product. verify_pyarmor_imports() uses these to check/repair
# that line when files were moved, re-split or merged from different runs.
PYARMOR_IMPORT_RE = re.compile(
    r"^\s*from\s+([A-Za-z0-9_]+)\s+import\s+__pyarmor__\b"
)
PYARMOR_CALL_RE = re.compile(r"(^|[^A-Za-z0-9_])__pyarmor__\s*\(")


def relocate_runtime_into_scripts(output_dir: Path) -> List[str]:
    """Move pyarmor_runtime_* packages from output root into a ``scripts/`` dir.

    Some projects run their entry points from ``scripts/`` (so ``sys.path[0]``
    is that directory) and expect the pyarmor runtime to live beside them.  If
    *output_dir* contains a ``scripts`` subdirectory, relocate every runtime
    package sitting at the output root into it.  Returns the names moved.
    """
    scripts_dir = output_dir / "scripts"
    if not scripts_dir.is_dir():
        return []
    moved: List[str] = []
    for runtime in sorted(output_dir.glob("pyarmor_runtime_*")):
        if not runtime.is_dir():
            continue
        destination = scripts_dir / runtime.name
        if destination.exists():
            if destination.is_dir():
                shutil.rmtree(destination)
            else:
                destination.unlink()
        shutil.move(str(runtime), str(destination))
        moved.append(runtime.name)
        print(f"  运行时归位：{runtime.name} → scripts/{runtime.name}")
    return moved


def find_pyarmor_runtimes(output_dir: Path) -> List[str]:
    """Return the names of all pyarmor_runtime_* directories in output_dir."""
    names = sorted(
        p.name for p in output_dir.glob("pyarmor_runtime_*") if p.is_dir()
    )
    if not names:
        names = sorted(
            {p.name for p in output_dir.rglob("pyarmor_runtime_*") if p.is_dir()}
        )
    return names


def verify_pyarmor_imports(output_dir: Path) -> Tuple[int, int]:
    """Verify and repair ``from pyarmor_runtime_* import __pyarmor__`` lines.

    Every pyarmor product calls ``__pyarmor__(...)`` and must import that name
    from the runtime package that actually ships beside it.  If files were
    moved between runs, re-split, or merged from several obfuscations, the
    import can point at a runtime that is not present, causing NameError at
    import time.  This function checks each pyarmor product under *output_dir*
    and rewrites a wrong or missing import to the shipped runtime.

    Returns ``(checked_count, fixed_count)``.  A directory without any runtime
    package is a no-op (e.g. a JavaScript-only output).
    """
    runtimes = find_pyarmor_runtimes(output_dir)
    if not runtimes:
        return (0, 0)

    primary = runtimes[0]
    runtime_set = set(runtimes)
    checked = 0
    fixed = 0

    for py in sorted(output_dir.rglob("*.py")):
        # Files inside pyarmor_runtime_* are support code, not products.
        if any(part.startswith("pyarmor_runtime") for part in py.parts):
            continue
        try:
            text = py.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        # Only touch real pyarmor products (they contain __pyarmor__(...)).
        if not PYARMOR_CALL_RE.search(text):
            continue
        checked += 1

        newline = "\r\n" if "\r\n" in text else "\n"
        lines = text.splitlines(keepends=True)
        had_import = False
        changed = False

        for idx, line in enumerate(lines):
            match = PYARMOR_IMPORT_RE.match(line)
            if not match:
                continue
            had_import = True
            if match.group(1) in runtime_set:
                continue  # already correct
            lines[idx] = f"from {primary} import __pyarmor__{newline}"
            changed = True

        if not had_import:
            # Insert right before the first __pyarmor__(...) call, after any
            # shebang / pyarmor banner comments.
            for idx, line in enumerate(lines):
                if PYARMOR_CALL_RE.search(line):
                    lines.insert(idx, f"from {primary} import __pyarmor__{newline}")
                    changed = True
                    break

        if changed:
            py.write_text("".join(lines), encoding="utf-8")
            fixed += 1
            print(
                f"  修复 import：{py.relative_to(output_dir)} "
                f"→ from {primary} import __pyarmor__"
            )

    return (checked, fixed)


def obfuscate_directory(
    target: Path,
    *,
    output_suffix: str,
    size_limit: int,
    object_limit: int,
    pyarmor_path: str | None,
    js_obfuscator_path: str | None,
    js_preset: str,
    js_target: str,
    force: bool,
    output_path: Path | None = None,
) -> tuple[int, int]:
    """Execute the full workflow. Return (python_count, javascript_count)."""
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
    # target (marked by OUTPUT_MARKER or a pyarmor_runtime_* dir), otherwise a
    # re-run would treat the old output's files as new source.
    excluded = {output.resolve()}
    for child in target.iterdir():
        if is_obfuscated_output(child):
            excluded.add(child.resolve())
    py_files = collect_py_files(target, excluded)
    js_files = collect_js_files(target, excluded)
    if not py_files and not js_files:
        print(
            f"未在目录中找到 Python 或 JavaScript 文件：{target}\n流程终止。",
            file=sys.stderr,
        )
        return (0, 0)

    found = []
    if py_files:
        found.append(f"{len(py_files)} 个 Python 文件")
    if js_files:
        found.append(f"{len(js_files)} 个 JavaScript 文件")
    print(f"找到 {'、'.join(found)}，开始混淆 ...")

    # Resolve each CLI lazily: a Python-only directory must not require Node,
    # and a JS-only directory must not require pyarmor.
    pyarmor = check_pyarmor_version(find_pyarmor(pyarmor_path)) if py_files else None
    js_obf = None
    if js_files:
        js_obf = find_js_obfuscator(js_obfuscator_path)
        js_ver = check_js_obfuscator(js_obf)
        print(f"  javascript-obfuscator 版本：{js_ver}")

    with tempfile.TemporaryDirectory(prefix="obf_stage_") as stage_tmp:
        stage = Path(stage_tmp) / target.name
        # Skip the output directory while staging. It is usually a child of
        # target (the default), but --output may point outside it, in which
        # case there is nothing inside target to exclude.
        ignore_names = list(SKIP_DIRS)
        for child in target.iterdir():
            if is_obfuscated_output(child):
                ignore_names.append(child.name)
        try:
            rel_output = output.relative_to(target)
        except ValueError:
            rel_output = None
        if rel_output is not None and rel_output.parts:
            ignore_names.append(rel_output.parts[0])
        shutil.copytree(target, stage, ignore=shutil.ignore_patterns(*ignore_names))

        staged_py = collect_py_files(stage, set())
        staged_js = collect_js_files(stage, set())

        split_count = 0
        for path in staged_py:
            if split_file(path, size_limit, object_limit):
                split_count += 1
                print(f"  拆分：{path.relative_to(stage)}")
        if split_count:
            print(f"共拆分 {split_count} 个大文件。")

        mirrored_py = None
        mirrored_js = None
        py_runtime_dirs: list[Path] = []
        with tempfile.TemporaryDirectory(prefix="obf_out_") as obf_tmp_raw:
            obf_tmp = Path(obf_tmp_raw)

            if pyarmor is not None:
                py_tmp = obf_tmp / "python"
                py_tmp.mkdir(parents=True, exist_ok=True)
                mirrored_py = run_pyarmor(pyarmor, stage, py_tmp)
                expected_py = sorted(p.relative_to(stage) for p in staged_py)
                available_py = {
                    p.relative_to(mirrored_py) for p in collect_py_files(mirrored_py, set())
                }
                missing = [p for p in expected_py if p not in available_py]
                if missing:
                    raise RuntimeError(
                        "pyarmor did not produce obfuscated files for: "
                        + ", ".join(str(p) for p in missing)
                    )
                py_runtime_dirs = list(py_tmp.glob("pyarmor_runtime_*"))

            if js_obf is not None:
                js_tmp = obf_tmp / "javascript"
                js_tmp.mkdir(parents=True, exist_ok=True)
                mirrored_js = run_js_obfuscator(
                    js_obf, stage, js_tmp, staged_js, js_preset, js_target
                )

            # Build the output from the staged tree, then overlay only the
            # tool-generated files (obfuscated sources + pyarmor runtime).
            if output.exists():
                shutil.rmtree(output)
            output.mkdir(parents=True, exist_ok=True)
            copy_tree(stage, output)

            if mirrored_py is not None:
                for dirpath, _, filenames in os.walk(mirrored_py):
                    relative = Path(dirpath).relative_to(mirrored_py)
                    target_dir = output / relative
                    target_dir.mkdir(parents=True, exist_ok=True)
                    for filename in filenames:
                        shutil.copy2(Path(dirpath) / filename, target_dir / filename)
                for runtime_dir in py_runtime_dirs:
                    if runtime_dir.is_dir():
                        shutil.copytree(
                            runtime_dir, output / runtime_dir.name, dirs_exist_ok=True
                        )

            if mirrored_js is not None:
                for js_file in staged_js:
                    rel = js_file.relative_to(stage)
                    src = mirrored_js / rel
                    dst = output / rel
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(src, dst)

    if py_files:
        ensure_pyarmor_requirement(output)
        relocate_runtime_into_scripts(output)
        checked, fixed = verify_pyarmor_imports(output)
        if checked:
            suffix = f"，修复 {fixed} 个" if fixed else "，全部正确"
            print(f"  pyarmor import 校验：{checked} 个文件{suffix}")
    (output / OUTPUT_MARKER).write_text(
        "Generated by code-obfuscator-skill; source files are obfuscated.\n",
        encoding="utf-8",
    )
    summary = []
    if py_files:
        summary.append(f"Python {len(py_files)} 个")
    if js_files:
        summary.append(f"JavaScript {len(js_files)} 个")
    print(f"混淆完成（{'、'.join(summary)}）：{output}")
    return (len(py_files), len(js_files))


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Recursively obfuscate Python files (pyarmor) and JavaScript files "
            "(javascript-obfuscator) in a directory."
        )
    )
    parser.add_argument(
        "directory", help="Directory containing Python and/or JavaScript files"
    )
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
        help=f"Split .py files larger than this many KiB (default: {DEFAULT_SIZE_KIB})",
    )
    parser.add_argument(
        "--max-objects",
        type=int,
        default=DEFAULT_MAX_OBJECTS,
        help=(
            "Split .py files with more than this many code objects "
            f"(default: {DEFAULT_MAX_OBJECTS}; pyarmor trial needs this)"
        ),
    )
    parser.add_argument(
        "--no-code-cap",
        action="store_true",
        help="Disable the code-object budget for .py (only split by file size)",
    )
    parser.add_argument(
        "--pyarmor",
        default=None,
        help="Explicit path to the pyarmor executable",
    )
    parser.add_argument(
        "--js-preset",
        choices=sorted(JS_PRESETS),
        default=DEFAULT_JS_PRESET,
        help=f"javascript-obfuscator strength preset (default: {DEFAULT_JS_PRESET})",
    )
    parser.add_argument(
        "--js-target",
        default="node",
        help="JS target environment: node, browser, browser-no-eval, service-worker (default: node)",
    )
    parser.add_argument(
        "--js-obfuscator",
        default=None,
        help="Explicit path to the javascript-obfuscator executable",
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
        py_count, js_count = obfuscate_directory(
            Path(args.directory).expanduser().resolve(),
            output_suffix=args.suffix,
            output_path=Path(args.output) if args.output else None,
            size_limit=args.size_kib * 1024,
            object_limit=10**9 if args.no_code_cap else args.max_objects,
            pyarmor_path=args.pyarmor,
            js_obfuscator_path=args.js_obfuscator,
            js_preset=args.js_preset,
            js_target=args.js_target,
            force=args.force,
        )
    except (RuntimeError, OSError) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
