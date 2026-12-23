"""E2E 测试夹具：Mock 后端线程 + Next.js dev 服务器 + Microsoft Edge（Playwright）。

运行（需本机已安装 Microsoft Edge，无需下载浏览器内核）：
    cd backend
    .venv/Scripts/python -m pytest e2e -q
"""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import threading
import time
from pathlib import Path

import httpx
import pytest
import uvicorn
from playwright.sync_api import sync_playwright

REPO_ROOT = Path(__file__).resolve().parents[2]
FRONTEND_DIR = REPO_ROOT / "frontend"


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@pytest.fixture(scope="session")
def mock_backend() -> str:
    from e2e.mock_backend import app

    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{port}"
    for _ in range(100):
        try:
            if httpx.get(base + "/healthz", timeout=1).status_code == 200:
                break
        except Exception:
            time.sleep(0.1)
    yield base
    server.should_exit = True
    thread.join(timeout=5)


@pytest.fixture(scope="session")
def frontend_base(mock_backend: str) -> str:
    port = _free_port()
    node = shutil.which("node") or r"C:\Program Files\nodejs\node.exe"
    next_bin = FRONTEND_DIR / "node_modules" / "next" / "dist" / "bin" / "next"
    env = os.environ.copy()
    env["BACKEND_ORIGIN"] = mock_backend
    env["NEXT_TELEMETRY_DISABLED"] = "1"
    env.pop("NEXT_PUBLIC_API_BASE_URL", None)
    proc = subprocess.Popen(
        [node, str(next_bin), "dev", "-p", str(port)],
        cwd=str(FRONTEND_DIR),
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    base = f"http://127.0.0.1:{port}"
    try:
        ready = False
        for _ in range(600):  # 最多等待 ~120s（首次编译较慢）
            if proc.poll() is not None:
                break
            try:
                if httpx.get(base + "/", timeout=2).status_code == 200:
                    ready = True
                    break
            except Exception:
                time.sleep(0.2)
        if not ready:
            raise RuntimeError("frontend dev server failed to start")
        # 预热主要路由，减少测试内首访编译等待
        for path in ("/", "/history", "/r/warmup-token"):
            try:
                httpx.get(base + path, timeout=60)
            except Exception:
                pass
        yield base
    finally:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        else:
            proc.terminate()


@pytest.fixture(scope="session")
def edge_browser():
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="msedge", headless=True)
        yield browser
        browser.close()


@pytest.fixture
def page(edge_browser, mock_backend: str):
    httpx.post(mock_backend + "/__reset", timeout=5)
    context = edge_browser.new_context(viewport={"width": 1280, "height": 900})
    page = context.new_page()
    page.set_default_timeout(15000)
    yield page
    context.close()
