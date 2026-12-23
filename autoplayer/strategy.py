# -*- coding: utf-8 -*-
"""纯离线策略：同局情报保存在调用方 memory，0 表示建议放弃本轮。"""
from __future__ import annotations
import re
import unicodedata
from copy import deepcopy
from dataclasses import dataclass, asdict
from functools import lru_cache
from typing import Any

STRATEGY_VERSION = 'A4.5.4'
ENTRY_FEES = {'跳蚤市场': 5_000, '安禾信拍': 10_000, '奇珍之夜': 20_000}
VENUE_CAPS = {'跳蚤市场': 1_000_000, '安禾信拍': 3_000_000, '奇珍之夜': 6_000_000}


@dataclass
class StrategyParams:
    # 只在已揭示区间的一部分下注，避免机械上限虚高。
    uncertainty_weight: float = 0.12
    # 轮次从低到高逐步提高对同一估值的承担度；第5轮才用完整估值。
    round_growth: tuple[float, float, float, float, float] = (0.72, 0.80, 0.88, 0.94, 1.0)
    # 首轮最低探价（元）；资金/硬上限不足时自动降低。
    entry_probe: int = 100_000
    # 兼容旧配置。即使传 False 也不放宽原有 U 硬帽。
    never_exceed_displayed_upper: bool = True
    # 可选额外硬帽，0=不启用。用于真机试跑保险。
    absolute_cap: int = 0
    target_profit: int = 10_000  # 从入场前计算，全局只扣一次费用
    strict_floor: bool = False   # 仅按已揭示下限限价，不承担未知价差
    spread_limit: int = 749_500  # 15 局实值中位数，仅限制参与估值的区间宽度
    red_evidence: bool = True  # 关闭即可回退 A2.1 之前的选卡和报价
    red_adjust_limit: int = 240_000  # 只限制相对原始估值的修正额，不是固定加价
    group_evidence: bool = True   # False 回到 A2.1 估值，场地费用修正始终保留
    group_adjust_limit: int = 120_000  # 相对原始估值的增量上限，与红组修正不相加
    red_mean_floor: bool = True  # 关闭退回 A3.0；不影响奇珍入场费
    confirmed_loss_budget: int = 0  # 含费，0=不启用；仅奇珍高确证红组，最高 50,000
    board_first: bool = False  # 由奇珍进取预设显式打开，关闭恢复 A3.3
    large_red_mode: bool = False  # 只允许奇珍进取预设显式启用
    ordinary_cap: int = 2_500_000
    large_red_cap: int = 4_500_000
    large_red_loss_budget: int = 0  # 含费；0 继承普通预算，须显式配置才扩大
    partner: str = '瑟莉姆'
    partner_rules: bool = True  # False 恢复 A4.1 选卡及估值分支
    intel_first: bool = True  # 关闭时不启用中栏专项提帽及图鉴增强
    auto_mode: bool = False  # 每局独立，从保守起步；显式固定参数留给离线基线对照


@dataclass
class BidDecision:
    amount: int
    low: int | None
    high: int | None
    estimate: int
    cap: int
    reason: str


INFO_PRIORITY = {
    "重点辨识": 100.0,
    "分类询价": 95.0,
    "同形询价": 93.0,
    "同品质抽样辨识": 88.0,
    "独立鉴定": 84.0,
    "同形抽样辨识": 78.0,
    "广度观察": 72.0,
    "同形数量盘点": 65.0,
    "随机辨色": 50.0,
}


_QUALITY = '绿蓝紫金红'
_GROUP = r'([绿蓝紫金红]色|[123]×[123])'
_TRIO = re.compile(r'紫色?[、,和]?金色?[、,和]?红色?(?:藏品)?的?(?:合计|总计|共有|共计|共)(?:件数)?:?(\d{1,2})(?!\d)件?')


def _partner(state, params):
    if not params.partner_rules:
        return '旧版'
    name = state.get('partner') or params.partner
    return name if name in ('瑟莉姆', '游云', '松雀', '灯', '科拉莉') else '未知'


def _text(value: str) -> str:
    value = unicodedata.normalize('NFKC', value or '')
    return re.sub(r'\s+', '', value).translate(str.maketrans('xX*', '×××'))


def _intel(state: dict[str, Any], min_conf: float = 0.65, *, require_conf: bool = False) -> str:
    """vision.py 的原图坐标。排除昵称、历史出价和仍未选择的卡片。"""
    bottom = 1120 if state.get('screen') == 'choice' or state.get('options') else 1560
    parts = []
    for item in state.get('ocr') or []:
        if item.get('conf', 0 if require_conf else 1) < min_conf:
            continue
        if item.get('box'):
            x, y, r, b = item['box']
            if not (980 <= (x+r)/2 < 1900 and 300 <= (y+b)/2 < bottom):
                continue
        parts.append(_text(item.get('text', '')))
    # 仅纠正已知的特定 OCR 误识别；不把普通文本中的“全”替换成金。
    text = ''.join(parts).replace('是高品质:全色', '最高品质:金色')
    # 游戏均价单位为整币。只有币名闭合、分组完整且图鉴存在可行件数时才纠正点号。
    def grouped_mean(match):
        group, token = match.groups()
        if '.' not in token:
            return match[0]
        avg = int(token.replace('.', '').replace(',', ''))
        if not any(_compatible_total(group, avg, n)[0] for n in range(1, 41)):
            return match[0]
        return group+'藏品均价:'+token.replace('.',',')+'竞拍币'
    if '.' in text and '均价' in text:
        text = re.sub(_GROUP+r'藏品均价:?([1-9]\d{0,2}(?:[.,]\d{3}){1,2})竞拍币',grouped_mean,text)
    if state.get('preview_ocr'):
        text += '；' + _intel({'ocr':state['preview_ocr']}, min_conf, require_conf=require_conf)
    # 先隔离三色合计，避免末尾“红色藏品共N件”被当成单色数。
    return _TRIO.sub(r'三色合计:\1件', text)


def _cells(text: str) -> int | None:
    hit = re.search(r'藏品共占[:]?([1-9]\d{0,2})格', text)
    return int(hit[1]) if hit else None


def mode_trigger(state: dict[str, Any], partner: str) -> str:
    """只用当前能核对的中栏情报和红框；不能用卡片说明、报价或对手昵称。"""
    text = _intel(state, .90, require_conf=True)
    top = re.search(r'最高品质:?([绿蓝紫金红])色',text)
    if not state.get('range_unknown') and (not top or top[1]=='红'):
        for field in ('visual','preview_visual'):
            visual = state.get(field) or {}
            if visual.get('red_3x3') is True and not visual.get('error') and not visual.get('errors'):
                return '可见红色3×3'
    cells = {int(n) for n in re.findall(r'藏品共占:?([1-9]\d{0,2})格',text)}
    if len(cells)==1 and next(iter(cells)) >= 130:
        return f'占格{next(iter(cells))}≥130'
    counts = {int(n) for n in re.findall(r'三色合计:(\d+)件',text)}
    if (partner=='游云' and len(counts)==1 and next(iter(counts)) > 30
            and (not top or top[1] in '紫金红') and (not cells or min(cells)>=next(iter(counts)))):
        return f'紫金红合计{next(iter(counts))}>30'
    return ''


def _red_hint(visual: Any) -> str:
    """只用识别器的牌面结果决定选卡，不推断全场红品件数或价值。"""
    if not isinstance(visual, dict) or visual.get('error'):
        return ''
    if visual.get('red_3x3') is True:
        return '红色3×3'
    for key in ('red_cells', 'red_count'):
        value = visual.get(key)
        if type(value) is int and value > 0:
            return '红色轮廓'
    return ''


def _score(title: str, desc: str, intel: str, red_hint: str = '',
           red_evidence: bool = False) -> tuple[float, str]:
    base = INFO_PRIORITY[title]
    kind = re.search(_GROUP, desc)
    if title == '重点辨识' and (_cells(intel) or 0) >= 80:
        return base + 6, '大盘优先补充多个轮廓及品质'
    if not kind:
        return base, '按可揭示的信息量排序'
    group = kind[1]
    top = re.search(r'最高品质:?([绿蓝紫金红])色', intel)
    if top and group.endswith('色') and _QUALITY.index(group[0]) > _QUALITY.index(top[1]):
        return 0, f'最高品质{top[1]}，排除{group}'
    cells = _cells(intel)
    if cells and '×' in group and int(group[0]) * int(group[2]) > cells:
        return 0, '形状面积超过全场格数'
    # “已揭示2件”不等于“共2件”；只有后者能与均价配对。
    count = re.search(group + r'藏品(?:共计|共有|共|总数|数量):?(\d{1,3})件?', intel)
    avg = re.search(group + r'藏品均价:?([\d,]+)', intel)
    all_seen = re.search(r'(?:所有|全部)' + group + r'藏品的?(轮廓|品质)', intel)
    if (count and int(count[1]) == 0) or (avg and avg[1] == '0'):
        return 0, f'{group}无有效样本'
    if title in ('分类询价', '同形询价'):
        if avg:
            return 5, f'{group}均价已有'
        if red_hint and title == '分类询价' and group == '红色' and '均价' in desc:
            return 140, f'牌面可见{red_hint}，优先查红色均价；可见数量不等于总数'
        if count:
            return 130, f'{group}共{count[1]}件，均价可锁组总额'
        if all_seen:
            return 115, f'{group}已全量揭示，可配合盘点'
        if top and group == top[1] + '色' and top[1] in '金红':
            return 109, f'已确认存在最高品质{group}，询价可约束最贵件'
    if title == '同形数量盘点':
        if count:
            return 5, f'{group}总数已有'
        if avg:
            return 130, f'{group}已有均价，补件数可锁组总额'
    if all_seen and ((title == '同品质抽样辨识' and all_seen[1] == '轮廓') or
                      (title == '同形抽样辨识' and all_seen[1] == '品质')):
        return 5, f'{group}已揭示全部{all_seen[1]}'
    if red_evidence and red_hint and group == '红色' and avg and title == '同品质抽样辨识':
        if count and int(count[1]) == 1:
            return 5, '唯一红品已可见且均价已知'
        return 120, '已有红均价，优先补红色轮廓而非无件数的同形均价'
    return base, f'{group}按可揭示的信息量排序'


def choose_info(state: dict[str, Any], params: StrategyParams | None = None) -> dict[str, Any]:
    params = params or StrategyParams()
    partner = _partner(state, params)
    intel = _intel(state)
    if params.board_first:
        intel += _remembered_intel(state, partner)
    red_hint = _red_hint(state.get('visual'))
    boxes = _catalog_evidence(state) if params.intel_first else {}
    # 首轮卡片可能盖住下半屏。仅作选卡提示，绝不能凭区间推断存在红品来加价。
    if (partner in ('瑟莉姆', '旧版') and params.red_evidence and not red_hint and state.get('round') == 1
            and state.get('range') in ([640_000, 5_760_000], (640_000, 5_760_000))
            and '最贵藏品' in intel):
        red_hint = '疑似红3×3价区间（仅选卡）'
    scored = []
    for option in state.get('options') or []:
        idx, title = option.get('index'), option.get('title')
        if type(idx) is not int or idx not in (1, 2, 3) or title not in INFO_PRIORITY:
            continue
        score, note = _score(title, _text(option.get('text', '')), intel, red_hint, params.red_evidence)
        if params.board_first and title == '分类询价' and 40 < score < 130:
            match = re.search(r'([绿蓝紫金红]色)藏品均价', _text(option.get('text', '')))
            if match and re.search(r'已(?:完整)?揭示[1-9]\d*件' + match[1], intel):
                score, note = 125, f'{match[1]}已有件数下界，补均价'
        desc = _text(option.get('text', ''))
        target = re.search(_GROUP, desc)
        if target and 5 < score < 125 and title in ('分类询价','同形询价'):
            g = target[1]
            matching = [b for b in boxes.values() if g in (b['color'], b['shape'])]
            if matching:
                score = 121 + min(3, len(matching))
                note = f'预览已见{len(matching)}个{g}完整框，询价缩小图鉴候选'
        if params.partner_rules and score > 5:
            full_red = re.search(r'(所有|全部)红色(?:藏品)?的?轮[廓廊]', intel)
            red_known = red_hint == '红色3×3' or re.search(r'最高品质:?红色', intel)
            if title == '同品质抽样辨识' and '红色' in desc and full_red:
                score, note = 5, '红色轮廓已全揭示'
            elif (params.red_evidence and title == '同品质抽样辨识' and '红色' in desc and red_known
                  and not re.search(r'红色藏品(?:共|共有|共计)1件', intel)):
                score, note = 132, '已见红3×3或最高红，优先补红品轮廓'
            elif (partner == '游云' and '三色合计:' in intel and title == '分类询价'
                  and re.search('[紫金红]色', desc) and score < 120):
                score, note = 119, '游云三色合计，优先缩小分色组合'
            elif partner == '松雀' and title == '分类询价' and score < 110:
                score, note = 110, '松雀轮廓样本配合分类询价'
            elif partner in ('灯', '科拉莉') and title == '重点辨识':
                score, note = 110, f'{partner}优先扩大轮廓和品质样本'
        scored.append((score, -idx, title, note))
    if not scored:
        return {'index': None, 'reason': '没有可识别的选项卡'}
    score, neg_idx, title, note = max(scored)
    return {'index': -neg_idx, 'title': title, 'score': score,
            'reason': f'{partner}/{title}：{note}；' + '；'.join(f'{-i}号{s:g}分({n})' for s, i, _, n in scored)}


def _integer(value: Any, name: str) -> int:
    if type(value) is int or (isinstance(value, str) and re.fullmatch(r'[0-9]{1,12}', value)):
        return int(value)
    raise ValueError(f'{name}缺失或不是整数')


# 单文件打包不依赖外部图鉴。单位百币，列依次绿蓝紫金红；回归逐项对照 catalog.json。
_PRICES = {
    '1×1': ((50,), (125,), (350,), (800,1200), (1000,1800,3600)),
    '1×2': ((61,69), (148,187), (468,), (1105,1586), (2340,3250)),
    '1×3': ((84,), (172,216), (504,656), (1216,1880), (3360,4544)),
    '2×1': ((57,75), (138,177), (442,), (975,1534), (2470,3380)),
    '2×2': ((100,), (220,280), (600,800), (1600,2400), (1400,2800,4200)),
    '2×3': ((134,), (280,354), (800,1060), (2160,2650,3080), (5330,7150)),
    '3×1': ((76,), (180,232), (456,624), (1344,1960), (3040,4416)),
    '3×2': ((126,), (292,374), (760,1020), (2000,2550,3160), (5070,7410)),
    '3×3': ((), (400,), (960,1120,1280), (2560,3200,3840), (6400,8960,19200,57600)),
}
_RED_LARGE = tuple(x*100 for x in _PRICES['3×3'][-1])
_RED_PRICES = frozenset(x*100 for row in _PRICES.values() for x in row[-1])


def _red_floor(state: dict[str, Any], memory: dict[str, Any], rnd: int, funds: int,
               allow_single_exact: bool = False) -> int:
    """同局连续轮的高置信情报。均价须在不同轮的可见栏中重复读到，冲突即禁用。"""
    key = '_astra_a21'
    book = memory.get(key) or {}
    if (rnd == 1 or book.get('funds') != funds or book.get('venue') != state.get('venue')
            or book.get('round') not in (rnd - 1, rnd)):
        book = {'funds': funds, 'venue': state.get('venue'), 'avg_rounds': [], 'cells_rounds': []}
    memory[key] = book
    book['round'] = rnd
    intel = _intel(state, min_conf=0.90)
    if re.search(r'最高品质:?[绿蓝紫金]色', intel):
        book['conflict'] = True
    # OCR 常将 617,000 拆成“617,00”和“0竞拍币”。只接收合并后格式完整的值。
    patterns = {
        'avg': r'红色藏品均价:?(\d{1,3}(?:,\d{3})+|\d{6,7}|0)(?![\d,])',
        'count': r'红色藏品(?:共计|共有|共|总数|数量):?(\d{1,3})件',
        'cells': r'藏品共占:?([1-9]\d{0,2})格',
    }
    for field, pattern in patterns.items():
        for hit in re.finditer(pattern, intel):
            value = int(hit[1].replace(',', ''))
            if field in book and book[field] != value:
                book['conflict'] = True
            book[field] = value
            if field in ('avg', 'cells') and rnd not in book[field + '_rounds']:
                book[field + '_rounds'].append(rnd)
    # 只有同一帧的高置信情报里同时出现均价和确切件数，才把二者记为配对证据；
    # 不允许用前一轮均价配后一轮件数来冒充单次强确证。
    if allow_single_exact and book.get('count') in (1, 2) and book.get('avg', 0) > 0:
        same_avg = re.search(patterns['avg'], intel)
        same_count = re.search(patterns['count'], intel)
        if same_avg and same_count and int(same_avg.group(1).replace(',', '')) == book['avg'] and int(same_count.group(1)) == book['count']:
            book['exact_pair'] = {'avg': book['avg'], 'count': book['count'], 'round': rnd}
    visual = state.get('visual') or {}
    # 单轮同时高置信读到“确切件数1/2 + 清晰均价”，且总价由图鉴合法组合
    # 验证（如下方 n*avg 与红品价表相容），即可作为确切红组下界，无需再等
    # 下一轮重复读取；跨轮均价则继续用于覆盖件数未知的情形。
    pair = book.get('exact_pair') or {}
    single_exact = (allow_single_exact and pair.get('count') in (1, 2) and pair.get('avg', 0) > 0
                    and pair.get('avg') == book.get('avg') and pair.get('count') == book.get('count'))
    if (book.get('conflict') or (len(book['avg_rounds']) < 2 and not single_exact) or not _red_hint(visual)
            or visual.get('errors') or visual.get('red_3x3') is not True):
        return 0
    n = book.get('count')
    if n not in (1, 2) or (visual.get('red_count') or 0) > n:
        return 0
    total = n * book['avg']
    others = {0} if n == 1 else _RED_PRICES
    if not any(total - big in others for big in _RED_LARGE):
        return 0
    # 每件红品最多 9 格，余下必为非红品。只取可能的最少剩余格，避免重复计价。
    cells = book.get('cells', 0)
    if cells and cells < 9 + n - 1:
        return 0
    remaining = max(0, cells - 9*n) if len(book['cells_rounds']) >= 2 and cells <= 150 else 0
    return total + remaining * 2_100


def _verified_red_min(state: dict[str, Any], red: dict[str, Any], low: int, high: int,
                      allow_single_mean: bool = False) -> int:
    """无总件数时只取一份均价；不假定红品数为一，也不猜 L 中红品占多少。"""
    visual = state.get('visual') or {}
    mu = red.get('avg', 0)
    if (red.get('count') == 0 or red.get('conflict')
            or (len(red['avg_rounds']) < 2 and not allow_single_mean)
            or state.get('range_open') or visual.get('red_3x3') is not True
            or visual.get('error') or visual.get('errors') or red.get('cells', 9) < 9
            or low < min(_RED_LARGE) or not min(_RED_LARGE) <= mu <= min(high, max(_RED_LARGE))):
        return 0
    # 红组至少 1 件，红组总额 ≥ μ；可见 3×3 不代表它的单价就是 μ。
    return max(low, mu)


@lru_cache(maxsize=320)
def _reachable(group: str, n: int) -> int:
    """第 k 位表示 n 件同组藏品能否合计 k 百币。三色合计最多校验 40 件。"""
    if n == 0:
        return 1
    if group in _PRICES:
        groups = _PRICES[group]
    else:
        groups = [row[_QUALITY.index(group[0])] for row in _PRICES.values()]
    prior = _reachable(group, n-1)
    sums = 0
    for prices in groups:
        for price in prices:
            sums |= prior << price
    return sums


def _compatible_total(group: str, avg: int, count: int | None, minimum: int = 1) -> tuple[int, int]:
    """有确切件数则验算；否则仅求最小相容金额，不把可能件数当成实际件数。"""
    if not 5000 <= avg <= 5760000:
        return 0, 0
    for n in range(max(1, minimum), 41 if count is not None else 13):
        if count is not None and count != n:
            continue
        # 总价为百币整数倍，均价允许不到 1 币的显示误差。
        units = (avg*n + 50) // 100
        if abs(units*100 - avg*n) < n and (_reachable(group, n) >> units) & 1:
            return n, units*100
    return 0, 0


def _group_floor(state: dict[str, Any], memory: dict[str, Any], rnd: int, funds: int,
                 allow_red: bool) -> tuple[int, str]:
    """计算两种互斥分区的下界。品质和形状可能指向同一物件，只能取大。"""
    key = '_astra_a30'
    book = memory.get(key, {})
    identity = (state.get('venue'), funds)
    if rnd == 1 or book.get('id') != identity or book.get('round') not in (rnd-1, rnd):
        book = {'id': identity, 'groups': {}}
    memory[key] = book
    book['round'] = rnd
    intel = _intel(state, min_conf=.93)
    groups = book['groups']
    for kind, suffix in (
        ('avg', r'均价:?(\d{1,3}(?:,\d{3})+|\d{4,7}|0)(?![\d,])'),
        ('count', r'(?:共计|共有|共|总数|数量):?(\d{1,3})件'),
    ):
        for hit in re.finditer(_GROUP + '藏品' + suffix, intel):
            g, val = hit[1], int(hit[2].replace(',', ''))
            record = groups.setdefault(g, {'seen': []})
            if record.setdefault(kind, val) != val:
                book['conflict'] = True
            if kind == 'avg' and rnd not in record['seen']:
                record['seen'].append(rnd)
    for top in re.findall(r'最高品质:?([绿蓝紫金红])色', intel):
        if book.setdefault('top', top) != top:
            book['conflict'] = True
    if book.get('conflict'):
        return 0, '跨轮冲突'
    if state.get('range_open'):
        return 0, '开放区间不加价'
    axes = {'品质': [], '形状': []}
    for g, rec in groups.items():
        count, avg = rec.get('count'), rec.get('avg')
        if g == '红色' and not allow_red:
            continue
        if g.endswith('色') and _QUALITY.index(g[0]) > _QUALITY.index(book.get('top', '红')):
            if count or avg:
                return 0, '品质冲突'
            continue
        if not avg or count == 0 or (count is None and len(rec['seen']) < 2):
            continue
        n, value = _compatible_total(g, avg, count)
        if not value:
            continue
        # A2.1 红组已有额外视觉验证，不从此旁路放宽单独红组的限额。
        axes['形状' if g in _PRICES else '品质'].append((g, n, value, count is not None))
    best, note = 0, '未配对'
    for axis, parts in axes.items():
        if not parts or (len(parts) == 1 and (not parts[0][3] or parts[0][0] == '红色')):
            continue
        total = sum(v for _, _, v, _ in parts)
        if total > best:
            best = total
            note = axis + ':' + '+'.join(f'{g}{"=" if exact else "≥"}{n}件/{v}'
                                          for g, n, v, exact in parts)
    return best, note


def _board_id(state, funds):
    """报价、同局继承和选卡统一使用同一个标识，不在场地及余额相同的两局间串用。"""
    return state.get('venue'), funds, state.get('run_id')


def _remembered_intel(state: dict[str, Any], partner: str) -> str:
    """只整理上一轮已验证的事实供选卡使用，不把抽样写成总件数。"""
    book = state.get('intel_memory') or {}
    if (book.get('conflict') or book.get('partner') != partner or book.get('round', 0) + 1 != state.get('round')
            or book.get('id') != _board_id(state, state.get('funds'))):
        return ''
    facts = []
    if partner == '游云' and 'trio' in book:
        facts.append(f"三色合计:{book['trio']}件")
    if book.get('top'):
        facts.append('最高品质:' + book['top'] + '色')
    for group, rec in book.get('groups', {}).items():
        if 'avg' in rec:
            facts.append(f"{group}藏品均价:{rec['avg']}竞拍币")
        if 'count' in rec:
            facts.append(f"{group}藏品共{rec['count']}件")
        elif rec.get('shown'):
            facts.append(f"已揭示{rec['shown']}件{group}藏品的轮廓")
        if rec.get('all'):
            facts.append(f'已揭示所有{group}藏品的轮廓')
    return '；' + '；'.join(facts)


def _catalog_evidence(state):
    """按棋盘位置合并选卡前后的框；冲突或截断框不计。"""
    boxes, disputed, occupied = {}, set(), {}
    for source in ('preview_visual', 'visual'):
        visual = state.get(source) or {}
        if visual.get('errors') or visual.get('error'):
            continue
        for item in visual.get('catalog_boxes') or []:
            color, shape = item['color'], item['shape']
            if color not in ('绿色','蓝色','紫色','金色','红色') or shape not in _PRICES:
                continue
            prices = tuple(x*100 for x in _PRICES[shape][_QUALITY.index(color[0])])
            if not prices:
                continue
            x,y = item['col'],item['row']
            key = (x,y)
            val = {'color':color,'shape':shape,'prices':prices}
            if boxes.setdefault(key,val) != val:
                disputed.add(key)
            for col in range(x,x+int(shape[0])):
                for row in range(y,y+int(shape[2])):
                    prior = occupied.setdefault((col,row),key)
                    if prior != key:
                        disputed.update((prior,key))
    return {k:v for k,v in boxes.items() if k not in disputed}


def _board_book(state, memory, rnd, funds, partner):
    identity = _board_id(state, funds)
    book = memory.get('_astra_a40', {})
    if rnd == 1 or book.get('id') != identity or book.get('partner') != partner or book.get('round') not in (rnd-1, rnd):
        book = {'id': identity, 'groups': {}, 'partner': partner}
    memory['_astra_a40'] = book
    book['round'] = rnd
    groups = book['groups']

    def store(rec, key, value):
        if rec.setdefault(key, value) != value:
            book['conflict'] = True

    text = _intel(state, .90)
    clear_text = _intel(state, .96)
    tier_text = _intel(state, .96, require_conf=True)
    if partner == '游云':
        for size in re.findall(r'三色合计:(\d+)件', text):
            store(book, 'trio', int(size))
            if f'三色合计:{size}件' in tier_text:
                book['clear_trio'] = True
    for top in re.findall(r'最高品质:?([绿蓝紫金红])色', text):
        store(book, 'top', top)
        if re.search('最高品质:?'+top+'色',tier_text):
            book['clear_top']=True
    for top in re.findall(r'藏品共占:?(\d{1,3})格', text):
        store(book, 'cells', int(top))
        if re.search(r'藏品共占:?' + top + '格', tier_text):
            book['clear_cells'] = True
    for key, suffix in [('avg', r'均价:?(\d{1,3}(?:,\d{3})+|\d{4,7}|0)(?![\d,.])'),
                        ('count', r'(?:共计|共有|共|总数|数量):?(\d{1,3})件')]:
        for g, token in re.findall(_GROUP + '藏品' + suffix, text):
            rec = groups.setdefault(g, {})
            store(rec, key, int(token.replace(',', '')))
            if key == 'count' and re.search(g + r'藏品(?:共计|共有|共|总数|数量):?' + token + '件', tier_text):
                rec['clear_count'] = True
            if key == 'avg':
                seen = rec.setdefault('rounds', [])
                if rnd not in seen:
                    seen.append(rnd)
                if re.search(g + '藏品均价:?' + re.escape(token) + r'(?![\d,])', clear_text):
                    rec['clear'] = True
                if re.search(g + '藏品均价:?' + re.escape(token) + r'(?![\d,.])', tier_text):
                    rec['tier_clear'] = True
    # 后半句“轮廓”常单独成框且置信度偏低；前半句已经给出了对象和件数。
    for label, g in re.findall(r'已(?:完整)?揭示(所有|全部|[1-9]\d?件)' + _GROUP + r'(?=藏品|的?轮廓|的?品质)', text):
        rec = groups.setdefault(g, {})
        if label.endswith('件'):
            rec['shown'] = max(rec.get('shown', 0), int(label[:-1]))
        else:
            rec['all'] = True
    visual = state.get('visual') or {}
    if not visual.get('error') and not visual.get('errors'):
        if visual.get('red_3x3') is True:
            rec = groups.setdefault('红色', {})
            rec['large'] = True
            rec['visible'] = max(1, rec.get('visible', 0))
            if visual.get('scan_complete') is True and rnd not in rec.setdefault('large_rounds', []):
                rec['large_rounds'].append(rnd)
        counts = visual.get('color_counts') or {}
        exact = visual.get('color_counts_exact') or {}
        for color in _QUALITY:
            g = color + '色'
            n = counts.get(g, counts.get(color))
            if type(n) is int and 0 < n <= 150:
                rec = groups.setdefault(g, {})
                rec['visible'] = max(rec.get('visible', 0), n)
            total = exact.get(g, exact.get(color))
            if (groups.get(g, {}).get('all') and visual.get('scan_complete') is True
                    and type(total) is int and 0 < total <= 150):
                store(groups[g], 'count', total)
    if state.get('use_catalog'):
        per_color = {}
        for box in _catalog_evidence(state).values():
            per_color.setdefault(box['color'], []).append(box)
        for color, boxes in per_color.items():
            rec = groups.setdefault(color,{})
            # 不跨轮累加；每色仅采用一个视图中的去重集合。
            if len(boxes) >= len(rec.get('boxes', [])):
                rec['boxes'] = boxes
    return book


def _board_value(book: dict[str, Any]) -> tuple[int, int, str]:
    """分别返回可执行下界、可覆盖区间上端的强下界、诊断。两轴分别求和。"""
    if book.get('conflict'):
        return 0, 0, '跨轮情报冲突'
    axes = {'品质': [0, 0, 0], '形状': [0, 0, 0]}
    notes = []
    for g, rec in book['groups'].items():
        color = g.endswith('色')
        count, avg = rec.get('count'), rec.get('avg')
        shown = rec.get('shown', 0)
        visible = rec.get('visible', 0)
        evidence = max(shown, visible, int(bool(avg)))
        if ((count is not None and count < evidence) or (avg == 0 and (count or evidence))
                or (color and (count or evidence) and _QUALITY.index(g[0]) > _QUALITY.index(book.get('top','红')))):
            return 0, 0, f'{g}件数或品质冲突'
        n = count or evidence
        if not n:
            continue
        axis = axes['品质' if color else '形状']
        prices = ([row[_QUALITY.index(g[0])] for row in _PRICES.values()] if color else _PRICES[g])
        cheapest = min(v for row in prices for v in row) * 100
        value = n * cheapest
        strong = (count or shown) * cheapest
        tag = '最低单价'
        if avg:
            possible, total = _compatible_total(g, avg, count, n)
            if not possible:
                notes.append(f'{g}均价未通过图鉴')
                continue
            repeated = len(set(rec.get('rounds', ()))) >= 2
            # 同一均价推导出的件数不是观察到的件数。大跨度推断须两轮复核。
            proven = max(1, shown, count or 0)
            use_min = possible <= max(2, proven) or repeated
            # 对均价显示取整留 1 币容差，只取已知件数下界对应的百币下界。
            value = total if use_min else ((n * (avg - 1) + 99) // 100) * 100
            strong = min(value, ((proven * (avg - 1) + 99) // 100) * 100)
            red_pair = (rec.get('large') and possible == 2 and rec.get('clear')
                        and any(total - big in _RED_PRICES for big in _RED_LARGE))
            if count or red_pair or (repeated and possible <= max(2, proven)):
                strong = value
            if not count and possible == 2 and not (repeated or rec.get('clear') or proven >= 2):
                value = strong
            tag = f'{avg}×{count}' if count else f'均{avg},理论≥{possible}件/{total}'
        if rec.get('large'):
            value = max(value, min(_RED_LARGE) + (n-1)*cheapest)
        axis[0] += value
        axis[1] += strong
        axis[2] += n * (1 if color else int(g[0])*int(g[2])) + (8 if rec.get('large') else 0)
        notes.append(f'{g}{tag}→{value}')
    if book.get('cells') and max(a[2] for a in axes.values()) > book['cells']:
        return 0, 0, '已知件数超过总格数'
    return max(a[0] for a in axes.values()), max(a[1] for a in axes.values()), '；'.join(notes) or '无分组'


def _red_with_large(avg, count=None, minimum=1):
    """枚举一个红3×3，余下 n−1 件用图鉴位集校验；返回最小合法组合而非实物清单。"""
    if not 100000 <= avg <= max(_RED_LARGE):
        return 0, 0
    for n in range(max(1, minimum), 41 if count is not None else 13):
        if count is not None and n != count:
            continue
        total = ((avg*n+50)//100)*100
        if abs(total-avg*n) >= n:
            continue
        for big in _RED_LARGE:
            if total >= big and (_reachable('红色', n-1) >> ((total-big)//100)) & 1:
                return n, total
    return 0, 0


def _color_cost(g, rec, n, top):
    """游云单色可行性：同色显式件数优先；总数不能从连通域反推。"""
    if n < rec.get('shown', 0) or rec.get('count', n) != n:
        return None
    if top and ((g[0] == top and not n) or (n and _QUALITY.index(g[0]) > _QUALITY.index(top))):
        return None
    avg = rec.get('avg')
    if not n:
        return None if avg or rec.get('large') else 0
    if avg == 0:
        return None
    minimum = {'紫色':35000, '金色':80000, '红色':100000}[g]
    base = n*minimum + (540000 if rec.get('large') else 0)
    if not avg:
        return base
    _, value = _red_with_large(avg, n) if rec.get('large') else _compatible_total(g, avg, n)
    return value or None


def _youyun(book, *, conservative_product=False):
    """对三个非负整数求和约束取最小总额；不与原品质轴或形状轴叠加。"""
    size = book.get('trio')
    if size is None or size > 40 or book.get('conflict'):
        return book, 0, '三色合计缺失或冲突'
    colors = ('紫色','金色','红色')
    groups = {k:dict(v) for k,v in book['groups'].items()}
    clean = dict(book, groups=groups)
    costs = [[_color_cost(g, groups.get(g, {}), n, book.get('top')) for n in range(size+1)]
             for g in colors]
    feasible = []
    for purple in range(size+1):
        for gold in range(size-purple+1):
            counts = (purple, gold, size-purple-gold)
            prices = [row[n] for row,n in zip(costs, counts)]
            if None not in prices:
                feasible.append((sum(prices), counts))
    if not feasible or size > book.get('cells', 999):
        clean['conflict'] = True
        return clean, 0, f'三色合计{size}件，无可行分配'
    clean['red_allowed'] = sorted({ns[2] for _,ns in feasible})
    # 完整文本总数比颜色分割可靠。视觉下界只能在有兼容分配时作提示，不做确数。
    trusted = any(all(n >= groups.get(g, {}).get('visible', 0) for g,n in zip(colors, ns))
                  for _,ns in feasible)
    if not trusted:
        for g in colors:
            if g in groups:
                groups[g]['visible'] = int(bool(groups[g].get('large')))
    total, ns = min(feasible)
    catalog_min = total
    if conservative_product:
        # 问号画面只向下修正均价显示的尾差，不借此放入不可达的整数分配。
        def product(counts):
            price = 0
            for i,(g,n) in enumerate(zip(colors,counts)):
                avg = groups.get(g,{}).get('avg')
                price += min(costs[i][n],n*avg) if avg else costs[i][n]
            return price
        total, ns = min((product(counts),counts) for _,counts in feasible)
    purple_avg = groups.get('紫色',{}).get('avg')
    # “全紫”只是价格松弛。紫均价高于金品最低价时不能假定所有金品更贵。
    user_floor = min(size*purple_avg,catalog_min) if purple_avg and purple_avg <= 80000 else 0
    total = max(total,user_floor)
    clean['allocations'] = [counts for _,counts in feasible]
    # 同品质轴中蓝绿与三色互斥，只合入已证实的蓝绿下界。
    others = {g:groups[g] for g in ('蓝色','绿色') if g in groups}
    _, extra, _ = _board_value(dict(clean, groups=others))
    # 三色每件最多占 9 格。剩余格只能是蓝绿，和已经计入的蓝绿取大，不能相加。
    if book.get('clear_cells') and size*9 < book['cells'] <= 280:
        extra = max(extra, (book['cells']-size*9)*2100)
    return clean, total+extra, (f'三色合计{size}件/{len(feasible)}种，最低分配紫金红{ns}，'
                                f'user_floor={user_floor},catalog_min_feasible={catalog_min},execution_floor={total+extra}；'
                                f'合计下界{total}，蓝绿强下界{extra}' + ('' if trusted else '，忽略冲突视觉'))


def _catalog_floor(book):
    """整框查图鉴；若与中栏分配矛盾，放弃视觉推断，而不是覆盖均价。"""
    groups = book['groups']
    if book.get('conflict') or not any(rec.get('boxes') for rec in groups.values()):
        return 0, '无完整框'
    costs = {}
    notes = []
    for g, rec in groups.items():
        if not g.endswith('色'):
            continue
        boxes = rec.get('boxes', [])
        if boxes and _QUALITY.index(g[0]) > _QUALITY.index(book.get('top','红')):
            return 0, '框与最高品质冲突'
        if len(boxes) > rec.get('count', 999) or (boxes and rec.get('avg') == 0):
            return 0, '框与中栏件数冲突'
        price = sum(min(b['prices']) for b in boxes)
        for b in boxes:
            notes.append(f"{g}{b['shape']}:{min(b['prices'])}~{max(b['prices'])}")
        costs[g] = (len(boxes), price)
    low_colors = sum(costs.get(c,(0,0))[1] for c in ('绿色','蓝色'))
    minima = {'紫色':35000,'金色':80000,'红色':100000}
    totals = []
    for ns in book.get('allocations', []):
        subtotal = 0
        for (g, cheapest), n in zip(minima.items(), ns):
            rec = groups.get(g,{})
            count, price = costs.get(g,(0,0))
            cost = _color_cost(g,rec,n,book.get('top'))
            bound = price + (n-count)*cheapest
            if count > n or cost is None or (rec.get('avg') and bound > cost):
                break
            subtotal += max(bound,cost)
        else:
            totals.append(subtotal)
    if book.get('allocations') and not totals:
        return 0, '框与三色分配矛盾'
    high_colors = min(totals) if totals else sum(costs.get(c,(0,0))[1] for c in minima)
    return high_colors + low_colors, '、'.join(notes)


def _intel_limit(book, floor, params, funds, fee):
    """只有高置信的游云总件数和分色均价才能提高普通仓帽，不借用大红预算。"""
    if (not params.intel_first or params.strict_floor or not params.confirmed_loss_budget or book.get('conflict')
            or not book.get('clear_trio') or floor <= params.ordinary_cap):
        return 0
    priced = [book['groups'][g] for g in ('紫色','金色','红色') if book['groups'].get(g,{}).get('avg')]
    if not priced or not all(r.get('tier_clear') for r in priced):
        return 0
    return max(0, min(floor-fee+params.confirmed_loss_budget, funds*7//10,
                      params.large_red_cap, params.absolute_cap or funds))


def _large_red_anchor(state, book, strong, low):
    """本轮可见或连续两轮完整扫描与中栏互证；新完整扫描的反证优先。"""
    visual = state.get('visual') or {}
    rec = book['groups'].get('红色', {})
    previous = rec.get('large_rounds', [])
    # 独立截图的 scan_complete 也为 False；它不能推翻连续完整扫描，失败的滚动扫描则回退。
    remembered = (book.get('partner') in ('游云','瑟莉姆') and visual.get('scan_complete') is not True
                  and visual.get('source') != 'scroll_scan' and 'color_counts' in visual
                  and previous[-2:] == [book['round']-2, book['round']-1])
    if (state.get('range_open') or low < min(_RED_LARGE)
            or (visual.get('red_3x3') is not True and not remembered)
            or visual.get('error') or visual.get('errors') or (visual.get('scan_complete') is False and not remembered)):
        return 0, '无当前完整红3×3证据'
    if not strong or book.get('conflict') or book.get('top', '红') != '红':
        return 0, '情报不足或冲突'
    avg, count = rec.get('avg', 0), rec.get('count')
    if not avg or not rec.get('tier_clear'):
        return 0, '红色均价未达0.96'
    if count is not None and not rec.get('clear_count'):
        return 0, '总件数未通过强校验'
    n, total = _red_with_large(avg, count, max(1, rec.get('shown', 0)))
    if not n or n+8 > book.get('cells', 999) or n not in book.get('red_allowed', [n]):
        return 0, '红组与可见大件无法互证'
    multi = n > 2 or (count is None and avg < 1_800_000)
    if total < 1_800_000:
        return 0, '红组未达专项门槛'
    if multi:
        if book.get('partner') not in ('瑟莉姆','游云'):
            return 0, '未启用多件专项'
        if count is None and len(rec.get('large_rounds', [])) < 2 and len(rec.get('rounds', [])) < 2:
            return 0, '多件推断尚需复核红3×3或均价'
        source = '前两轮完整扫描' if remembered else '当前扫描'
        return max(strong, total), f'{source}含红3×3，均价{avg}，图鉴至少{n}件，红组下界{total}'
    # 用强下界而非带溢价的 estimate。条件不足时不因外部分组放宽仓位。
    if strong < total:
        return 0, '分组下界未支持该红组'
    return strong, f'红3×3+均价{avg}，件数{count or "未知"}，红组下界{total}'


def _unknown_bid(state, memory, params, rnd, funds, fee, growth):
    """只有视觉双重确认问号时调用。只取中栏三色证据，不合并视觉估计或旧报价。"""
    clean = dict(state, visual={}, preview_visual={}, preview_ocr=[],
                 ocr=[it for it in state.get('ocr') or [] if it.get('conf', 0) >= .95])
    current = _board_book(clean, {}, rnd, funds, '游云')
    previous = memory.get('_astra_a40',{})
    trial = {}
    inherited = []
    if (rnd>1 and previous.get('id')==current['id'] and previous.get('partner')=='游云'
            and previous.get('round')==rnd-1 and not previous.get('conflict')):
        # 不继承视觉、猜测或出价。逐字段仅复制有强置信标记的静态事实。
        prior = dict(id=current['id'],partner='游云',round=rnd-1,groups={})
        for key in ('trio','top','cells'):
            if previous.get('clear_'+key) and key in previous:
                prior[key]=previous[key]
                prior['clear_'+key]=True
                if key not in current:
                    inherited.append(f'{key}={prior[key]}')
        for g in ('紫色','金色','红色'):
            old=previous['groups'].get(g,{})
            for key,flag in [('avg','tier_clear'),('count','clear_count')]:
                if old.get(flag) and key in old:
                    record = prior['groups'].setdefault(g,{})
                    record[key],record[flag]=old[key],True
                    if key=='avg':
                        record['rounds']=list(dict.fromkeys(old.get('rounds',())))
                        record['clear']=bool(old.get('clear'))
                    if key not in current['groups'].get(g,{}):
                        inherited.append(f'{g}{key}={old[key]}')
        trial['_astra_a40']=prior
    book = _board_book(clean, trial, rnd, funds, '游云')
    source = '本帧合计' + str(current.get('trio','未显示')) + '，同局继承' + ('、'.join(inherited) or '无')
    if not any(k in current for k in ('trio','cells','top')) and not current['groups']:
        raise ValueError(f'{source}；本帧无可核验中栏情报')
    shape_evidence = any(g in _PRICES and rec.get('avg') and _compatible_total(g,rec['avg'],rec.get('count'))[0]
                         for g,rec in book['groups'].items())
    book['groups'] = {g:rec for g,rec in book['groups'].items() if g in ('紫色','金色','红色')}
    support = (any(r.get('avg') or r.get('count') or r.get('shown') for r in book['groups'].values())
               or shape_evidence or book.get('top') or book.get('clear_cells'))
    if not (1 <= book.get('trio', 0) <= 40 and support):
        raise ValueError(f'{source}；缺少高置信三色合计或辅助情报，暂不出价')
    checked, floor, note = _youyun(book, conservative_product=True)
    if checked.get('conflict') or not floor:
        raise ValueError(f'{source}；三色情报冲突或无可行分配，暂不出价')
    # 验证通过才提交，失败不污染本局后续重读。
    memory['_astra_a40']=deepcopy(book)
    cap = max(0, min(floor-fee-params.target_profit, funds, params.ordinary_cap, params.absolute_cap or funds))
    amount = int(cap*growth)
    raised = _intel_limit(checked, floor, params, funds, fee) if state.get('venue') == '奇珍之夜' else 0
    if raised:
        cap = raised
        amount = min(cap, max(amount, ((floor+999)//1000)*1000))
    if amount >= 1000:
        amount = amount//1000*1000
    reason = (f'{STRATEGY_VERSION} 搭档=游云 第{rnd}轮，顶栏？？？(range_unknown)，无L/U；'
              f'{source}；{note}；保守估值{floor:,}；入场费{fee:,}，目标净利{params.target_profit:,}，'
              f'硬帽{cap:,}，报价{amount:,}；档位={"中栏确证" if raised else "普通"}，'
              f'含费预算生效={params.confirmed_loss_budget if raised else 0}，不启用大红或探价')
    return BidDecision(amount, None, None, floor, cap, reason)


def _paired_floor(state,memory,rnd,funds,partner):
    """高置信两帧同意的全盘事实；形状与品质是同一批货的两个分区，不相加。"""
    old=state.get('before_scan') or {}
    visual=state.get('visual') or {}
    if (not state.get('run_id') or not old.get('image') or not state.get('image') or old['image']==state['image']
            or visual.get('scan_complete') is not True or visual.get('error') or visual.get('errors')
            or not state.get('range') or state['range']!=old.get('range') or state.get('range_open')
            or old.get('range_open') or old.get('range_unknown') or not state.get('timer') or not old.get('timer')
            or state['timer']>old['timer']+1 or partner not in ('游云','瑟莉姆','灯','松雀')
            or any(s.get('run_id')!=state['run_id'] or s.get('venue')!='奇珍之夜' or s.get('partner')!=partner
                   or s.get('round')!=rnd or s.get('funds')!=funds or s.get('screen')!='bidding'
                   or s.get('notice_present') or not s.get('personal_ready') for s in (old,state))):
        return 0,'无双帧核验'
    key=(_board_id(state,funds),partner)
    book=memory.get('_paired_floor') or {}
    if book.get('id')!=key or book.get('rnd') not in (rnd,rnd-1):
        book={'id':key,'facts':{}}
    book['rnd']=rnd
    memory['_paired_floor']=book
    facts=book['facts']
    def parse(s,conf):
        text=_intel({'ocr':s.get('ocr')},conf,require_conf=True)
        values={}
        def add(k,v):
            if values.setdefault(k,v)!=v:
                book['conflict']=True
        for g,v in re.findall(_GROUP+r'藏品均价:?(\d{1,3}(?:,\d{3})+|\d{4,7}|0)竞拍币',text):
            add((g,'avg'),int(v.replace(',','')))
        for g,n in re.findall(_GROUP+r'藏品(?:共计|共有|共|数量|总数):?(\d{1,3})件',text):
            add((g,'count'),int(n))
        for name,pat in [('cells',r'藏品共占:?(\d{1,3})格'),('trio',r'三色合计:(\d+)件')]:
            for n in re.findall(pat,text):add(name,int(n))
        for top in re.findall(r'最高品质:?([绿蓝紫金红])色',text):add('top',top+'色')
        return values
    a,b=parse(old,.96),parse(state,.96)
    for k,v in a.items():
        if b.get(k)==v and facts.setdefault(k,v)!=v:
            book['conflict']=True
    for s in (old,state):
        for k,v in parse(s,.90).items():
            if k in facts and facts[k]!=v:
                book['conflict']=True
    if book.get('conflict'):
        return 0,'两帧或历史事实冲突'
    cells=facts.get('cells',0)
    if cells>280 or facts.get('trio',0)>(cells or 280):
        return 0,'总量冲突'
    axes=[[],[]]
    for g in [*(c+'色' for c in _QUALITY),*_PRICES]:
        color=g.endswith('色')
        avg=facts.get((g,'avg'));count=facts.get((g,'count'));top=facts.get('top')
        if top==g and (count==0 or avg==0):
            return 0,'最高品质与空组冲突'
        if (avg and count==0) or (count and avg==0):
            return 0,'均价与件数冲突'
        if not (avg or count or g==top):
            continue
        if color and top and _QUALITY.index(g[0])>_QUALITY.index(top[0]):
            return 0,'品质冲突'
        area=9 if color else int(g[0])*int(g[2])
        if avg:
            n,value=_compatible_total(g,avg,count)
            if not n:
                return 0,'均价不可达或超出验证窗口'
        else:
            n=count or 1
            prices=[row[_QUALITY.index(g[0])] for row in _PRICES.values()] if color else _PRICES[g]
            value=n*min(x for group in prices for x in group)*100
        axes[0 if color else 1].append((g,n,value,area))
    if 'trio' in facts and sum(n for g,n,_,_ in axes[0] if g[0] in '紫金红')>facts['trio']:
        return 0,'三色数量冲突'
    best=0;detail='没有可靠均价或确数'
    for index,groups in enumerate(axes):
        if not groups:
            continue
        if cells and sum(n*(area if index else 1) for _,n,_,area in groups)>cells:
            return 0,'已证件数超过总格数'
        # 只给已计部分最多占格之外的格子补底。一个额外物品至少覆盖自身格数×2100。
        remaining=max(0,cells-sum(n*area for _,n,_,area in groups))
        # 低价蓝绿均价且实际件数未确定时，不能同时假设每件占满九格再补差。
        if index==0 and any(facts.get((g,'avg')) and not facts.get((g,'count'))
                            and value<n*area*2100 for g,n,value,area in groups):
            remaining=0
        total=sum(value for _,_,value,_ in groups)+remaining*2100
        if total>best:
            best=total
            detail=('品质' if not index else '形状')+'；'+'+'.join(f'{g}≥{n}件/{value}' for g,n,value,_ in groups)+f'；余格≥{remaining}'
    return best,detail


def decide_bid(state: dict[str, Any], memory: dict[str, Any], params: StrategyParams | None = None) -> BidDecision:
    params = params or StrategyParams()
    partner = _partner(state, params)
    if memory.get('_astra_partner', partner) != partner:
        for key in ('_astra_a21','_astra_a30','_astra_a40','_paired_floor'):
            memory.pop(key, None)
    memory['_astra_partner'] = partner
    rng = state.get("range")
    unknown = state.get('range_unknown') is True
    if unknown:
        if not (rng is None and not state.get('range_open') and params.board_first
                and partner == '游云' and state.get('screen') == 'bidding' and state.get('round') is not None):
            raise ValueError('问号区间仅适用于游云情报板报价，且不能与数字区间并存')
    elif not isinstance(rng, (tuple, list)) or len(rng) != 2:
        raise ValueError("当前截图没有可用的已揭示价值区间，暂不出价")
    rnd = _integer(state.get('round', memory.get('round', 1)), '轮次')
    if not 1 <= rnd <= 5 or len(params.round_growth) != 5:
        raise ValueError('异常轮次或轮次系数')
    growth = params.round_growth[rnd - 1]
    weight = params.uncertainty_weight
    funds = _integer(state.get('funds'), '可用资金')
    if not (0 <= weight <= 1 and 0 <= growth <= 1):
        raise ValueError('估值权重和轮次系数应在 0 到 1 之间')
    budgets = (funds, params.absolute_cap, params.target_profit, params.entry_probe,
               params.spread_limit, params.red_adjust_limit, params.group_adjust_limit,
               params.confirmed_loss_budget, params.ordinary_cap, params.large_red_cap,
               params.large_red_loss_budget)
    if any(type(x) is not int or x < 0 for x in budgets):
        raise ValueError('资金和限额必须为非负整数')
    if params.confirmed_loss_budget > 50_000:
        raise ValueError('含费损失预算不得高于 50,000')
    if params.large_red_loss_budget > 1_200_000 or not (0 < params.ordinary_cap <= 2_500_000
                                                       and params.ordinary_cap <= params.large_red_cap <= 6_000_000):
        raise ValueError('专项预算或仓帽不在许可范围内')

    # 仅给已知部分的价差有限预算，不把 15 局的中位数当作本局价格。
    # 额外限制宽度为 2L，避免一块未辨色的轮廓把较小的下限抬高数倍。
    venue = state.get('venue', '安禾信拍')  # 旧版离线调用未提供场地时保持兼容
    if venue not in ENTRY_FEES:
        raise ValueError('未知场地，不能确定入场费')
    if params.auto_mode:
        from dataclasses import replace
        limit = VENUE_CAPS[venue]
        params = replace(params, absolute_cap=min(params.absolute_cap or limit, limit),
                         large_red_cap=min(params.large_red_cap,limit) if venue=='奇珍之夜' else params.large_red_cap)
    fee = ENTRY_FEES[venue]
    if unknown:
        return _unknown_bid(state, memory, params, rnd, funds, fee, growth)
    low, high = (_integer(v, '价值区间') for v in rng)
    if low < 0 or high < low:
        raise ValueError(f"异常价值区间: {rng}")
    width = min(high - low, 2 * low, params.spread_limit)
    estimate = low if params.strict_floor else low + round(width * weight)
    adjustment = group_delta = verified = 0
    red_note = group_note = '关闭'
    enabled = not params.strict_floor and weight > 0 and low > 0
    if params.red_evidence and enabled:
        floor = _red_floor(state, memory, rnd, funds,
                           allow_single_exact=(params.confirmed_loss_budget > 0 and venue == '奇珍之夜'
                                               and not state.get('range_open') and low >= min(_RED_LARGE)))
        red = memory['_astra_a21']
        allow_strong = (params.confirmed_loss_budget > 0 and venue == '奇珍之夜'
                        and not state.get('range_open') and low >= min(_RED_LARGE) and not red.get('conflict'))
        if (params.red_mean_floor and params.red_adjust_limit > 0
                and (red.get('count') is None or floor > 0)):
            verified = _verified_red_min(state, red, low, high, allow_single_mean=allow_strong)
            # 仅用户授权的奇珍进取风险档启用“确切件数×单次清晰均价”的强确证
            # 路径；其他场地/预算0仍保持 A3.1 的原有限额与保守行为。
            if floor > 0 and allow_strong:
                verified = max(verified, low, floor)
        limited = min(max(0, floor - estimate), params.red_adjust_limit,
                      round(params.spread_limit * weight), high - estimate)
        floor = max(floor, verified)
        red_note = (f'大件={int(bool((state.get("visual") or {}).get("red_3x3")))}'
                    f'/均价轮数={len(red["avg_rounds"])}/件数={red.get("count")}'
                    f'/冲突={int(bool(red.get("conflict")))}/下界={floor}')
        # 重叠证据只取较高下界，不把红品总额加到 L 上，也不另加一次价差预算。
        adjustment = max(limited, verified - estimate)
    if params.group_evidence and enabled:
        grouped, group_note = _group_floor(state, memory, rnd, funds, params.red_evidence)
        group_delta = min(max(0, grouped - estimate), params.group_adjust_limit,
                          low // 10, round(params.spread_limit * weight), high - estimate)
    # 两条路径共享同一组藏品，按较强证据替代，而非相加。
    correction = max(adjustment, group_delta)
    estimate += correction
    board_note = '关闭'
    upper_limit = high
    anchor = 0
    central_limit = joint = 0
    tiered = params.large_red_mode and venue == '奇珍之夜'
    tier_note = '证据分支未开启' if tiered else '未启用'
    auto_safe = params.auto_mode and partner == '游云' and not params.confirmed_loss_budget
    if (params.board_first and enabled and params.group_evidence and venue == '奇珍之夜'
            and (params.confirmed_loss_budget or auto_safe)):
        book = _board_book(dict(state,use_catalog=params.intel_first), memory, rnd, funds, partner)
        joint, context = 0, ''
        if partner == '游云':
            book, joint, context = _youyun(book)
        board, strong, details = _board_value(book)
        board, strong = max(board, joint), max(strong, joint)
        if params.intel_first:
            catalog, catalog_note = _catalog_floor(book)
            board = max(board,catalog)
            details += f'；图鉴下界{catalog}({catalog_note})'
            if partner == '游云' and not state.get('range_open'):
                central_limit = _intel_limit(book,joint,params,funds,fee)
        if context:
            details = context + '；' + details
        # 保守阶段也保存游云约束，避免问号转数字后突然丢掉上一轮的确证。
        # 只允许高置信合计的联合下界覆盖局部 U，并预留费用与目标，不启用扩亏。
        if auto_safe and book.get('clear_trio') and joint > low and not state.get('range_open'):
            upper_limit = max(high, min(params.ordinary_cap, joint - fee - params.target_profit))
        # 没有额外授权时保留 U。越 U 只用强证据，不给超出部分再叠损失预算。
        if venue == '奇珍之夜' and params.confirmed_loss_budget and not state.get('range_open'):
            upper_limit = max(high, strong - fee, central_limit)
        used = min(board, max(strong, high))
        if used > low and not state.get('range_open'):
            verified = max(verified, used)
            estimate = max(estimate, used)
        if (tiered and partner in ('游云','瑟莉姆','旧版') and params.red_evidence and params.red_mean_floor and params.red_adjust_limit
                and not memory['_astra_a21'].get('conflict')):
            anchor, tier_note = _large_red_anchor(state, book, strong, low)
            if anchor:
                upper_limit = max(upper_limit, anchor - fee)
                estimate = max(estimate, anchor)
        board_note = f'可用={board},强={strong},区间限制={upper_limit}；{details}'
    reserve = fee + params.target_profit
    loss_budget = params.confirmed_loss_budget if verified and venue == '奇珍之夜' else 0
    # 预算是含入场费的净亏损上限，不是加在带有风险溢价的估值上。
    position_cap = params.ordinary_cap if tiered else funds
    if anchor:
        verified = anchor
        loss_budget = min(params.large_red_loss_budget or loss_budget, funds // 5)
        if params.auto_mode:
            # 600 万是场地上限，不是见红就填满。按可核验下界限制含费预算。
            loss_budget = min(loss_budget, verified // 10, 500_000)
        position_cap = min(params.large_red_cap, funds * 7 // 10)
    elif central_limit:
        verified = joint
        estimate = max(estimate, joint)
        loss_budget = params.confirmed_loss_budget
        position_cap = central_limit
        upper_limit = max(upper_limit, central_limit)
        tier_note = '游云合计与分色均价核验；仅普通含费预算'
    price_limit = verified - fee + loss_budget if loss_budget or anchor else estimate - reserve
    cap = max(0, min(upper_limit, price_limit, position_cap, funds, params.absolute_cap or funds))
    paired=0
    if (params.auto_mode and params.intel_first and enabled and params.group_evidence and venue=='奇珍之夜'
            and not any(memory.get(k,{}).get('conflict') for k in ('_astra_a21','_astra_a30','_astra_a40'))):
        paired,note=_paired_floor(state,memory,rnd,funds,partner)
        board_note+=f'；双帧核验={paired}（{note}）'
        # 新通道不叠加价差溢价，也不申请额外亏损预算。原大红若更高，保留原决策。
        safe_cap=min(paired-reserve,funds*7//10,params.large_red_cap,params.absolute_cap or funds)
        if safe_cap>cap and paired>verified:
            verified=paired
            estimate=max(estimate,paired)
            loss_budget=0
            position_cap=cap=safe_cap
            central_limit=cap
            anchor=0
            tier_note='高置信双帧互斥分组，扣费并保留目标净利'
        else:
            paired=0

    # 全图鉴最低每格单价来自 3×2 童年纸飞机。与 L 有重叠，不得相加；
    # 仅在帽内调整探价力度，不能凭 OCR 格数突破原有上限。
    cells = _cells(_intel(state))
    grid_floor = (cells or 0) * 2_100
    raw = max(round(cap * growth), grid_floor - reserve, params.entry_probe if rnd == 1 else 0)
    if verified and loss_budget:
        # 奇珍进取档获得高确证价值下界时，不以“保底净赚1万”的保守系数
        # 拖延报价：从硬帽约98%起步，逐轮逼近硬帽。硬帽本身已保证
        # （成交价 + 场地费 − 已证实价值下界）不超过用户批准的含费风险预算。
        strong_growth = min(1.0, 0.98 + 0.005 * (rnd - 1))
        raw = max(raw, round(cap * strong_growth))
    if paired:
        raw=max(raw,round(cap*min(1.0,.94+.015*(rnd-1))))
    elif central_limit and not anchor:
        raw = max(raw, ((joint+999)//1000)*1000)
    amount = min(raw, cap)
    if amount >= 1000:
        amount = (amount // 1000) * 1000
    prev = memory.get('our_last_bid')
    if rnd > 1 and type(prev) is int and 0 < prev <= cap:
        amount = max(prev, amount)
    action = f'报价{amount:,}' if amount else '建议放弃本轮，不提交数字'
    reason = (f'{STRATEGY_VERSION} 搭档={partner} 第{rnd}轮，已揭示下限{low:,}，受限价差预算{round(width*weight) if enabled else 0:,}，'
              f'红组证据修正{adjustment:,}，分组净增{correction-adjustment:,}，估值{estimate:,}；'
              f'{venue}入场费{fee:,}，目标净利{params.target_profit:,}，硬帽{cap:,}；'
              f'格数{cells}，上次{prev}，{action}。' +
              ('仅按已知下限。' if estimate == low else '价差预算非保底，U不是期望。') +
              f'红证据[{red_note}]；分组[{group_note}]；核验下界V={verified}，含费预算生效={loss_budget}；情报板[{board_note}]；'
              f'档位={"大红" if anchor else "中栏确证" if central_limit else "普通"}，仓帽={position_cap}，全局帽={params.absolute_cap}，依据={tier_note}')
    return BidDecision(amount, low, high, estimate, cap, reason)


def guard_advice(advice: dict[str, Any], proposal: dict[str, Any], state: dict[str, Any],
                 memory: dict[str, Any], params: StrategyParams | None = None) -> tuple[dict[str, Any], str]:
    """把 Qwen 的建议与确定性基线对齐。返回（采纳后的建议, 说明）。

    只有满足结构、范围和风控的 Qwen 建议才可替换基线；否则回退基线并写原因。
    """
    try:
        if advice.get("action") == "choose_info" and "index" in proposal:
            idx = _integer(advice.get("index"), '选项')
            valid = [o["index"] for o in state.get("options") or []]
            if idx in valid and idx == int(proposal["index"]):
                return {"index": idx}, "Qwen与基线一致，采纳"
            if idx in valid:
                return {"index": proposal['index']}, "Qwen选择合法但不同于基线；保留基线以防上下文误读"
            return {"index": proposal.get("index")}, f"Qwen索引{idx}不合法，回退基线"
        if advice.get("action") == "bid" and "amount" in proposal:
            amount = _integer(advice.get("amount"), '报价')
            base = int(proposal["amount"])
            if amount < 0 or amount > int(proposal["cap"]):
                return {"amount": base}, f"Qwen建议{amount}越硬帽{proposal['cap']}，拒绝并回退基线"
            if amount == 0:
                return {"amount": 0}, "Qwen建议0（放弃本轮）；允许"
            # 初版对齐：只接受围绕基线的有限偏差，防止模型凭空放大。
            if 0.75 * base <= amount <= 1.15 * base:
                return {"amount": amount}, "Qwen建议在基线±保守带宽且不越硬帽，采纳"
            return {"amount": base}, f"Qwen建议{amount}偏离基线{base}过大，回退基线"
    except Exception as exc:
        return ({"index": proposal.get("index")} if proposal.get("index") is not None else {"amount": proposal.get("amount")}), \
               f"Qwen建议格式无法解析({exc})，回退基线"
    return ({"index": proposal.get("index")} if proposal.get("index") is not None else {"amount": proposal.get("amount")}), \
           "Qwen未给出可执行动作，回退基线"


def params_dict(params: StrategyParams | None = None) -> dict[str, Any]:
    return asdict(params or StrategyParams())
