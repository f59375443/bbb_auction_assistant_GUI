# -*- coding: utf-8 -*-
"""视觉识别：RapidOCR 提取文字框，再按固定 3206×1840 窗口布局解析成游戏状态。"""
from __future__ import annotations

import re
import time
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

from autoplayer.lobby import lobby_fields, table_partner, switch_icon, partner_menu

_ENGINE = None


def engine():
    global _ENGINE
    if _ENGINE is None:
        from rapidocr_onnxruntime import RapidOCR
        _ENGINE = RapidOCR()
    return _ENGINE


def normalize(s: str) -> str:
    trans = str.maketrans("０１２３４５６７８９：，．－～", "0123456789:,.-~")
    return re.sub(r"\s+", "", (s or "").translate(trans))


def recognize(path: str | Path) -> list[dict[str, Any]]:
    started = time.perf_counter()
    result, _ = engine()(str(path))
    items: list[dict[str, Any]] = []
    for box, text, conf in result or []:
        xs = [float(p[0]) for p in box]
        ys = [float(p[1]) for p in box]
        x0, y0, x1, y1 = min(xs), min(ys), max(xs), max(ys)
        items.append({"text": str(text), "norm": normalize(text), "conf": round(float(conf), 3),
                      "box": [round(x0), round(y0), round(x1), round(y1)],
                      "cx": (x0 + x1) / 2, "cy": (y0 + y1) / 2})
    items.sort(key=lambda z: (z["box"][1], z["box"][0]))
    return items


def _money(s: str) -> int | None:
    m = re.search(r"([\d,]+)", normalize(s))
    if not m:
        return None
    try:
        return int(m.group(1).replace(",", ""))
    except ValueError:
        return None


def _top_funds(items: list[dict[str, Any]]) -> tuple[int | None, str | None]:
    for it in items:
        if it["cy"] < 360 and it["cx"] > 2450:
            n = it["norm"]
            if "万" in n:
                m = re.search(r"(\d+(?:\.\d+)?)万", n)
                if m:
                    return int(round(float(m.group(1)) * 10000)), n
            # OCR 有时把“我的资金”和数额连成一个框
            m = re.search(r"([\d,]{4,})", n)
            if m:
                v = _money(m.group(1))
                if v is not None:
                    return v, n
    return None, None


def _timer(items: list[dict[str, Any]]) -> int | None:
    for it in items:
        if 1350 <= it["cx"] <= 1900 and it["cy"] < 190:
            m = re.search(r"(\d{1,2}):(\d{2})", it["norm"])
            if m:
                return int(m.group(1)) * 60 + int(m.group(2))
    return None


def _round(items: list[dict[str, Any]]) -> int | None:
    hits = set()
    for it in items:
        # 下方 676/962 等位置是历史轮次，绝不能据此授权。
        m = re.fullmatch(r'第([1-5])[回囬]合',it['norm'])
        if m and 1370<=it['cx']<=1540 and 264<=it['cy']<=363 and it['conf']>=.90:
            hits.add(int(m[1]))
    return next(iter(hits)) if len(hits)==1 else None


def notice_fields(path, items):
    """顶部时长文字与实际的珊瑚红底、暗红交叉双斜线必须同时存在才返回点击点。"""
    from PIL import Image
    import cv2
    import numpy as np
    text=''.join(it['norm'] for it in items if 235<=it['cy']<=338 and 800<=it['cx']<=2450 and it['conf']>=.82)
    message=bool(re.search(r'累计游玩时长|游玩时长已达|时长已达\d+小时|小时[，,]?请注意休息',text))
    result={'notice_present':True} if message else {}
    try:
        with Image.open(path) as im:
            if im.size!=(3206,1840):
                return result
            roi=np.asarray(im.crop((2300,231,2430,345)).convert('RGB'),dtype=np.int16)
    except (OSError,ValueError):
        return result
    r,g,b=roi.transpose((2,0,1))
    bg=(r>225)&(g>105)&(g<165)&(b>90)&(b<155)&(abs(g-b)<30)
    if bg.sum()<3500:
        return result
    dark=(r>90)&(r<160)&(g<60)&(b<65)&(r-g>65)
    hits=[]
    for x,y,w,h,area in cv2.connectedComponentsWithStats(dark.astype('uint8'))[2][1:].tolist():
        if not (34<=w<=48 and 34<=h<=48 and 620<=area<=1250):
            continue
        cx,cy=x+w//2,y+h//2
        if abs(cx-72)>10 or abs(cy-56)>10:
            continue
        arms = [dark[cy+j-3:cy+j+4,cx+i-3:cx+i+4].mean() for i in (-13,13) for j in (-13,13)]
        gaps = [bg[cy+j-3:cy+j+4,cx+i-3:cx+i+4].mean() for i,j in [(0,16),(0,-16),(16,0),(-16,0)]]
        if min(arms)>.65 and min(gaps)>.65 and dark[cy,cx]:
            hits.append([2300+cx,231+cy])
    if len(hits)==1:
        result['notice_present']=True
        if message:
            result['notice_close']=hits[0]
    return result


def _button(items, name, x, y):
    hits=[it for it in items if it['norm']==name and it['conf']>=.92 and abs(it['cx']-x)<85 and abs(it['cy']-y)<50]
    return [round(hits[0]['cx']),round(hits[0]['cy'])] if len(hits)==1 else None


def _pass_dialog(items):
    if not (_button(items,'放弃出价',1603,451) and _button(items,'取消',1225,1243)):
        return None
    if not any(775<=it['cy']<=890 and 1400<=it['cx']<=1800 and it['conf']>=.92
               and re.fullmatch(r'是否确认放弃出价[?？]放弃后无法参与本回合竞拍[。！!]?',it['norm']) for it in items):
        return None
    return _button(items,'确认',1983,1243)


def _pass_zero(path,items):
    if _button(items,'0',2870,1648):
        return True
    if not any(it['norm']=='0' and abs(it['cx']-2870)<40 and abs(it['cy']-1648)<40 for it in items):
        return False
    from PIL import Image
    import numpy as np
    try:
        with Image.open(path) as im:
            if im.size!=(3206,1840):
                return False
            roi=np.asarray(im.crop((2825,1600,2915,1690)).convert('RGB'))
        result,_=engine()(roi,use_det=False,use_cls=False)
        return bool(result and len(result)==1 and result[0][0]=='0' and result[0][1]>=.92)
    except (OSError,ValueError,TypeError):
        return False


def _range(items: list[dict[str, Any]]) -> list[int] | None:
    # 顶栏揭示区间，位于右侧牌面上方。
    txt = "|".join(it["norm"] for it in items if it["box"][0] > 2100 and 180 <= it["cy"] < 380)
    for m in re.finditer(r"(\d{1,3}(?:,\d{3})+|\d{4,7})[-–—~～至](\d{1,3}(?:,\d{3})+|\d{4,7})", txt):
        lo, hi = int(m.group(1).replace(",", "")), int(m.group(2).replace(",", ""))
        if 0 < lo <= hi:
            return [lo, hi]
    # 兼容 OCR 把两个端点拆成两个框
    nums = []
    for it in sorted((x for x in items if x["box"][0] > 2480 and 180 <= x["cy"] < 380), key=lambda z: z["box"][0]):
        if re.fullmatch(r"\d{1,3}(?:,\d{3})+|\d{4,7}", it["norm"]):
            nums.append(int(it["norm"].replace(",", "")))
    if len(nums) >= 2:
        return [nums[0], nums[1]]
    return None


def _range_recheck(path: str | Path) -> list[int] | None:
    """顶栏仅数字的字形容易被整屏OCR吞逗号/漏字；裁出该区域单独识别更稳。"""
    try:
        from PIL import Image
        import numpy as np
        im = Image.open(path).convert("RGB")
        sx, sy = im.width / 3206.0, im.height / 1840.0
        box = tuple(int(v) for v in (2460 * sx, 225 * sy, 3080 * sx, 350 * sy))
        crop = np.asarray(im.crop(box))
        res, _ = engine()(crop, use_det=False, use_cls=False)
        raw = "".join(str(x[0]) for x in (res or []))
        txt = normalize(raw).replace("—", "-").replace("–", "-")
        for m in re.finditer(r"(\d{1,3}(?:,\d{3})+|\d{4,7})-(\d{1,3}(?:,\d{3})+|\d{4,7})", txt):
            lo, hi = int(m.group(1).replace(",", "")), int(m.group(2).replace(",", ""))
            if 0 < lo <= hi:
                return [lo, hi]
    except Exception:
        return None
    return None


def _open_lower(items: list[dict[str, Any]]) -> int | None:
    for it in items:
        if it["box"][0] > 2100 and it["cy"] < 380:
            m = re.search(r"(\d{1,3}(?:,\d{3})+|\d{4,7})\+", it["norm"])
            if m:
                return int(m.group(1).replace(",", ""))
    return None


def _open_lower_recheck(path: str | Path) -> int | None:
    try:
        from PIL import Image
        import numpy as np
        im = Image.open(path).convert("RGB")
        sx, sy = im.width / 3206.0, im.height / 1840.0
        crop = np.asarray(im.crop(tuple(int(v) for v in (2460 * sx, 225 * sy, 3080 * sx, 350 * sy))))
        res, _ = engine()(crop, use_det=False, use_cls=False)
        txt = normalize("".join(str(x[0]) for x in (res or [])))
        m = re.search(r"(\d{1,3}(?:,\d{3})+|\d{4,7})\+", txt)
        return int(m.group(1).replace(",", "")) if m else None
    except Exception:
        return None


def _range_contrast(path):
    """顶栏粘连时仅信任两种独立裁剪一致、有横线和合法千分位的结果。"""
    import numpy as np
    from PIL import Image
    try:
        with Image.open(path) as image:
            if image.size != (3206,1840):
                return None
            band = image.crop((2480,250,3060,340)).convert('L')
        readings = []
        number = r'([1-9][0-9]{0,2}(?:,[0-9]{3}){1,2})'
        for box,threshold,scale in [((10,2,570,88),128,1),((20,10,580,82),120,2),((0,1,580,79),128,1)]:
            line = band.crop(box)
            pixels = np.array(line)
            binary = Image.fromarray((pixels>threshold).astype('uint8')*255)
            if scale>1:
                binary=binary.resize((line.width*scale,line.height*scale),Image.Resampling.LANCZOS)
            res,_ = engine()(np.asarray(binary),use_det=False,use_cls=False)
            if not res or len(res)!=1 or res[0][1]<.91:
                continue
            match=re.fullmatch(number+r'[-–—]'+number,normalize(res[0][0]))
            if not match:
                continue
            pair=[int(x.replace(',','')) for x in match.groups()]
            if pair[0]>pair[1] or (readings and readings[0]!=pair):
                return None
            readings.append(pair)
            if len(readings)==2:
                return pair
    except (OSError,ValueError,TypeError,IndexError):
        return None
    return None


def _range_detect_recheck(path: str | Path) -> list[int] | None:
    """连成一个长串的乱码用检测分块恢复：数字间隔被检测器切成多 token 后再拼接。"""
    try:
        from PIL import Image
        import numpy as np
        im = Image.open(path).convert("RGB")
        sx, sy = im.width / 3206.0, im.height / 1840.0
        for scale in (2, 1):
            box = tuple(int(v) for v in (2480 * sx, 235 * sy, 3090 * sx, 340 * sy))
            crop = im.crop(box)
            crop = crop.resize((crop.width * scale, crop.height * scale), Image.Resampling.LANCZOS)
            res, _ = engine()(np.array(crop), use_det=True, use_cls=False)
            if not res:
                continue
            raw = "".join(str(x[1]) for x in res)
            txt = normalize(raw).replace("—", "-").replace("–", "-")
            for m in re.finditer(r"(\d{1,3}(?:,\d{3})+|\d{4,7})-(\d{1,3}(?:,\d{3})+|\d{4,7})", txt):
                lo, hi = int(m.group(1).replace(",", "")), int(m.group(2).replace(",", ""))
                if 0 < lo <= hi:
                    return [lo, hi]
    except Exception:
        return None
    return None


def _range_is_question_marks(text: str) -> bool:
    txt = normalize(text).replace("？", "?")
    return bool(re.search(r"\?{3,}", txt)) and not re.search(r"\d", txt)


def _range_unknown(items: list[dict[str, Any]]) -> bool:
    """只有游戏确实显示“？！”占位符才算未知区间，OCR丢失数字绝不自动归类。"""
    return any(it["box"][0] > 2100 and it["cy"] < 380 and _range_is_question_marks(it.get("text", ""))
               for it in items)


def _range_unknown_recheck(path: str | Path) -> bool:
    try:
        from PIL import Image
        import numpy as np
        im = Image.open(path).convert("RGB")
        sx, sy = im.width / 3206.0, im.height / 1840.0
        box = tuple(int(v) for v in (2460 * sx, 225 * sy, 3080 * sx, 350 * sy))
        res, _ = engine()(np.asarray(im.crop(box)), use_det=False, use_cls=False)
        txt = "".join(str(x[0]) for x in (res or []))
        # 实测局部rec-only可读成“价值？？？”；必须确实有问号占位且无数字。
        return _range_is_question_marks(txt) and "价值" in txt
    except Exception:
        return False


INFO_TITLES = ["同品质抽样辨识", "同形抽样辨识", "同形数量盘点", "重点辨识", "独立鉴定",
               "广度观察", "分类询价", "同形询价", "随机辨色"]


BOARD_ROI = (1930, 340, 3190, 1480)   # 3206×1840窗口内的右侧3×3格牌面
CELL_SIZE = 162.7                      # 实测红色3×3内部连通域488×489像素


def _scroll_position(arr):
    """历史原图滑道 y=367..1526。只认连续的浅棕滑块，无法定位则返回未知。"""
    import numpy as np
    if arr.shape[:2] != (1840, 3206):
        return None
    strip = arr[367:1527, 3143:3147, :3].mean(axis=1)
    red, green, blue = strip.T
    y = np.flatnonzero((red > 175) & (red < 225) & (red > green) & (green > blue))
    if len(y) < 90 or y[-1] - y[0] + 1 > len(y) + 4:
        return None
    height = int(y[-1] - y[0] + 1)
    return {'top': int(y[0]), 'height': height, 'at_top': bool(y[0] < 5),
            'at_bottom': bool(y[-1] >= 1155), 'offset': round(int(y[0]) * 1168 / height)}


def _board_blank(arr):
    """选卡弹层以外的空棕格。实拍 RGB 88/64/50，录屏约 90/64/47。"""
    import numpy as np
    if arr.shape[:2] != (1840, 3206):
        return None
    for y in (530, 445, 615, 700, 785, 870, 955):
        for x in (2368, 2538, 2708, 2878, 2198, 2028, 3048):
            patch = arr[y-26:y+27, x-26:x+27, :3].astype(np.int16)
            if np.max(np.abs(patch - [89,64,49])) <= 4:
                return [x,y]
    return None


def analyze_board(path: str | Path) -> dict[str, Any]:
    """从牌面像素读取可见红色轮廓的大小；纯OCR看不到这块视觉信息。

    返回的格数是内部填充块宽高/单格大小取整，属于图像估计；日志用视觉字段作证据，
    最终价值仍由策略按品质/形状/均价规则推断，不把像素直接当价值。
    """
    try:
        import numpy as np, cv2
        from PIL import Image
        arr = np.array(Image.open(path).convert("RGB"))
        h, w = arr.shape[:2]
        sx, sy = w / 3206.0, h / 1840.0
        x0, y0, x1, y1 = BOARD_ROI
        roi = arr[int(y0 * sy):int(y1 * sy), int(x0 * sx):int(x1 * sx)]
        R = roi[:, :, 0].astype(np.int16); G = roi[:, :, 1].astype(np.int16); B = roi[:, :, 2].astype(np.int16)
        # 各品质轮廓内部填充的实测色域；普通棕格/暗底不在这些范围内。
        masks = {
            "红": (R > 65) & (R < 145) & (G < 55) & (B < 55) & ((R - G) > 32),
            # 紫与蓝的旧范围重叠，曾把同一块蓝/紫轮廓同时计两次。以下按实测
            # 填充色互斥分类：紫要 R明显大于G且B>R；蓝则G≈R、B明显大于G。
            "紫": (R >= 40) & (R <= 95) & (G >= 25) & (G <= 52) & (B >= 55) & (B <= 100) & ((R - G) >= 10) & ((B - R) >= 4),
            "蓝": (R >= 28) & (R <= 100) & (G >= 38) & (G <= 98) & (B >= 60) & (B <= 125) & (G >= (R - 2)) & ((B - G) >= 10),
            "绿": (R >= 35) & (R <= 110) & (G >= 65) & (G <= 140) & (B >= 25) & (B <= 90) & ((G - R) >= 12) & ((G - B) >= 20),
            "金": (R >= 58) & (R <= 88) & (G >= 35) & (G <= 53) & (B >= 24) & (B <= 40) & ((R - G) >= 18) & ((G - B) >= 6),
        }
        groups = {}
        for color, color_mask in masks.items():
            n, labels, stats, _ = cv2.connectedComponentsWithStats(color_mask.astype(np.uint8), 8)
            shapes = []
            for i in range(1, n):
                x, y, bw, bh, area = [int(v) for v in stats[i]]
                if area < 5000:
                    continue
                cols = max(1, int(round(bw / (CELL_SIZE * sx))))
                rows = max(1, int(round(bh / (CELL_SIZE * sy))))
                shapes.append({"color": color, "bbox": [x + int(x0 * sx), y + int(y0 * sy), bw, bh],
                               "area_px": area, "cols": cols, "rows": rows, "cells": cols * rows})
            shapes.sort(key=lambda z: z["area_px"], reverse=True)
            groups[color + "色"] = {"count": len(shapes), "cells": sum(s["cells"] for s in shapes), "shapes": shapes}
        red = groups["红色"]
        return {"scroll": _scroll_position(arr), "empty_board_point": _board_blank(arr),
                "red_shapes": red["shapes"], "red_count": red["count"], "red_cells": red["cells"],
                "red_3x3": any(s["cols"] == 3 and s["rows"] == 3 for s in red["shapes"]),
                "color_groups": groups, "color_counts": {k: g["count"] for k, g in groups.items()},
                # 尚无经逐块去重的完整牌面计数，不能伪称精确件数。
                "color_counts_exact": {}, "scan_complete": False, "errors": []}
    except Exception as exc:
        return {"error": f"{type(exc).__name__}: {str(exc)[:160]}", "red_shapes": [], "red_count": 0,
                "red_cells": 0, "red_3x3": False, "color_groups": {}, "color_counts": {},
                "color_counts_exact": {}, "scan_complete": False, "errors": [f"{type(exc).__name__}: {str(exc)[:160]}"]}


def _best_title(part: list[dict[str, Any]]) -> tuple[str | None, float]:
    best, score = None, 0.0
    for it in part:
        t = it["norm"]
        for title in INFO_TITLES:
            if title in t:
                return title, 1.0
            r = SequenceMatcher(None, t, title).ratio()
            if r > score:
                score, best = r, title
    return (best, score) if score >= 0.60 else (None, score)


def _options(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    # 三个选项卡位于下方三列；文字可能分两行，整卡文本一起交给策略/Qwen。
    out = []
    for idx, (xa, xb, px) in enumerate(((0, 1070, 870), (1070, 2135, 1920), (2135, 3300, 3000)), 1):
        part = [it for it in items if xa <= it["cx"] < xb and 1120 <= it["cy"] < 1600 and it["conf"] >= 0.45]
        part.sort(key=lambda z: (z["box"][1], z["box"][0]))
        title, score = _best_title(part)
        # 排除明显不属于卡片的杂字（例如底边的键位数字）。
        texts = [it["text"] for it in part if len(it["norm"]) >= 2]
        out.append({"index": idx, "title": title or "未识别", "title_score": round(score, 2),
                    "text": " ".join(texts), "click_screen": [px, 1467]})
    return out


def _numeric_below(items: list[dict[str, Any]], label: str, xmin: int = 1300) -> int | None:
    labs = [it for it in items if label in it["norm"] and it["box"][0] >= xmin]
    if not labs:
        return None
    lab = min(labs, key=lambda z: z["box"][1])
    cand = []
    for it in items:
        if it["box"][0] < xmin or not (lab["box"][3] - 8 <= it["box"][1] <= lab["box"][3] + 230):
            continue
        n = it["norm"].replace("−", "-").replace("＋", "+")
        if re.fullmatch(r"[+\-]?\d{1,3}(?:,\d{3})+|[+\-]?\d{4,}", n):
            cand.append((abs(it["box"][0] - lab["box"][0]), it["box"][1], int(n.replace(",", ""))))
    return sorted(cand, key=lambda z: z[1])[0][2] if cand else None


def _dividend(items, price, value):
    """结算专用：分红按整数币计，千位分隔偶尔被 OCR 读成点。"""
    labels = [it for it in items if '分红收益' in it['norm'] and it['box'][0] >= 1300]
    if len(labels) != 1:
        return None, None, 'unreadable'
    x,_,_,bottom = labels[0]['box']
    rows = [it for it in items if abs(it['box'][0]-x) <= 420 and bottom-8 <= it['box'][1] <= bottom+180
            and it['conf'] >= .75 and re.search(r'[0-9]',it['norm'])]
    text = rows[0]['norm'].replace('＋','+') if len(rows)==1 else None
    if text and re.fullmatch(r'\+?(?:[0-9]{1,10}|[0-9]{1,3}(?:[,.][0-9]{3}){1,3})',text):
        amount = int(text.lstrip('+').replace(',','').replace('.',''))
        if amount or price <= value:
            return amount,text,'ocr_grouped' if '.' in text else 'ocr'
    if price <= value:
        return 0,text,'no_loss'
    return None,text,'unreadable'


def _exact_panel_value(text: str) -> int | None:
    # 只能去掉末尾单个输入光标；不能从错位、混入其他字符的数字中猜价。
    match = re.fullmatch(r'([0-9]{1,9}|[0-9]{1,3}(?:,[0-9]{3}){1,2})[<＜︿‹〈《|｜]?', normalize(text))
    return int(match[1].replace(',', '')) if match else None


def _panel_short_bounds(text: str) -> tuple[int, int] | None:
    """下行万制是截断显示。101万对应 [1010000,1020000)，不能反推个位。"""
    m = re.fullmatch(r'([0-9]{1,5})(?:\.([0-9]{1,4}))?万', normalize(text))
    if not m:
        return None
    fraction = m[2] or ''
    step = 10 ** (4 - len(fraction))
    low = int(m[1])*10000 + int(fraction or 0)*step
    return low, low + step


def _panel_recheck(path: Path, upper: bool) -> str:
    """只复读当前截图的金额区，既不使用计划出价填空，也不操作窗口。"""
    from PIL import Image
    import numpy as np
    try:
        with Image.open(path) as image:
            if image.size != (3206,1840):
                return ''
            box = (1110,420,2090,543) if upper else (1270,548,1936,645)
            arr = np.asarray(image.crop(box).convert('RGB'))
        rg = (100,137) if upper else (115,155)
        ink = np.nonzero((arr[:,:,0] < rg[0]) & (arr[:,:,1] < rg[1]))[1]
        if len(ink) < 20:
            return ''
        margin = 10 if upper else 12
        crop = arr[:,max(0,int(ink.min())-margin):int(ink.max())+margin+1]
        lines, _ = engine()(crop, use_det=False, use_cls=False)
        if lines and len(lines) == 1 and float(lines[0][1]) >= .88:
            return normalize(str(lines[0][0]))
    except (OSError, ValueError, IndexError, TypeError):
        pass
    return ''


def _panel_fields(upper, lower, path=None):
    top = [it['norm'] for it in upper if it['conf'] >= .88]
    short = [it['norm'] for it in lower if it['conf'] >= .88 and _panel_short_bounds(it['norm'])]
    amount = _exact_panel_value(top[0]) if len(top) == 1 else None
    empty = any('可输入范围' in it['norm'] for it in lower)
    source = 'upper'
    if amount is None and not upper and empty and not short:
        amount, source = 0, 'empty_hint'
    elif amount is None and path is not None and not empty and len(top) <= 1:
        amount = _exact_panel_value(_panel_recheck(path, True))
        source = 'upper_crop'
    if not short and path is not None and amount and not empty:
        extra = _panel_recheck(path, False)
        if _panel_short_bounds(extra):
            short.append(extra)
    intervals = [_panel_short_bounds(t) for t in short]
    conflict = bool((amount and empty) or (empty and short) or len(top) > 1 or
                    (amount is not None and any(not a <= amount < b for a,b in intervals)))
    if conflict:
        amount, source = None, 'conflict'
    elif amount is None or (source == 'upper_crop' and not short):
        amount = None
        source = 'short_only' if short else 'unreadable'
    elif short:
        source += '+short'
    return {'screen':'bid_panel','panel_amount':amount,'panel_short':short,
            'panel_upper':top,'panel_check':source}


def _round_intro(path: Path) -> bool:
    """回合说明：底层整桌变暗，中间亮卡两侧有青色竖边。无需读到说明正文。"""
    from PIL import Image
    import numpy as np
    try:
        with Image.open(path) as image:
            if image.size != (3206,1840):
                return False
            def patch(box):
                return np.asarray(image.crop(box).convert('RGB'),dtype=np.int16)
            if patch((150,320,690,1250)).mean() > 95 or patch((2430,80,3130,200)).mean() > 65:
                return False
            if patch((1000,770,2200,1060)).mean() < 165:
                return False
            for x in (770,2360):
                edge=patch((x,775,x+50,1070))
                teal=(edge[:,:,1]-edge[:,:,0]>45) & (edge[:,:,1]>90) & (edge[:,:,2]>80)
                if teal.mean()<.12:
                    return False
            return True
    except (OSError,ValueError):
        return False


def _table_overlay(items: list[dict[str, Any]], path: Path | None = None) -> dict[str, Any]:
    """区分收起的选卡、数字键盘与真正的可报价画面。只读本窗口内相应区域。"""
    def region(x0, y0, x1, y1):
        return [it for it in items if x0 <= it['cx'] <= x1 and y0 <= it['cy'] <= y1 and it['conf'] >= .65]

    controls = ''.join(it['norm'] for it in region(1850, 1050, 2350, 1490))
    confirm = any(it['norm'] == '出价' for it in region(1300, 1510, 1880, 1740))
    if confirm and ('上次出价' in controls or '清空' in controls):
        return _panel_fields(region(1110,395,2090,544), region(1100,545,2100,655), path)
    if path and any('竞拍时刻' in it['norm'] for it in items) and _round_intro(path):
        return {'screen':'round_intro'}
    if any('确定' in it['norm'] for it in region(1250, 1510, 1970, 1770)):
        return {'screen': 'choice', 'options': _options(items)}
    # 录屏 03:26、04:00：底部的“请选择个人情报”和“个人情报”同时存在。
    prompt = any('请选择个人情报' in it['norm'] for it in region(1030,1350,1860,1550))
    button = next((it for it in region(1100,1550,1850,1710) if it['norm'] == '个人情报'), None)
    if prompt:
        if button:
            return {'screen': 'preview', 'info_button': [round(button['cx']), round(button['cy'])]}
        return {'screen': 'unknown'}
    return {}


def parse_state(path: str | Path, items: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    path = Path(path)
    items = items if items is not None else recognize(path)
    joined = "".join(it["norm"] for it in items)
    state: dict[str, Any] = {
        "image": str(path), "ts": time.time(), "screen": "unknown", "timer": None,
        "funds": None, "funds_text": None, "round": None, "range": None, "options": [],
        "ocr": [{"text": it["text"], "box": it["box"], "conf": it["conf"]} for it in items],
    }
    state["timer"] = _timer(items)
    state["funds"], state["funds_text"] = _top_funds(items)
    state.update(notice_fields(path,items))
    menu=partner_menu(path,items)
    if menu:
        state.update(menu)
        return state
    give_up = _pass_dialog(items)
    if give_up:
        state.update(screen='pass_dialog',pass_confirm=give_up)
        return state
    overlay = _table_overlay(items, path)
    if overlay.get('screen') == 'round_intro':
        state.update(overlay,round=_round(items))
        return state
    if overlay.get('screen') == 'bid_panel':
        state.update(overlay)
        return state
    if "竞拍结束" in joined:
        if any(k in joined for k in ("跳过动画", "分红收益")) or ("藏品价值" in joined and "成交价格" in joined):
            # 成交横幅淡入时也可能被 OCR 抓到“跳过动画/藏品价值”的淡字；
            # 只有最终结算面板的关键数字字段真正可读，才算 settlement。
            price = _numeric_below(items, "成交价格")
            value = _numeric_below(items, "藏品价值")
            # 赢家盈利时我方分红为0，最终界面的单个“0”可能OCR漏读；
            # 只要成交价格与藏品价值两笔金额都已读出，就可确认是最终结算。
            complete = price is not None and value is not None and "退出" in joined
            state["screen"] = "settlement" if complete else "banner"
            if not complete:
                state["banner_price"] = price
                return state
            dividend, raw_dividend, dividend_source = _dividend(items,price,value)
            winner = None
            for it in items:
                if 240 <= it["box"][1] <= 410 and it["box"][0] >= 1500 and len(it["norm"]) >= 3 \
                        and not any(k in it["norm"] for k in ("成交价", "藏品价", "收益", "结算", "跳过", "搭档")):
                    if it["conf"] >= 0.5:
                        winner = it["text"]
                        break
            state["result"] = {"winner": winner, "price": price, "value": value, "profit": None,
                               "dividend": dividend, 'dividend_raw':raw_dividend,
                               'dividend_source':dividend_source}
            if price is not None and value is not None:
                # 截图上的负号 OCR 容易漏掉；成交者收益按实际-成交价计算。
                state["result"]["profit"] = value - price
        else:
            state["screen"] = "banner"
            state["banner_price"] = _numeric_below(items, "成交价格", xmin=1200)
    elif "开始匹配" in joined or ("一槌定暴富" in joined and "总资金" in joined):
        state["screen"] = "hall"
        state.update(lobby_fields(items))
        state['partner_switch']=switch_icon(path)
        state['matching']=bool('匹配中' in joined or _button(items,'取消',2800,1700))
        if state['hall_balance'] is not None:
            state['funds'] = state['hall_balance']
    elif "竞拍时刻" in joined:
        state['table_partner'] = table_partner(items)
        state['round'] = None if state.get('notice_present') else _round(items)
        full_range = _range(items)
        local_range = _range_recheck(path)
        if not local_range and not full_range and not _range_unknown(items):
            local_range = _range_contrast(path)
            if local_range:
                state['range_source']='contrast_consensus'
        if local_range is None:
            local_range = _range_detect_recheck(path)
        state["range"] = local_range or full_range
        if local_range and full_range != local_range:
            state["range_correction"] = {"full_ocr": full_range, "local_recheck": local_range}
        if state["range"] is None:
            open_lo = _open_lower(items)
            if open_lo is None:
                open_lo = _open_lower_recheck(path)
            if open_lo is not None:
                # 游戏可能只显示“L+”，即无上界。这里仅供策略计算的保守内部上限，
                # 必须显式标记 range_open，绝不宣称是游戏显示上界。
                surrogate_hi = open_lo + max(749_500, open_lo * 3)
                state["range"] = [open_lo, surrogate_hi]
                state["range_open"] = True
                state["range_lower"] = open_lo
                state["range_internal_upper"] = surrogate_hi
        if state["range"] is None and _range_unknown(items) and _range_unknown_recheck(path):
            # 仅当整屏读到问号占位，且局部重识别再次确认，才标记为游戏明示的未知区间。
            # 普通OCR漏读/乱码仍是range_absent，不能走这条通道。
            state["range_unknown"] = True
        elif state['range'] is None:
            state['range_source']='unreadable'
        state.update(overlay or {'screen': 'bidding'})
        if state['screen']=='bidding' and not state.get('notice_present'):
            state['personal_ready']=any(it['norm']=='个人情报' and 1250<=it['cx']<=1600 and 380<=it['cy']<=525
                                        and it['conf']>=.89 for it in items) and any(
                                            1220<=it['cx']<=1850 and 485<=it['cy']<=650 and it['conf']>=.80
                                            and re.search('藏品|揭示|均价|竞拍币|品质|轮廓',it['norm']) for it in items)
            if _button(items,'出价',2870,1648):
                state['pass_button']=_button(items,'放弃',2244,1648)
            state['pass_zero']=_pass_zero(path,items)
    if state["screen"] in ("choice", "bidding", "preview") and not state.get('range_unknown'):
        state["visual"] = analyze_board(path)
    return state


def state_text(state: dict[str, Any], max_ocr_chars: int = 4000) -> str:
    """给Qwen/日志的紧凑中文摘要；丢弃坐标但保留全部可见文字。"""
    lines = [f"界面={state.get('screen')} 轮次={state.get('round')} 倒计时秒={state.get('timer')} 资金={state.get('funds')} "
             f"已揭示价值区间={state.get('range')}"]
    if state.get("screen") == "choice":
        for o in state.get("options", []):
            lines.append(f"选项卡{o['index']}（标题识别={o['title']}）：{o['text']}")
    if state.get("screen") == "settlement":
        lines.append("结算=" + str(state.get("result")))
    if state.get("visual"):
        v = state["visual"]
        lines.append(f"牌面视觉：可见红块{v.get('red_count', 0)}个，红格估计共{v.get('red_cells', 0)}格，"
                     f"红3×3={v.get('red_3x3', False)}；明细={v.get('red_shapes', [])}")
    lines.append("屏幕文字：" + " / ".join(it["text"] for it in state.get("ocr", [])))
    return "\n".join(lines)[:max_ocr_chars]
