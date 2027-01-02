#!/usr/bin/env python3
"""HaTLDW 发布总检：仅用 Python 标准库；外部锚点只读校验；不自动安装任何依赖。"""
from __future__ import annotations

import argparse
import ast
import hashlib
import hmac
import os
import py_compile
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ANCHOR_ENV = "HATLDW_VERIFY_ANCHOR"
ANCHOR_MARKER = ROOT / "scripts" / ".anchor-required"
WEB = ROOT / "src" / "hatldw" / "web"


def anchor_requirement(env: dict[str, str], require_flag: bool, marker: Path) -> tuple[Path | None, bool]:
    """外部锚点路径只来自环境变量；显式开关或本机标记文件存在时缺锚点必须 fail-closed。"""
    raw = str(env.get(ANCHOR_ENV) or "").strip()
    path = Path(raw).expanduser() if raw else None
    return path, bool(require_flag or raw or marker.exists())


def check_anchor(path: Path | None, required: bool, own_hash: str) -> tuple[int, str]:
    if path is not None and path.is_file():
        expected = path.read_text(encoding="utf-8").strip().lower()
        if not hmac.compare_digest(expected, own_hash):
            return 2, f"ANCHOR=MISMATCH anchor={expected} actual={own_hash}"
        return 0, "ANCHOR=MATCH"
    if required:
        where = str(path) if path is not None else "HATLDW_VERIFY_ANCHOR=UNSET"
        return 3, f"ANCHOR=MISSING_REQUIRED {where}"
    return 0, "ANCHOR=UNSET_SKIPPED"


def say(message: str) -> None:
    print(message, flush=True)


def fail(message: str, code: int = 1) -> None:
    say("FAIL " + message)
    raise SystemExit(code)


def tracked_and_new_files() -> list[Path]:
    git = shutil.which("git")
    if not git:
        fail("git executable not found")
    proc = subprocess.run([git, "-C", str(ROOT), "ls-files", "-z", "-co", "--exclude-standard"],
                          capture_output=True, check=False)
    if proc.returncode != 0:
        fail("git ls-files failed")
    return [ROOT / name for name in proc.stdout.decode("utf-8").split("\0") if name]


def fake_data_ranges(path: Path, text: str) -> set[int]:
    """Only explicit unit-test fake-data functions may be excluded from privacy scan lines."""
    if path.suffix.lower() != ".py" or path.parent.name != "tests":
        return set()
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return set()
    lines = text.splitlines()
    skipped: set[int] = set()
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if not node.name.startswith("fake_"):
            continue
        first = min([node.lineno, *(item.lineno for item in node.decorator_list)])
        marker = lines[first - 2] if first >= 2 else ""
        if "verify-release: fake-data" not in marker:
            continue
        skipped.update(range(node.lineno, (node.end_lineno or node.lineno) + 1))
    return skipped


def run_privacy_scan(files: list[Path]) -> None:
    dom_re = re.compile(r"\.(?:innerHTML|outerHTML)\s*=|insertAdjacentHTML\s*\(|document\.write\s*\(")
    email_re = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
    key_re = re.compile(r"(?:sk-[A-Za-z0-9_-]{20,}|AIza[0-9A-Za-z_-]{35}|gh[pousr]_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16}|xox[baprs]-[A-Za-z0-9-]{10,}|-----BEGIN [A-Z ]*PRIVATE KEY-----)")
    cookie_re = re.compile(r"document\.cookie\b|(?:SESSDATA|bili_jct|DedeUserID|__Host-vie)=[A-Za-z0-9%._-]{8,}|Cookie\s*:\s*[A-Za-z0-9_%.-]{12,}")
    private_path_re = re.compile(r"(?:[A-Za-z]:\\Users\\[^\\\s'\"`<>|]+|[A-Za-z]:\\LocalAI\\|G:\\我的云端硬盘)")
    suffixes = {".py", ".js", ".css", ".html", ".md", ".toml", ".json", ".txt", ".yml", ".yaml", ".webmanifest"}
    hits: list[tuple[str, int, str]] = []
    scanned = 0
    for path in files:
        if not path.is_file() or path.suffix.lower() not in suffixes:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            fail(f"non-UTF-8 tracked text file: {path.relative_to(ROOT).as_posix()}")
        scanned += 1
        skipped = fake_data_ranges(path, text)
        rel = path.relative_to(ROOT).as_posix()
        for lineno, line in enumerate(text.splitlines(), 1):
            if lineno in skipped:
                continue
            categories: list[str] = []
            if dom_re.search(line): categories.append("dom-sink")
            if email_re.search(line): categories.append("email")
            if key_re.search(line): categories.append("key")
            if cookie_re.search(line): categories.append("cookie")
            if private_path_re.search(line): categories.append("private-path")
            for category in categories:
                hits.append((rel, lineno, category))
    for rel, lineno, category in hits:
        say(f"PRIVACY_HIT {rel}:{lineno} category={category}")
    say(f"PRIVACY_SCAN files={scanned} hits={len(hits)}")
    if hits:
        fail(f"privacy/dangerous-DOM scan failed with {len(hits)} hit(s)")


def run_python_compile(files: list[Path]) -> None:
    targets = [path for path in files if path.is_file() and path.suffix == ".py"]
    with tempfile.TemporaryDirectory(prefix="hatldw_pycompile_") as td:
        for index, path in enumerate(targets):
            try:
                py_compile.compile(str(path), cfile=str(Path(td) / f"{index}.pyc"), doraise=True)
            except py_compile.PyCompileError as exc:
                fail(f"py_compile failed: {path.relative_to(ROOT).as_posix()}: {exc.msg}")
    say(f"PY_COMPILE files={len(targets)}")


def run_node_check(files: list[Path]) -> None:
    node = shutil.which("node")
    if not node:
        fail("node executable not found; Node syntax checks cannot run")
    js_targets = [WEB / "app.js", WEB / "sw.js", *sorted((WEB / "modules").glob("*.js"))]
    for path in js_targets:
        proc = subprocess.run([node, "--check", str(path)], capture_output=True, text=True, encoding="utf-8", errors="replace")
        if proc.returncode != 0:
            fail(f"node --check failed: {path.relative_to(ROOT).as_posix()}: {proc.stderr.strip()}")
    say(f"NODE_CHECK files={len(js_targets)}")


def run_ast_import_boundaries(files: list[Path]) -> None:
    imported: dict[str, set[str]] = {}
    for path in files:
        if not path.is_file() or path.suffix != ".py":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        mods: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                mods.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                mods.add(node.module)
        imported[path.relative_to(ROOT).as_posix()] = mods
    forbidden = {"hatldw.server", "hatldw.mcp_server"}
    violations = []
    for name in ("src/hatldw/paths.py", "src/hatldw/api_pool.py", "src/hatldw/runtime.py"):
        overlap = imported.get(name, set()) & forbidden
        if overlap:
            violations.append((name, sorted(overlap)))
    if violations:
        fail(f"AST import boundary violations: {violations}")
    say(f"AST_IMPORT_BOUNDARY files={len(imported)} violations=0")
    run_optional_ruff()
    run_optional_import_linter()


def run_optional_ruff() -> None:
    exe = ROOT / ".venv" / "Scripts" / "ruff.exe"
    if not exe.is_file():
        found = shutil.which("ruff")
        exe = Path(found) if found else None
    if not exe:
        say("TOOL ruff=NOT_INSTALLED (no automatic install)")
        return
    proc = subprocess.run([str(exe), "check", "src", "tests", "scripts", "packaging"], cwd=ROOT,
                          capture_output=True, text=True, encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        fail("ruff check failed: " + (proc.stdout + proc.stderr)[-2000:])
    say("TOOL ruff=OK")


def run_optional_import_linter() -> None:
    exe = ROOT / ".venv" / "Scripts" / "lint-imports.exe"
    if not exe.is_file():
        found = shutil.which("lint-imports")
        exe = Path(found) if found else None
    if not exe:
        say("TOOL import-linter=NOT_INSTALLED (no automatic install)")
        return
    try:
        import importlib.metadata as metadata
        version = metadata.version("import-linter")
    except Exception:
        version = "unknown"
    match = re.match(r"(\d+)\.(\d+)", version)
    if not match or not (int(match.group(1)) == 2 and int(match.group(2)) >= 9):
        fail(f"import-linter version {version!r} is outside required >=2.9,<3")
    proc = subprocess.run([str(exe)], cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        fail("import-linter failed: " + (proc.stdout + proc.stderr)[-2000:])
    say(f"TOOL import-linter=OK version={version}")


def run_es_module_graph() -> None:
    modules = sorted((WEB / "modules").glob("*.js"))
    if not 6 <= len(modules) <= 10:
        fail(f"web/modules must contain 6-10 modules, got {len(modules)}")
    nodes = [WEB / "app.js", *modules]
    graph: dict[Path, list[Path]] = {}
    static_import_re = re.compile(r"^import\s+.*?\bfrom\s+['\"]([^'\"]+)['\"]\s*;?$")
    side_effect_import_re = re.compile(r"^import\s+['\"]([^'\"]+)['\"]\s*;?$")
    for path in nodes:
        text = path.read_text(encoding="utf-8")
        if re.search(r"\bimport\s*\(", text):
            fail(f"dynamic import() is forbidden in startup graph: {path.relative_to(ROOT).as_posix()}")
        for lineno, line in enumerate(text.splitlines(), 1):
            if re.match(r"^(?:await\b|for\s+await\b|export\s+default\s+await\b)", line):
                fail(f"top-level await forbidden: {path.relative_to(ROOT).as_posix()}:{lineno}")
        edges: list[Path] = []
        for line in text.splitlines():
            match = static_import_re.match(line.strip()) or side_effect_import_re.match(line.strip())
            if not match:
                continue
            spec = match.group(1)
            if not spec.startswith("."):
                fail(f"non-relative static import {spec!r} in {path.relative_to(ROOT).as_posix()}")
            target = (path.parent / spec).resolve()
            if not target.is_relative_to(WEB.resolve()) or not target.is_file():
                fail(f"unresolved static import {spec!r} in {path.relative_to(ROOT).as_posix()}")
            edges.append(target)
        graph[path.resolve()] = edges
    visiting: set[Path] = set()
    visited: set[Path] = set()
    stack: list[Path] = []

    def visit(node: Path) -> None:
        if node in visiting:
            cycle = stack[stack.index(node):] + [node]
            fail("ES module cycle: " + " -> ".join(p.relative_to(ROOT).as_posix() for p in cycle))
        if node in visited:
            return
        visiting.add(node)
        stack.append(node)
        for nxt in graph.get(node, []):
            visit(nxt)
        stack.pop()
        visiting.remove(node)
        visited.add(node)

    for node in graph:
        visit(node)
    reachable: set[Path] = set()
    todo = [graph and list(graph)[0]]
    while todo:
        node = todo.pop()
        if node in reachable:
            continue
        reachable.add(node)
        todo.extend(graph.get(node, []))
    unreachable = [p.relative_to(ROOT).as_posix() for p in graph if p not in reachable]
    if unreachable:
        fail(f"unreachable ES modules: {unreachable}")
    say(f"ES_MODULES modules={len(modules)} cycles=0 reachable={len(reachable)}/{len(graph)}")
    run_optional_dependency_cruiser()


def run_optional_dependency_cruiser() -> None:
    candidates = [ROOT / "node_modules" / ".bin" / "depcruise.cmd", ROOT / "node_modules" / ".bin" / "depcruise"]
    found = shutil.which("depcruise")
    if found:
        candidates.append(Path(found))
    exe = next((path for path in candidates if path.is_file()), None)
    if not exe:
        say("TOOL dependency-cruiser=NOT_INSTALLED (no automatic install)")
        return
    proc = subprocess.run([str(exe), "--no-config", "--output-type", "err", "src/hatldw/web/app.js", "src/hatldw/web/modules"],
                          cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        fail("dependency-cruiser failed: " + (proc.stdout + proc.stderr)[-2000:])
    say("TOOL dependency-cruiser=OK")


def run_tests(with_browser: bool) -> None:
    modules = ["tests.test_layout_and_paths", "tests.test_mcp", "tests.test_asr_router", "tests.test_preview",
               "tests.test_alpha6_pipeline"]
    if with_browser:
        modules.append("tests.test_browser")
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    proc = subprocess.run([sys.executable, "-m", "unittest", "-v", *modules], cwd=ROOT, env=env,
                          capture_output=True, text=True, encoding="utf-8", errors="replace")
    output = (proc.stdout or "") + (proc.stderr or "")
    match = re.search(r"Ran (\d+) tests? in ([0-9.]+)s", output)
    ran = match.group(1) if match else "?"
    seconds = match.group(2) if match else "?"
    if proc.returncode != 0:
        tail = "\n".join(output.splitlines()[-120:])
        say(f"UNITTEST_FAIL output_tail:\n{tail}")
        fail("offline unit/browser tests failed")
    mode = "once-with-full-browser" if with_browser else "offline"
    say(f"UNITTEST_OK mode={mode} tests={ran} seconds={seconds}")


def main() -> None:
    parser = argparse.ArgumentParser(description="HaTLDW release verifier")
    parser.add_argument("--with-browser", action="store_true", help="run the complete browser suite once")
    parser.add_argument("--require-anchor", action="store_true", help="fail closed when the external anchor is missing")
    args = parser.parse_args()
    own_hash = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    say(f"VERIFY_SELF_SHA256={own_hash}")
    anchor_path, anchor_required = anchor_requirement(os.environ, args.require_anchor, ANCHOR_MARKER)
    if anchor_path is not None:
        say(f"VERIFY_ANCHOR_PATH={anchor_path}")
    anchor_code, anchor_line = check_anchor(anchor_path, anchor_required, own_hash)
    say(anchor_line)
    if anchor_code:
        raise SystemExit(anchor_code)
    files = tracked_and_new_files()
    run_python_compile(files)
    run_node_check(files)
    run_privacy_scan(files)
    run_ast_import_boundaries(files)
    run_es_module_graph()
    run_tests(args.with_browser)
    say("VERIFY_RELEASE=OK")


if __name__ == "__main__":
    main()
