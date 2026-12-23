# -*- coding: utf-8 -*-
"""右侧牌面的多帧视觉扫描：把滚动过的高度/颜色信息聚合，弥补单帧视野不足。"""
from __future__ import annotations
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

ROI = (1930, 340, 3190, 1480)


def thumb(path: str | Path) -> np.ndarray:
    """把牌面区域缩放为小灰度指纹，用于判断滚动后画面是否变化。"""
    im = Image.open(path).convert("L")
    w, h = im.size
    sx, sy = w / 3206.0, h / 1840.0
    x0, y0, x1, y1 = ROI
    crop = im.crop((int(x0 * sx), int(y0 * sy), int(x1 * sx), int(y1 * sy))).resize((72, 96))
    return np.asarray(crop, dtype=np.float32)


def diff(a: np.ndarray, b: np.ndarray) -> float:
    return float(np.mean(np.abs(a - b)))


def catalog_boxes(frames: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """把完整矩形映射回七列棋盘。只对齐有滑条的原图，不用滚轮次数推算位移。"""
    boxes = {}
    occupied = {}
    ambiguous = set()
    for i, frame in enumerate(frames):
        scroll = frame.get('scroll')
        if not scroll or frame.get('error'):
            continue
        for name, group in frame.get('color_groups', {}).items():
            for shape in group.get('shapes', []):
                x, y, w, h = shape['bbox']
                cols, rows = shape['cols'], shape['rows']
                # 约 170px 网格，色块边缘各缩进 5~21px。剔除视口切边、图标、粘连。
                if (not (1 <= cols <= 3 and 1 <= rows <= 3) or y <= 358 or y+h >= 1479
                        or not 5 <= cols*170-w <= 46 or not 5 <= rows*170-h <= 46
                        or shape['area_px'] < .94*w*h):
                    continue
                gx = (x + w/2 - 1943)/170 - cols/2
                gy = (y + h/2 + scroll['offset'] - 362)/170 - rows/2
                col, row = round(gx), round(gy)
                if not (0 <= col <= 7-cols and row >= 0 and abs(gx-col) < .12 and abs(gy-row) < .18):
                    continue
                key = (col, row, cols, rows, name)
                if key in boxes:
                    boxes[key]['views'] += 1
                    continue
                boxes[key] = dict(color=name, shape=f'{cols}×{rows}', col=col, row=row, views=1, frame=i)
                for xx in range(col, col+cols):
                    for yy in range(row, row+rows):
                        other = occupied.setdefault((xx, yy), key)
                        if other != key:
                            ambiguous.update((key, other))
    return [box for key, box in boxes.items() if key not in ambiguous]


def merge_visual(frames: list[dict[str, Any]]) -> dict[str, Any]:
    """只聚合“是否曾看见/单帧最大可见量”，不把跨帧重复出现的同一块重复求和。"""
    shapes = []
    color_shapes: dict[str, list[dict[str, Any]]] = {}
    for i, v in enumerate(frames):
        for s in v.get("red_shapes", []):
            item = dict(s); item["frame"] = i
            shapes.append(item)
        for name, g in (v.get("color_groups") or {}).items():
            for s in g.get("shapes", []):
                if s.get("color") == "红":
                    continue  # 红色沿用下方已校验的red_shapes，避免重复记录
                item = dict(s); item["frame"] = i
                color_shapes.setdefault(name, []).append(item)
    color_groups: dict[str, dict[str, Any]] = {}
    for name in ("红色", "紫色", "蓝色", "绿色", "金色"):
        if name == "红色":
            count = max((int(v.get("red_count", 0)) for v in frames), default=0)
            cells = max((int(v.get("red_cells", 0)) for v in frames), default=0)
            group_shapes = shapes
        else:
            count = max((int((v.get("color_groups") or {}).get(name, {}).get("count", 0)) for v in frames), default=0)
            cells = max((int((v.get("color_groups") or {}).get(name, {}).get("cells", 0)) for v in frames), default=0)
            group_shapes = color_shapes.get(name, [])
        color_groups[name] = {"count": count, "cells": cells, "shapes": group_shapes,
                              "scope": "max_visible_in_any_scanned_frame_not_unique_union"}
    return {
        "source": "scroll_scan", "frames": len(frames),
        "red_shapes": shapes,
        "red_count": max((int(v.get("red_count", 0)) for v in frames), default=0),
        "red_cells": max((int(v.get("red_cells", 0)) for v in frames), default=0),
        "red_3x3": any(bool(v.get("red_3x3")) for v in frames),
        "color_groups": color_groups, "catalog_boxes": catalog_boxes(frames),
        "color_counts": {k: g["count"] for k, g in color_groups.items()},
        "color_counts_exact": {}, "scan_complete": False,
        "errors": [v.get("error") for v in frames if v.get("error")],
    }
