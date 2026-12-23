"""程序位置、运行目录和用户手动暂停。只读状态查询不会创建目录或发出桥请求。"""
from __future__ import annotations

import json
import sys
import time
from dataclasses import dataclass
from pathlib import Path

BUILD = 'A4.5.6'


@dataclass(frozen=True)
class Layout:
    app: Path
    runtime: Path
    control: Path
    error_wait_timeout: float = 15.0

    @property
    def stop(self):
        return self.control / 'STOP'

    def paused_at(self):
        for flag in (self.stop, self.app / 'STOP'):
            if flag.exists() or flag.is_symlink():
                return flag
        return None

    def ready_marker(self):
        return self.runtime / 'ipc' / 'ready.txt'

    def require_runtime(self):
        if not self.ready_marker().is_file():
            raise RuntimeError(f'未找到桥就绪标记：{self.ready_marker()}。请检查配置和管理员桥，不会自动启动。')


def resolve_layout(app: Path | None = None, *, frozen: bool | None = None) -> Layout:
    if frozen is None:
        frozen = getattr(sys, 'frozen', False)
    app = (app or (Path(sys.executable).parent if frozen else Path(__file__).parent.parent)).resolve()
    config = app / 'config.json'
    settings = {}
    if config.exists():
        try:
            settings = json.loads(config.read_text(encoding='utf-8-sig'))
            if not isinstance(settings, dict):
                raise ValueError('配置必须为对象')
        except (OSError, ValueError) as exc:
            raise RuntimeError(f'无法读取 {config}，已停止，不回退到其他目录：{exc}') from exc
    # 公开发行版的控制目录固定在应用根下；不采用开发机的路径环境变量。
    if settings.get('runtime_dir','runtime') not in ('runtime','./runtime'):
        raise RuntimeError('发行版仅接受本目录中的 runtime；请勿复用其他安装的配置。')
    runtime = app / 'runtime'
    for item in (runtime, app / 'runs', app / 'STOP'):
        if item.resolve() != item or item.is_symlink():
            raise RuntimeError('运行数据目录或暂停文件不可链接到外部位置。')
    timeout=settings.get('error_wait_timeout',15)
    if type(timeout) not in (int,float) or not 1 <= timeout <= 120:
        raise RuntimeError('error_wait_timeout 必须为 1 至 120 秒的数字')
    return Layout(app, runtime, app, float(timeout))


def pause_reason(flag: Path) -> str:
    if not flag.is_file() or flag.is_symlink():
        return '暂停标记不是普通文件，请手动核查'
    try:
        with flag.open('rb') as f:
            return f.read(512).decode('utf-8-sig', errors='replace').strip() or '手动暂停'
    except OSError:
        return '无法读取暂停说明，请检查权限'


def stop_token(flag: Path):
    if flag.name != 'STOP' or flag.is_symlink() or not flag.is_file():
        raise RuntimeError('仅允许管理普通 STOP 文件')
    stat = flag.stat()
    return stat.st_ino, stat.st_mtime_ns, stat.st_size


def resume_manually(layout: Layout, flag: Path, token, confirmation: str):
    """仅在用户单独确认后归档旧标记，绝不顺带进入游戏。"""
    if confirmation.strip().upper() not in ('RESUME', '解除暂停'):
        return None
    if flag != layout.paused_at() or stop_token(flag) != token:
        raise RuntimeError('暂停标记已更新，保留新暂停状态，请重新核对。')
    archived = flag.with_name(f'STOP.resumed-{time.time_ns()}')
    flag.rename(archived)
    return archived
