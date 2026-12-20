import ast
import asyncio
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import unittest
import zipfile
from typing import Any, Dict, List, Optional, Tuple


def _load_filebrowser_namespace(tmp_comfy: str, tmp_persist: str, active_profile: str = "sdxl"):
    app_path = os.path.join(os.path.dirname(os.path.dirname(__file__)), "app.py")
    with open(app_path, "r", encoding="utf-8") as rf:
        src = rf.read()
    tree = ast.parse(src, filename=app_path)

    wanted_assigns = {
        "_FILEBROWSER_BLOCKED_NAMES",
        "_FILEBROWSER_BLOCKED_PREFIXES",
        "_FILEBROWSER_IMAGE_EXTS",
        "_FILEBROWSER_VIDEO_EXTS",
        "_FILEBROWSER_MODEL_EXTS",
        "_FILEBROWSER_TEXT_EXTS",
        "SIMPAI_REPO_ROOT",
        "SIMPAI_STATE_ROOT",
        "SIMPAI_MODELS_ROOT",
        "SIMPAI_VENV_DIR",
    }
    wanted_funcs = {
        "_is_filebrowser_blocked_name",
        "_get_local_comfy_state_root",
        "_simpai_effective_paths",
        "_get_filebrowser_roots",
        "_get_all_workspace_output_dirs",
        "_infer_filebrowser_media_mtime",
        "_is_filebrowser_virtual_ws_root",
        "_resolve_filebrowser_path",
        "_classify_filebrowser_kind",
        "_list_filebrowser_dir",
        "_render_filebrowser_html",
        "attach_macos_api_routes",
    }
    selected = []
    for node in tree.body:
        if isinstance(node, ast.Assign):
            if any(isinstance(t, ast.Name) and t.id in wanted_assigns for t in node.targets):
                selected.append(node)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.target.id in wanted_assigns:
            selected.append(node)
        elif isinstance(node, ast.FunctionDef) and node.name in wanted_funcs:
            selected.append(node)

    mod = ast.Module(body=selected, type_ignores=[])
    ast.fix_missing_locations(mod)

    class _HTTPException(Exception):
        def __init__(self, status_code: int = 500, detail: str = ""):
            super().__init__(detail)
            self.status_code = status_code
            self.detail = detail

    class _HTMLResponse:
        def __init__(self, content: str, status_code: int = 200):
            self.content = content
            self.status_code = status_code

    class _Response:
        def __init__(self, content: bytes = b"", media_type: str = "", headers: Optional[Dict[str, str]] = None):
            self.content = content
            self.media_type = media_type
            self.headers = headers or {}

    class _FileResponse:
        def __init__(self, path: str, media_type: str = "", filename: Optional[str] = None, background: Any = None):
            self.path = path
            self.media_type = media_type
            self.filename = filename
            self.background = background

    class _BackgroundTask:
        def __init__(self, fn):
            self.fn = fn

    class _StubModel:
        def __init__(self, **kw):
            for k, v in kw.items():
                setattr(self, k, v)

    ns: Dict[str, Any] = {
        "os": os,
        "re": re,
        "shutil": shutil,
        "tempfile": tempfile,
        "json": json,
        "Any": Any,
        "Dict": Dict,
        "List": List,
        "Optional": Optional,
        "Tuple": Tuple,
        "FastAPI": Any,
        "Request": Any,
        "HTTPException": _HTTPException,
        "HTMLResponse": _HTMLResponse,
        "JSONResponse": Any,
        "StreamingResponse": Any,
        "Response": _Response,
        "FileResponse": _FileResponse,
        "BackgroundTask": _BackgroundTask,
        "UploadFile": Any,
        "File": lambda *a, **k: None,
        "Form": lambda *a, **k: None,
        "COMFYUI_STATE": {"active_profile": active_profile},
        "_get_active_comfy_profile": lambda: ns["COMFYUI_STATE"]["active_profile"],
        "_resolve_comfyui_persistence_paths": lambda: (tmp_comfy, tmp_persist, "", "", ""),
        "touch_activity": lambda: None,
    }
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name.endswith("Request"):
            ns.setdefault(node.name, _StubModel)

    exec(compile(mod, app_path, "exec"), ns)
    return ns, _HTTPException


class _FakeApp:
    def __init__(self):
        self.routes: Dict[Tuple[str, str], Any] = {}

    def get(self, path: str, **_kw):
        def _deco(fn):
            self.routes[("GET", path)] = fn
            return fn
        return _deco

    def post(self, path: str, **_kw):
        def _deco(fn):
            self.routes[("POST", path)] = fn
            return fn
        return _deco


class _FakeRequest:
    def __init__(self, json_body: Any = None, raw_chunks: Optional[List[bytes]] = None):
        self._json = json_body
        self._chunks = raw_chunks or []

    async def json(self):
        return self._json

    async def stream(self):
        for ch in self._chunks:
            yield ch


class FileBrowserTests(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp(prefix="easycolab_fb_test_")
        self.comfy_root = os.path.join(self.tmp_dir, "ComfyUI")
        self.persist_root = os.path.join(self.tmp_dir, "DrivePersist")
        for sub in ("output", "temp", "input", "models/checkpoints", "models/loras", "user/default/workflows"):
            os.makedirs(os.path.join(self.comfy_root, sub), exist_ok=True)
        os.makedirs(os.path.join(self.persist_root, "outputs"), exist_ok=True)

        # Populate sample files
        with open(os.path.join(self.comfy_root, "output", "alpha.png"), "wb") as wf:
            wf.write(b"\x89PNG\r\n\x1a\n" + b"a" * 32)
        with open(os.path.join(self.comfy_root, "output", "beta.mp4"), "wb") as wf:
            wf.write(b"0" * 64)
        with open(os.path.join(self.comfy_root, "output", ".hidden.png"), "wb") as wf:
            wf.write(b"secret")
        with open(os.path.join(self.comfy_root, "output", ".easycolab_rclone.conf"), "w", encoding="utf-8") as wf:
            wf.write("token=secret")
        with open(os.path.join(self.comfy_root, "output", "partial.png.part"), "wb") as wf:
            wf.write(b"part")
        with open(os.path.join(self.comfy_root, "temp", "preview_01.png"), "wb") as wf:
            wf.write(b"\x89PNG\r\n\x1a\npreview")

        self.ns, self.HTTPException = _load_filebrowser_namespace(self.comfy_root, self.persist_root)
        self.app = _FakeApp()
        self.ns["attach_macos_api_routes"](self.app)

    def tearDown(self):
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_roots_include_temp_and_adapt_simpai(self):
        roots = self.ns["_get_filebrowser_roots"]()
        for key in ("output", "temp", "input", "checkpoints", "diffusion_models", "loras", "workflows", "comfy_root", "drive"):
            self.assertIn(key, roots)
        self.assertEqual(roots["output"]["path"], os.path.join(self.comfy_root, "output"))
        self.assertEqual(roots["temp"]["path"], os.path.join(self.comfy_root, "temp"))

        self.ns["COMFYUI_STATE"]["active_profile"] = "simpai"
        simpai_roots = self.ns["_get_filebrowser_roots"]()
        self.assertEqual(simpai_roots["output"]["path"], os.path.join(self.persist_root, "outputs"))

        # Verify SimpAI nested comfy/input and persist/SimpleModels fallbacks
        simpai_dir = os.path.join(self.tmp_dir, "SimpAI_Studio")
        simpai_persist = os.path.join(self.tmp_dir, "EasyColab_SimpAI")
        for d in (
            os.path.join(simpai_dir, "comfy", "input"),
            os.path.join(simpai_dir, "comfy", "temp"),
            os.path.join(self.tmp_dir, "simpai_state", "gradio_tmp"),
            os.path.join(simpai_persist, "models", "checkpoints"),
            os.path.join(simpai_persist, "models", "diffusion_models"),
            os.path.join(simpai_persist, "models", "loras"),
        ):
            os.makedirs(d, exist_ok=True)
        old_fn = self.ns["_resolve_comfyui_persistence_paths"]
        try:
            self.ns["_resolve_comfyui_persistence_paths"] = lambda: (simpai_dir, simpai_persist, "", "", "")
            s_roots = self.ns["_get_filebrowser_roots"]()
            self.assertEqual(s_roots["temp"]["path"], os.path.join(self.tmp_dir, "simpai_state", "gradio_tmp"))
            self.assertEqual(s_roots["input"]["path"], os.path.join(simpai_dir, "comfy", "input"))
            self.assertEqual(s_roots["checkpoints"]["path"], os.path.join(simpai_persist, "models", "checkpoints"))
            self.assertEqual(s_roots["diffusion_models"]["path"], os.path.join(simpai_persist, "models", "diffusion_models"))
            self.assertEqual(s_roots["loras"]["path"], os.path.join(simpai_persist, "models", "loras"))

            simple_models = os.path.join(self.tmp_dir, "SimpleModels")
            os.makedirs(os.path.join(simple_models, "loras"), exist_ok=True)
            shutil.rmtree(os.path.join(simpai_persist, "models", "loras"))
            s_roots2 = self.ns["_get_filebrowser_roots"]()
            self.assertEqual(s_roots2["loras"]["path"], os.path.join(simple_models, "loras"))
        finally:
            self.ns["_resolve_comfyui_persistence_paths"] = old_fn

    def test_resolve_blocks_traversal_and_secrets_and_outside_symlinks(self):
        resolve = self.ns["_resolve_filebrowser_path"]
        with self.assertRaises(ValueError):
            resolve("output", "../temp/preview_01.png", must_exist=True)
        with self.assertRaises(ValueError):
            resolve("output", ".easycolab_rclone.conf", must_exist=False)
        with self.assertRaises(ValueError):
            resolve("output", "server.pem", must_exist=False)
        with self.assertRaises(ValueError):
            resolve("unknown_root", "", must_exist=False)

        # Outside symlink into /etc or system dir should be rejected
        outside_link = os.path.join(self.comfy_root, "output", "etc_link")
        if os.path.exists("/etc"):
            os.symlink("/etc", outside_link)
            with self.assertRaises(ValueError):
                resolve("output", "etc_link", must_exist=False)

    def test_list_filters_hidden_and_sorts(self):
        list_dir = self.ns["_list_filebrowser_dir"]
        res = list_dir(root_key="output", sort_by="name", order="asc")
        names = [f["name"] for f in res["files"]]
        self.assertEqual(names, ["alpha.png", "beta.mp4"])
        self.assertEqual(res["files"][0]["kind"], "image")
        self.assertEqual(res["files"][1]["kind"], "video")

        res_q = list_dir(root_key="output", query="beta")
        self.assertEqual([f["name"] for f in res_q["files"]], ["beta.mp4"])

        res_temp = list_dir(root_key="temp")
        self.assertEqual([f["name"] for f in res_temp["files"]], ["preview_01.png"])

    def test_html_contains_download_and_autorefresh(self):
        html = self.ns["_render_filebrowser_html"]()
        self.assertIn("toggleAutoRefresh()", html)
        self.assertIn("allGalleryBtn", html)
        self.assertIn("全部工作区成片（跨目录汇总", html)
        self.assertIn("(data.folders || []).length > 0 || (data.files || []).length > 0", html)
        self.assertIn('data.galleryFiles = (recData.files || []).filter(f => f.kind === "image" || f.kind === "video");', html)
        self.assertIn("center/contain no-repeat;min-width:240px;min-height:240px;", html)
        self.assertIn("onload=\"this.style.background='none'", html)
        self.assertIn("new Image()", html)
        self.assertIn("ArrowLeft", html)
        self.assertIn("if (dz && dm)", html)
        self.assertIn("/easycolab_files/api/download", html)
        self.assertIn('temp: "⚡"', html)
        self.assertIn("下载原文件", html)

    def test_rendered_filebrowser_script_passes_node_syntax_check(self):
        html = self.ns["_render_filebrowser_html"]()
        scripts = re.findall(r"<script(?:\s[^>]*)?>(.*?)</script>", html, flags=re.DOTALL | re.IGNORECASE)
        self.assertGreaterEqual(len(scripts), 1)
        combined_js = "\n".join(scripts)
        self.assertIn(r"""/['"()\\]/g""", combined_js)
        pnpm_node = os.path.expanduser("~/Library/pnpm/bin/node")
        node_bin = shutil.which("node") or (
            pnpm_node if os.path.isfile(pnpm_node) else None
        )
        self.assertIsNotNone(node_bin, "node binary is required for JS syntax verification")
        js_tmp = os.path.join(self.tmp_dir, "filebrowser_rendered.js")
        with open(js_tmp, "w", encoding="utf-8") as wf:
            wf.write(combined_js)
        res = subprocess.run([node_bin, "--check", js_tmp], capture_output=True, text=True, check=False)
        self.assertEqual(res.returncode, 0, f"node --check failed:\n{res.stderr}\n{res.stdout}")

    def test_list_recursive_gallery_depth_cap_badges_and_route(self):
        list_dir = self.ns["_list_filebrowser_dir"]
        list_route = self.app.routes[("GET", "/easycolab_files/api/list")]

        d1 = os.path.join(self.comfy_root, "output", "2026-11-25")
        d2 = os.path.join(self.comfy_root, "output", "2026-11-24", "sub")
        too_deep = os.path.join(self.comfy_root, "output", "a", "b", "c", "d", "e")
        os.makedirs(d1, exist_ok=True)
        os.makedirs(d2, exist_ok=True)
        os.makedirs(too_deep, exist_ok=True)

        f1 = os.path.join(d1, "shot1.png")
        f2 = os.path.join(d2, "shot2.png")
        f_deep = os.path.join(too_deep, "ignored_deep.png")
        for fp, ts in ((f1, 2000.0), (f2, 3000.0), (f_deep, 4000.0)):
            with open(fp, "wb") as wf:
                wf.write(b"\x89PNG\r\n\x1a\n" + b"x" * 16)
            os.utime(fp, (ts, ts))

        # Default recursive=False returns root folders & root files only
        flat = list_dir(root_key="output")
        self.assertNotIn("recursive", flat)
        self.assertIn("2026-11-25", [x["name"] for x in flat["folders"]])
        self.assertNotIn("shot1.png", [x["name"] for x in flat["files"]])

        # recursive=True returns nested files with folder badges, respects max_depth=4, supports route param
        rec = list_route(root="output", path="", q="", sort="mtime", order="desc", recursive=1)
        self.assertTrue(rec["recursive"])
        by_name = {f["name"]: f for f in rec["files"]}
        self.assertIn("shot1.png", by_name)
        self.assertIn("shot2.png", by_name)
        self.assertNotIn("ignored_deep.png", by_name)
        self.assertEqual(by_name["shot1.png"]["rel_path"], "2026-11-25/shot1.png")
        self.assertEqual(by_name["shot1.png"]["folder"], "SDXL/2026-11-25")
        self.assertEqual(by_name["shot2.png"]["rel_path"], "2026-11-24/sub/shot2.png")
        self.assertEqual(by_name["shot2.png"]["folder"], "SDXL/2026-11-24/sub")

        # Cap at 1000 newest files when >1000 exist
        bulk_dir = os.path.join(self.comfy_root, "output", "2026-11-26")
        os.makedirs(bulk_dir, exist_ok=True)
        base_ts = time.time() + 100.0
        for i in range(1010):
            bfp = os.path.join(bulk_dir, f"img_{i:04d}.png")
            with open(bfp, "wb") as wf:
                wf.write(b"x")
            os.utime(bfp, (base_ts + i, base_ts + i))
        rec_capped = list_dir(root_key="output", recursive=True)
        self.assertEqual(len(rec_capped["files"]), 1000)
        self.assertEqual(rec_capped["files"][0]["name"], "img_1009.png")
        self.assertNotIn("beta.mp4", [x["name"] for x in rec_capped["files"]])

    def test_routes_upload_zip_mkdir_rename_delete(self):
        upload_fn = self.app.routes[("POST", "/easycolab_files/api/upload_raw")]
        up_res = asyncio.run(
            upload_fn(_FakeRequest(raw_chunks=[b"hello ", b"world"]), root="input", path="", filename="ref.txt")
        )
        self.assertTrue(up_res["ok"])
        self.assertEqual(up_res["size"], 11)
        self.assertTrue(os.path.isfile(os.path.join(self.comfy_root, "input", "ref.txt")))

        mkdir_fn = self.app.routes[("POST", "/easycolab_files/api/mkdir")]
        asyncio.run(mkdir_fn(_FakeRequest(json_body={"root": "input", "path": "", "name": "sub_dir"})))
        self.assertTrue(os.path.isdir(os.path.join(self.comfy_root, "input", "sub_dir")))

        rename_fn = self.app.routes[("POST", "/easycolab_files/api/rename")]
        asyncio.run(rename_fn(_FakeRequest(json_body={"root": "input", "path": "ref.txt", "new_name": "ref2.txt"})))
        self.assertTrue(os.path.isfile(os.path.join(self.comfy_root, "input", "ref2.txt")))

        zip_fn = self.app.routes[("POST", "/easycolab_files/api/download_zip")]
        zip_resp = asyncio.run(
            zip_fn(_FakeRequest(json_body={"root": "output", "paths": ["alpha.png", "beta.mp4"]}))
        )
        try:
            with zipfile.ZipFile(zip_resp.path, "r") as zf:
                self.assertEqual(sorted(zf.namelist()), ["alpha.png", "beta.mp4"])
        finally:
            if zip_resp.background and callable(zip_resp.background.fn):
                zip_resp.background.fn()
        self.assertFalse(os.path.exists(zip_resp.path))

        del_fn = self.app.routes[("POST", "/easycolab_files/api/delete")]
        del_res = asyncio.run(del_fn(_FakeRequest(json_body={"root": "input", "paths": ["ref2.txt", "sub_dir"]})))
        self.assertEqual(del_res["deleted"], 2)
        self.assertFalse(os.path.exists(os.path.join(self.comfy_root, "input", "ref2.txt")))

    def test_cross_workspace_outputs_routes_and_virtual_root_protection(self):
        drive_parent = os.path.join(self.tmp_dir, "EasyColab_Drive")
        simpai_root = os.path.join(drive_parent, "EasyColab_SimpAI")
        simpai_out = os.path.join(simpai_root, "outputs", "2026-11-26")
        allinone_out = os.path.join(drive_parent, "EasyColab_AllInOne", "output")
        qwen_out = os.path.join(drive_parent, "EasyColab_Qwen21", "output", "2026-11-25")
        empty_common = os.path.join(drive_parent, "EasyColab_Outputs")
        os.makedirs(simpai_out, exist_ok=True)
        os.makedirs(allinone_out, exist_ok=True)
        os.makedirs(qwen_out, exist_ok=True)
        os.makedirs(empty_common, exist_ok=True)

        simpai_img = os.path.join(simpai_out, "2026-11-26_08-39-23_5030.png")
        allinone_img = os.path.join(allinone_out, "AIO_20261126165142_00001_.png")
        qwen_vid = os.path.join(qwen_out, "QW21_20261125200000_00001_.mp4")
        for fp in (simpai_img, allinone_img, qwen_vid):
            with open(fp, "wb") as wf:
                wf.write(b"\x89PNG\r\n\x1a\n" + b"z" * 24)
            # Simulate rclone --no-modtime returning stale uniform mtime
            os.utime(fp, (1700000000.0, 1700000000.0))

        self.ns["COMFYUI_STATE"]["active_profile"] = "simpai"
        old_resolve = self.ns["_resolve_comfyui_persistence_paths"]
        try:
            self.ns["_resolve_comfyui_persistence_paths"] = lambda: (
                os.path.join(self.tmp_dir, "SimpAI_Studio"),
                simpai_root,
                "",
                "",
                "",
            )
            ws_dirs = self.ns["_get_all_workspace_output_dirs"]()
            self.assertEqual([w["key"] for w in ws_dirs], ["simpai", "allinone", "qwen21", "common"])
            self.assertTrue(ws_dirs[0]["is_active"])
            self.assertFalse(ws_dirs[1]["is_active"])

            list_dir = self.ns["_list_filebrowser_dir"]
            flat = list_dir(root_key="output", recursive=False)
            folder_names = [f["name"] for f in flat["folders"]]
            self.assertIn("2026-11-26", folder_names)
            self.assertIn("📦 全能整合 AllInOne 输出", folder_names)
            self.assertIn("📦 Qwen 2.1 输出", folder_names)
            self.assertNotIn("📦 通用输出 输出", folder_names)  # empty workspace excluded
            self.assertNotIn("📦 SimpAI 输出", folder_names)    # active workspace not duplicated

            rec = list_dir(root_key="output", recursive=True)
            by_name = {f["name"]: f for f in rec["files"]}
            self.assertEqual(
                [f["name"] for f in rec["files"]],
                ["AIO_20261126165142_00001_.png", "2026-11-26_08-39-23_5030.png", "QW21_20261125200000_00001_.mp4"],
            )
            self.assertEqual(by_name["2026-11-26_08-39-23_5030.png"]["rel_path"], "2026-11-26/2026-11-26_08-39-23_5030.png")
            self.assertEqual(by_name["2026-11-26_08-39-23_5030.png"]["folder"], "SimpAI/2026-11-26")
            self.assertEqual(by_name["AIO_20261126165142_00001_.png"]["rel_path"], "__ws__/allinone/AIO_20261126165142_00001_.png")
            self.assertEqual(by_name["AIO_20261126165142_00001_.png"]["folder"], "全能整合 AllInOne")
            self.assertEqual(by_name["QW21_20261125200000_00001_.mp4"]["rel_path"], "__ws__/qwen21/2026-11-25/QW21_20261125200000_00001_.mp4")
            self.assertEqual(by_name["QW21_20261125200000_00001_.mp4"]["folder"], "Qwen 2.1/2026-11-25")

            # Click into sibling workspace virtual dir
            sib_flat = list_dir(root_key="output", rel_path="__ws__/allinone", recursive=False)
            self.assertEqual(sib_flat["files"][0]["rel_path"], "__ws__/allinone/AIO_20261126165142_00001_.png")

            # Verify /thumb, /download, /download_zip, /rename, /delete on __ws__ paths
            thumb_fn = self.app.routes[("GET", "/easycolab_files/api/thumb")]
            dl_fn = self.app.routes[("GET", "/easycolab_files/api/download")]
            zip_fn = self.app.routes[("POST", "/easycolab_files/api/download_zip")]
            rename_fn = self.app.routes[("POST", "/easycolab_files/api/rename")]
            del_fn = self.app.routes[("POST", "/easycolab_files/api/delete")]

            thumb_resp = thumb_fn(root="output", path="__ws__/allinone/AIO_20261126165142_00001_.png")
            self.assertTrue(getattr(thumb_resp, "path", "") or getattr(thumb_resp, "content", b""))

            dl_resp = dl_fn(root="output", path="__ws__/allinone/AIO_20261126165142_00001_.png")
            self.assertEqual(dl_resp.path, os.path.abspath(allinone_img))

            zip_resp = asyncio.run(
                zip_fn(_FakeRequest(json_body={
                    "root": "output",
                    "paths": [
                        "2026-11-26/2026-11-26_08-39-23_5030.png",
                        "__ws__/allinone/AIO_20261126165142_00001_.png",
                    ],
                }))
            )
            try:
                with zipfile.ZipFile(zip_resp.path, "r") as zf:
                    self.assertEqual(
                        sorted(zf.namelist()),
                        [
                            "2026-11-26/2026-11-26_08-39-23_5030.png",
                            "__ws__/allinone/AIO_20261126165142_00001_.png",
                        ],
                    )
            finally:
                if zip_resp.background and callable(zip_resp.background.fn):
                    zip_resp.background.fn()

            # Protect virtual workspace roots and block traversal/unknown workspace
            with self.assertRaises(self.HTTPException) as ctx_ren_ws:
                asyncio.run(rename_fn(_FakeRequest(json_body={"root": "output", "path": "__ws__/allinone", "new_name": "hacked"})))
            self.assertEqual(ctx_ren_ws.exception.status_code, 400)

            with self.assertRaises(self.HTTPException) as ctx_del_ws:
                asyncio.run(del_fn(_FakeRequest(json_body={"root": "output", "paths": ["__ws__/allinone"]})))
            self.assertEqual(ctx_del_ws.exception.status_code, 400)

            with self.assertRaises(ValueError):
                self.ns["_resolve_filebrowser_path"]("output", "__ws__", must_exist=False)
            with self.assertRaises(ValueError):
                self.ns["_resolve_filebrowser_path"]("output", "__ws__/nonexistent", must_exist=False)
            with self.assertRaises(ValueError):
                self.ns["_resolve_filebrowser_path"]("output", "__ws__/allinone/../secret", must_exist=False)

            # Allow rename & delete on files inside sibling workspace
            asyncio.run(rename_fn(_FakeRequest(json_body={
                "root": "output",
                "path": "__ws__/allinone/AIO_20261126165142_00001_.png",
                "new_name": "renamed.png",
            })))
            self.assertTrue(os.path.isfile(os.path.join(allinone_out, "renamed.png")))
            del_sib = asyncio.run(del_fn(_FakeRequest(json_body={
                "root": "output",
                "paths": ["__ws__/allinone/renamed.png"],
            })))
            self.assertEqual(del_sib["deleted"], 1)
            self.assertFalse(os.path.exists(os.path.join(allinone_out, "renamed.png")))
        finally:
            self.ns["_resolve_comfyui_persistence_paths"] = old_resolve

    def test_infer_filebrowser_media_mtime(self):
        from datetime import datetime, timedelta, timezone

        infer = self.ns["_infer_filebrowser_media_mtime"]
        t_simpai = infer("2026-11-26_08-39-23_5030.png", 100.0)
        self.assertEqual(t_simpai, datetime(2026, 11, 26, 8, 39, 23, tzinfo=timezone.utc).timestamp())

        t_comfy = infer("QW21-Turbo-3DAngle-20261126165142_00001_.png", 100.0)
        self.assertEqual(t_comfy, datetime(2026, 11, 26, 16, 51, 42, tzinfo=timezone(timedelta(hours=8))).timestamp())
        self.assertGreater(t_comfy, t_simpai)

        # Invalid calendar dates or unmatched names fall back to stat_mtime
        self.assertEqual(infer("20260230120000_00001_.png", 42.5), 42.5)
        self.assertEqual(infer("2026-13-45_25-00-00_01.png", 42.5), 42.5)
        self.assertEqual(infer("plain_output.png", 42.5), 42.5)


if __name__ == "__main__":
    unittest.main()
