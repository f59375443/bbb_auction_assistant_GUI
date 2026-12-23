# -*- coding: utf-8 -*-
"""Python 客户端：通过文件 IPC 调用常驻管理员辅助桥。

只调用用户授权的本机辅助桥；不启动/关闭辅助进程。
截图坐标：辅助桥使用物理屏幕像素；vision 返回的 OCR 框是窗口内坐标。
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from typing import Any

from autoplayer.deployment import resolve_layout


ROOT = Path(__file__).resolve().parent.parent
EMPTY_PERMISSION_MESSAGE = ""


class BridgeError(RuntimeError):
    pass


class BridgePaused(BridgeError):
    pass


def default_runtime_dir() -> Path:
    return resolve_layout().runtime


class Bridge:
    def __init__(self, runtime: Path | None = None, timeout_s: float = 12.0):
        self.layout = resolve_layout()
        self.runtime = Path(runtime) if runtime else self.layout.runtime
        self.ipc = self.runtime / "ipc"
        self.req = self.ipc / "req"
        self.rsp = self.ipc / "rsp"
        self.captures = self.runtime / "captures"
        self.timeout_s = timeout_s
        self._counter = 0
        self.origin = (0, 0)
        self.window_rect: list[int] | None = None

    def _next(self, cmd: str) -> str:
        self._counter += 1
        return f"{time.time_ns()}_{os.getpid()}_{self._counter}_{cmd}"

    def request(self, payload: dict[str, Any], timeout_s: float | None = None) -> dict[str, Any]:
        if payload.get('cmd') not in ('ping', 'shot') and self.layout.paused_at():
            raise BridgePaused('STOP 已生效，未发送输入。')
        if self.runtime == self.layout.runtime and getattr(sys, 'frozen', False):
            self.layout.require_runtime()
        for d in (self.req, self.rsp, self.captures):
            d.mkdir(parents=True, exist_ok=True)
        name = self._next(str(payload.get("cmd", "x")))
        base = f"req_{name}"
        req_path = self.req / f"{base}.json"
        rsp_path = self.rsp / f"rsp_{name}.json"
        tmp = self.req / f"{base}.tmp"
        tmp.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        os.replace(tmp, req_path)
        deadline = time.monotonic() + (timeout_s or self.timeout_s)
        while time.monotonic() < deadline:
            if rsp_path.exists():
                try:
                    res = json.loads(rsp_path.read_text(encoding="utf-8-sig"))
                except Exception:
                    time.sleep(0.03)
                    continue
                try:
                    rsp_path.unlink(missing_ok=True)
                except Exception:
                    pass
                if not res.get("ok"):
                    raise BridgeError(f"辅助桥 {payload.get('cmd')} 失败: {res.get('error')}")
                return res
            time.sleep(0.025)
        req_path.unlink(missing_ok=True)
        raise BridgeError(f"辅助桥超时：{payload.get('cmd')}（{timeout_s or self.timeout_s}s），请检查 {self.runtime}")

    def ping(self) -> dict[str, Any]:
        r = self.request({"cmd": "ping"}, timeout_s=3.0)
        if r.get("rect"):
            self.window_rect = list(r["rect"])
            self.origin = (int(r["rect"][0]), int(r["rect"][1]))
        return r

    def shot(self, name: str | None = None, timeout_s: float = 12.0) -> Path:
        if not name:
            name = time.strftime("auto_%H%M%S") + f"_{int((time.time() % 1) * 1000):03d}"
        path = self.captures / (name if name.endswith(".png") else name + ".png")
        self.request({"cmd": "shot", "path": str(path)}, timeout_s)
        if not path.exists():
            raise BridgeError(f"未生成截图：{path}")
        return path

    def click(self, x: int, y: int, button: str = "left", count: int = 1) -> dict[str, Any]:
        return self.request({"cmd": "click", "x": int(x), "y": int(y), "button": button, "count": count})

    def move(self, x: int, y: int) -> dict[str, Any]:
        return self.request({"cmd": "move", "x": int(x), "y": int(y)})

    def key(self, key: str) -> dict[str, Any]:
        return self.request({"cmd": "key", "key": key})

    def type_text(self, text: str) -> dict[str, Any]:
        return self.request({"cmd": "type", "text": str(text)})

    def wheel(self, x: int, y: int, delta: int = -120, count: int = 1) -> dict[str, Any]:
        return self.request({"cmd": "wheel", "x": int(x), "y": int(y), "delta": int(delta), "count": int(count)})

    def to_screen(self, local_x: float, local_y: float) -> tuple[int, int]:
        return int(round(self.origin[0] + local_x)), int(round(self.origin[1] + local_y))
