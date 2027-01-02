"""离线确定性契约：PyPA 布局、三态路径、运行时共享、队列配置、导入边界、命名与打包清单。"""
from __future__ import annotations

import ast
import hashlib
import os
import re
import stat
import subprocess
import sys
import tempfile
import time
import types
import unittest
import zipfile
from importlib import resources
from pathlib import Path
from unittest.mock import patch

import hatldw
from hatldw import api_pool as pkg_pool
from hatldw import asr_router as pkg_asr
from hatldw import library_tools as pkg_library
from hatldw import mcp_server as pkg_mcp
from hatldw import paths as pkg_paths
from hatldw import runtime as pkg_runtime
from hatldw import server as pkg_server
from hatldw import video_intel_extract as pkg_video

ROOT = Path(__file__).resolve().parent.parent
PACKAGE_DIR = ROOT / "src" / "hatldw"
FORWARDERS = ("server.py", "mcp_server.py", "video_intel_extract.py", "api_pool.py",
              "asr_router.py", "library_tools.py", "pack_portable.py")
EXPECTED_VERSION = "0.1.3-alpha.7"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _hash_tree(base: Path, names: tuple[str, ...]) -> dict[str, str]:
    snapshot: dict[str, str] = {}
    for name in names:
        target = base / name
        if target.is_file():
            snapshot[name] = hashlib.sha256(target.read_bytes()).hexdigest()
        elif target.is_dir():
            for item in sorted(p for p in target.rglob("*") if p.is_file()):
                snapshot[item.relative_to(base).as_posix()] = hashlib.sha256(item.read_bytes()).hexdigest()
    return snapshot


def _imported_modules(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            modules.add(node.module)
    return modules


class LayoutAndPathsTests(unittest.TestCase):
    def test_01_package_imports_forwarders_and_single_shared_runtime(self):
        import api_pool as root_pool
        import asr_router as root_asr
        import library_tools as root_library
        import mcp_server as root_mcp
        import pack_portable as root_pack
        import server as root_server
        import video_intel_extract as root_video

        self.assertEqual(hatldw.__version__, EXPECTED_VERSION)
        self.assertEqual(pkg_video.APP_VERSION, EXPECTED_VERSION)
        self.assertEqual(root_pack.read_app_version(), EXPECTED_VERSION)
        self.assertIs(root_server.HaTldwHTTPServer, pkg_server.HaTldwHTTPServer)
        self.assertIs(root_server.LocalHTTPServer, pkg_server.HaTldwHTTPServer)
        self.assertIs(root_server.VideoIntelHandler, pkg_server.VideoIntelHandler)
        self.assertIs(root_server.main, pkg_server.main)
        self.assertIs(root_video.run_pipeline, pkg_video.run_pipeline)
        self.assertEqual(root_video.MODELS_DIR, pkg_video.MODELS_DIR)
        self.assertIs(root_pool.ApiPoolClient, pkg_pool.ApiPoolClient)
        self.assertIs(root_pool._normalize_node, pkg_pool._normalize_node)
        self.assertIs(root_asr.transcribe_with_pool, pkg_asr.transcribe_with_pool)
        self.assertIs(root_library.search, pkg_library.search)
        self.assertIs(root_mcp.mcp, pkg_mcp.mcp)

        self.assertIs(sys.modules["hatldw.runtime"], pkg_runtime)
        same_name = [m for m in sys.modules.values() if getattr(m, "__name__", "") == "hatldw.runtime"]
        self.assertEqual(len(same_name), 1)
        shared = pkg_runtime.get_shared_runtime()
        self.assertIs(pkg_server._POOL_CLIENT, shared.pool_client)
        self.assertIs(root_server._POOL_CLIENT, shared.pool_client)
        self.assertIs(root_mcp.POOL_CLIENT, shared.pool_client)
        self.assertIs(pkg_mcp.POOL_CLIENT, shared.pool_client)
        node_id = f"layout-contract-{os.getpid()}-{time.time_ns()}"
        try:
            root_server._POOL_CLIENT.mark_cooldown(node_id, 30.0)
            self.assertTrue(root_mcp.POOL_CLIENT.is_cooling(node_id))
            self.assertGreater(pkg_runtime.get_shared_runtime().cooldown_snapshot().get(node_id, 0.0), 0.0)
        finally:
            client = shared.pool_client
            with client._lock:
                client._cooldowns.pop(node_id, None)

    def test_02_resources_three_state_data_dir_and_read_only_install(self):
        resource_root = resources.files("hatldw")
        for rel in (("web", "index.html"), ("web", "sw.js"), ("assets", "logo.svg")):
            self.assertTrue(resource_root.joinpath(*rel).is_file(), rel)
        style_files = sorted((PACKAGE_DIR / "web" / "styles").glob("*.css"))
        module_files = sorted((PACKAGE_DIR / "web" / "modules").glob("*.js"))
        self.assertEqual({p.name for p in style_files}, {"tokens.css", "base.css", "layout.css", "components.css", "themes.css", "states.css"})
        self.assertTrue(6 <= len(module_files) <= 10, len(module_files))
        for path in [*style_files, *module_files]:
            rel = path.relative_to(PACKAGE_DIR).parts
            self.assertTrue(resource_root.joinpath(*rel).is_file(), rel)
        resolved = pkg_paths.resolve_resource_dir()
        self.assertEqual(resolved, PACKAGE_DIR.resolve())
        self.assertTrue((resolved / "web" / "index.html").is_file())
        self.assertTrue((resolved / "web" / "sw.js").is_file())
        self.assertTrue((resolved / "assets" / "logo.svg").is_file())
        self.assertTrue((resolved / "api_pool.example.json").is_file())
        runtime = pkg_runtime.get_shared_runtime()
        self.assertEqual(runtime.web_dir, resolved / "web")
        self.assertEqual(runtime.assets_dir, resolved / "assets")

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            env_dir, project, program, appdata = (tmp / n for n in ("env", "project", "program", "appdata"))
            project.mkdir()
            program.mkdir()
            appdata.mkdir()
            with patch.object(pkg_paths, "_project_root", return_value=project), \
                 patch.object(pkg_paths, "_program_root", return_value=program), \
                 patch.dict(os.environ, {"APPDATA": str(appdata)}, clear=False):
                os.environ.pop("HATLDW_DATA_DIR", None)
                with patch.object(sys, "frozen", True, create=True):
                    # 无标记时冻结态写 AppData；环境变量优先级最高。
                    self.assertEqual(pkg_paths.resolve_data_dir(), appdata.resolve() / "HaTLDW")
                    os.environ["HATLDW_DATA_DIR"] = str(env_dir)
                    (project / ".portable").write_text("", encoding="utf-8")
                    self.assertEqual(pkg_paths.resolve_data_dir(), env_dir.resolve())
                os.environ.pop("HATLDW_DATA_DIR", None)
                # .portable 标记优先于冻结态默认目录。
                with patch.object(sys, "frozen", True, create=True):
                    self.assertEqual(pkg_paths.resolve_data_dir(), (project / "data").resolve())
                (project / ".portable").unlink()
                # 非冻结源码开发态默认回到项目根目录。
                self.assertEqual(pkg_paths.resolve_data_dir(), project.resolve())
                # 模拟冻结态：程序根无标记时写 AppData，只读资源目录零写入。
                resources_to_watch = ("web", "assets", "api_pool.example.json")
                before_pkg = _hash_tree(PACKAGE_DIR, resources_to_watch)
                with patch.object(sys, "frozen", True, create=True):
                    frozen_runtime = pkg_runtime.build_runtime()
                    self.assertEqual(frozen_runtime.data_dir, appdata.resolve() / "HaTLDW")
                    frozen_runtime.ensure_directories()
                    self.assertTrue((frozen_runtime.data_dir / "probe.txt").write_text("ok", encoding="utf-8"))
                    pkg_pool.save_pool_config(frozen_runtime.pool_config_path, frozen_runtime.pool_client.get_config())
                    self.assertTrue(frozen_runtime.pool_config_path.is_file())
                    self.assertFalse((PACKAGE_DIR / "api_pool.local.json").exists())
                self.assertEqual(_hash_tree(PACKAGE_DIR, resources_to_watch), before_pkg)

                ro = tmp / "read_only_resources"
                (ro / "web").mkdir(parents=True)
                (ro / "assets").mkdir()
                (ro / "web" / "index.html").write_text("<html></html>", encoding="utf-8")
                (ro / "assets" / "logo.svg").write_text("<svg/>", encoding="utf-8")
                (ro / "api_pool.example.json").write_text("{}", encoding="utf-8")
                for item in (ro / "web" / "index.html", ro / "assets" / "logo.svg", ro / "api_pool.example.json"):
                    os.chmod(item, stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)
                ro_before = _hash_tree(ro, resources_to_watch)
                data_dir = tmp / "portable_data"
                ro_runtime = pkg_runtime.build_runtime(resource_dir=ro, data_dir=data_dir)
                ro_runtime.ensure_directories()
                pkg_pool.save_pool_config(ro_runtime.pool_config_path, ro_runtime.pool_client.get_config())
                self.assertEqual(ro_runtime.runs_dir.parent, data_dir.resolve())
                self.assertTrue((data_dir / "api_pool.local.json").is_file())
                self.assertEqual(_hash_tree(ro, resources_to_watch), ro_before)

    def test_03_http_server_queue_configuration_and_startup_assertion(self):
        self.assertGreaterEqual(pkg_server.HaTldwHTTPServer.request_queue_size, 128)
        self.assertTrue(pkg_server.HaTldwHTTPServer.allow_reuse_address)
        self.assertTrue(pkg_server.HaTldwHTTPServer.daemon_threads)
        self.assertIs(pkg_server.LocalHTTPServer, pkg_server.HaTldwHTTPServer)
        listener = pkg_server.HaTldwHTTPServer(("127.0.0.1", 0), pkg_server.VideoIntelHandler)
        try:
            self.assertGreaterEqual(listener.request_queue_size, 128)
            self.assertTrue(listener.allow_reuse_address)
            self.assertTrue(listener.daemon_threads)
            pkg_server._assert_listener_queue(listener)
        finally:
            listener.server_close()
        with self.assertRaises(RuntimeError):
            pkg_server._assert_listener_queue(types.SimpleNamespace(request_queue_size=32))

    def test_04_ast_import_contracts_and_zero_state_forwarders(self):
        forbidden = {"hatldw.server", "hatldw.mcp_server"}
        for name in ("paths.py", "api_pool.py"):
            modules = _imported_modules(PACKAGE_DIR / name)
            self.assertFalse(modules & forbidden, (name, modules & forbidden))
        self.assertFalse(_imported_modules(PACKAGE_DIR / "paths.py") & {"hatldw.runtime", "hatldw.asr_router"})
        self.assertIn("hatldw.api_pool", _imported_modules(PACKAGE_DIR / "runtime.py"))
        self.assertIn("hatldw.paths", _imported_modules(PACKAGE_DIR / "runtime.py"))
        self.assertFalse((ROOT / "packaging" / "__init__.py").exists())
        for name in FORWARDERS:
            path = ROOT / name
            source = path.read_text(encoding="utf-8")
            tree = ast.parse(source)
            for node in tree.body:
                self.assertNotIsInstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign, ast.ClassDef),
                                          f"{name} 模块级不得定义状态")
                self.assertTrue(isinstance(node, (ast.Expr, ast.Import, ast.ImportFrom, ast.FunctionDef, ast.If)),
                                (name, type(node).__name__))
            uses_packaging_pkg = any(
                (isinstance(node, ast.Import) and any(a.name == "packaging" or a.name.startswith("packaging.") for a in node.names))
                or (isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] == "packaging")
                for node in ast.walk(tree)
            )
            self.assertFalse(uses_packaging_pkg, name)
            if name == "pack_portable.py":
                self.assertIn("spec_from_file_location", source)
                self.assertIn("packaging", source)
            else:
                targets = [node.module for node in tree.body if isinstance(node, ast.ImportFrom)]
                self.assertTrue(any(t and t.startswith("hatldw.") for t in targets), name)

    def test_05_directory_and_file_naming(self):
        snake = __import__("re").compile(r"^[a-z][a-z0-9_]*$")
        kebab = __import__("re").compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
        for path in sorted(PACKAGE_DIR.glob("*.py")):
            stem = path.stem
            if stem not in ("__init__", "__main__"):
                self.assertRegex(stem, snake, path.name)
        web_files = [p for p in sorted((PACKAGE_DIR / "web").rglob("*")) if p.is_file()]
        self.assertTrue(web_files)
        self.assertTrue(any("styles" in p.parts for p in web_files))
        self.assertTrue(any("modules" in p.parts for p in web_files))
        for path in web_files:
            self.assertRegex(path.stem, kebab, path.name)
            self.assertRegex(path.suffix.lower().lstrip("."), r"^[a-z0-9]+$", path.name)

    def test_06_portable_dry_run_contract_version_and_exclusions(self):
        packaging_script = ROOT / "packaging" / "pack_portable.py"
        forward_script = ROOT / "pack_portable.py"
        first = subprocess.run([sys.executable, str(packaging_script), "--dry-run"], cwd=ROOT,
                               capture_output=True, text=True, encoding="utf-8", check=False)
        second = subprocess.run([sys.executable, str(forward_script), "--dry-run"], cwd=ROOT,
                                capture_output=True, text=True, encoding="utf-8", check=False)
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(first.stdout, second.stdout)
        lines = first.stdout.splitlines()
        self.assertTrue(lines and lines[0].startswith("DRY_RUN count="))
        manifest = [line.strip() for line in lines[1:] if line.strip()]
        self.assertEqual(int(lines[0].split("=", 1)[1]), len(manifest))
        required = {
            "src/hatldw/__init__.py", "src/hatldw/__main__.py", "src/hatldw/paths.py",
            "src/hatldw/runtime.py", "src/hatldw/server.py", "src/hatldw/video_intel_extract.py",
            "src/hatldw/web/index.html", "src/hatldw/web/sw.js", "src/hatldw/web/app.css",
            "src/hatldw/web/app.js", "src/hatldw/assets/logo.svg",
            "src/hatldw/api_pool.example.json", "packaging/pack_portable.py",
            "pyproject.toml", "docs/naming_and_layout.md", "tests/test_layout_and_paths.py",
            *FORWARDERS,
        }
        required.update(p.relative_to(ROOT).as_posix() for p in (PACKAGE_DIR / "web" / "styles").glob("*.css"))
        required.update(p.relative_to(ROOT).as_posix() for p in (PACKAGE_DIR / "web" / "modules").glob("*.js"))
        missing = sorted(required - set(manifest))
        self.assertEqual(missing, [])
        for item in manifest:
            parts = item.split("/")
            self.assertFalse(set(parts) & {".venv", ".git", "__pycache__", "runs", "ingest_queue",
                                          ".secrets", "dist", ".pytest_cache"}, item)
            self.assertNotIn("desktop.ini", parts, item)
            self.assertFalse(any(part.endswith(".egg-info") for part in parts), item)
            self.assertFalse(item.endswith((".pyc", ".pyo", ".gguf", ".safetensors", ".bin", ".pt", ".pth")), item)
            leaf = parts[-1].lower()
            self.assertFalse(leaf == "api_pool.local.json" or leaf.endswith(".local.json")
                             or leaf == "cookies.txt" or leaf.startswith(".env") or leaf.endswith("_cookies.txt"), item)
        self.assertIn("models/README.txt", manifest)
        self.assertEqual(pkg_video.APP_VERSION, EXPECTED_VERSION)

    def test_08_portable_excludes_local_data_and_tmp_files(self):
        import pack_portable as root_pack

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            excluded = [
                "data/api_pool.local.tmp.local",
                "data/history.json",
                "sample.tmp.local",
                "blocked_paths.local.json",
            ]
            for rel in excluded:
                target = root / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text("fixture", encoding="utf-8")
            keep = root / "src" / "hatldw" / "keep.py"
            keep.parent.mkdir(parents=True)
            keep.write_text("fixture", encoding="utf-8")
            found = {p.relative_to(root).as_posix() for p in root_pack.collect_portable_files(root)}
            self.assertEqual(found, {"src/hatldw/keep.py"})


    def test_07_verify_anchor_env_and_marker_fail_closed(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("hatldw_verify_release", ROOT / "scripts" / "verify_release.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            scripts = root / "scripts"
            scripts.mkdir()
            marker = scripts / ".anchor-required"
            self.assertEqual(mod.anchor_requirement({}, False, marker), (None, False))
            self.assertEqual(mod.check_anchor(None, False, "abc"), (0, "ANCHOR=UNSET_SKIPPED"))
            marker.write_text("", encoding="utf-8")
            path, required = mod.anchor_requirement({}, False, marker)
            self.assertTrue(required)
            self.assertEqual(mod.check_anchor(path, required, "abc")[0], 3)
            self.assertTrue(mod.anchor_requirement({}, True, scripts / "missing-marker")[1])
            anchor = root / "anchor.sha256"
            anchor.write_text("deadbeef\n", encoding="utf-8")
            path, required = mod.anchor_requirement({mod.ANCHOR_ENV: str(anchor)}, False, scripts / "missing-marker")
            self.assertEqual((path, required), (anchor, True))
            self.assertEqual(mod.check_anchor(path, required, "cafebabe")[0], 2)
            anchor.write_text("cafebabe", encoding="utf-8")
            self.assertEqual(mod.check_anchor(path, required, "cafebabe"), (0, "ANCHOR=MATCH"))
            self.assertEqual(mod.check_anchor(root / "no-such-anchor", True, "x")[0], 3)
            target = scripts / "verify_release.py"
            target.write_bytes((ROOT / "scripts" / "verify_release.py").read_bytes())
            marker.write_text("", encoding="utf-8")
            env = dict(os.environ)
            env.pop(mod.ANCHOR_ENV, None)
            env["PYTHONUTF8"] = "1"
            proc = subprocess.run([sys.executable, str(target)], cwd=root, env=env,
                                  capture_output=True, text=True, encoding="utf-8", errors="replace")
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("ANCHOR=MISSING_REQUIRED", proc.stdout)
            marker.unlink()
            marker_absent = scripts / "missing-marker"
            self.assertFalse(marker_absent.exists())
            self.assertEqual(mod.anchor_requirement(env, False, marker)[1], False)
            self.assertEqual(mod.check_anchor(None, False, "x"), (0, "ANCHOR=UNSET_SKIPPED"))

    def test_09_portable_dry_run_matches_git_tracked_files(self):
        script = ROOT / "packaging" / "pack_portable.py"
        proc = subprocess.run([sys.executable, str(script), "--dry-run"], cwd=ROOT,
                              capture_output=True, text=True, encoding="utf-8", check=False)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        manifest = {line.strip() for line in proc.stdout.splitlines()[1:] if line.strip()}
        tracked_proc = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True,
                                      text=True, encoding="utf-8", check=False)
        self.assertEqual(tracked_proc.returncode, 0, tracked_proc.stderr)
        tracked = {line.strip() for line in tracked_proc.stdout.splitlines() if line.strip()}
        self.assertTrue(tracked)
        self.assertEqual(sorted(tracked - manifest), [])
        extras = manifest - tracked
        allowed_extras = {"models/README.txt"}
        allowed_extras.update(item for item in extras if re.fullmatch(r"models/ocr/[^/]+\.onnx", item, re.I))
        self.assertEqual(sorted(extras - allowed_extras), [])

    def test_10_portable_whitelist_blocks_15_risky_files_and_keeps_legal(self):
        import pack_portable as root_pack
        risky = [
            ".cookies_import_tmp.txt", "temp/f.jpg", "asr_cache/s.json", "cookies_backup.json",
            "x_cookies (1).txt", "my_video.mp4", "my-notes.txt", "tmpab12cd",
            "docs/cookies_dump.json", ".COOKIES_IMPORT_TMP.TXT.bak",
            "src/hatldw/.cookies_import_tmp.txt", "src/hatldw/temp/a.jpg",
            "src/hatldw/web/Cookies_Dump.JSON", "tests/clip.MP4", "scripts/.anchor-required",
        ]
        legal = [
            ".editorconfig", "README.md", "packaging/pack_portable.py", "docs/notes.md",
            "scripts/helper.py", "tests/test_sample.py", "src/hatldw/module.py",
            "src/hatldw/api_pool.example.json", "src/hatldw/web/index.html",
            "src/hatldw/web/icon.png", "src/hatldw/web/styles/base.css",
            "src/hatldw/web/modules/app.js", "src/hatldw/web/manifest.webmanifest",
            "src/hatldw/assets/logo.svg", "src/hatldw/assets/demo.png", "models/ocr/small.onnx",
        ]
        self.assertEqual(len(risky), 15)
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            for rel in risky + legal:
                target = root / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text("fixture", encoding="utf-8")
            found = {p.relative_to(root).as_posix() for p in root_pack.collect_portable_files(root)}
            self.assertEqual(sorted(set(risky) & found), [])
            self.assertEqual(sorted(set(legal) - found), [])
            dry = root_pack.build_portable_zip(root / "out.zip", root=root, dry_run=True)
            manifest = set(dry["files"])
            self.assertEqual(sorted(set(risky) & manifest), [])
            self.assertEqual(sorted(set(legal) - manifest), [])
            out = root / "portable.zip"
            built = root_pack.build_portable_zip(out, root=root)
            self.assertTrue(built["ok"])
            with zipfile.ZipFile(out) as zf:
                names = set(zf.namelist())
            self.assertEqual(sorted(set(risky) & names), [])
            self.assertTrue(set(legal) <= names)
            self.assertIn("models/README.txt", names)
            for item in (risky[3], risky[4], risky[9], risky[12]):
                self.assertIsNotNone(root_pack.PRIVATE_RE.search(item), item)

    def test_11_portable_skips_symlink_file_and_parent_directory(self):
        import pack_portable as root_pack
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            for rel in ("packaging/linked.py", "packaging/parent/child.py", "packaging/kept.py"):
                target = root / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text("fixture", encoding="utf-8")
            linked_file = root / "packaging" / "linked.py"
            linked_parent = root / "packaging" / "parent"
            original = Path.is_symlink
            def fake_is_symlink(self):
                if self == linked_file or self == linked_parent:
                    return True
                return original(self)
            with patch.object(Path, "is_symlink", fake_is_symlink):
                found = {p.relative_to(root).as_posix() for p in root_pack.collect_portable_files(root)}
            self.assertEqual(found, {"packaging/kept.py"})


if __name__ == "__main__":
    unittest.main(verbosity=2)
