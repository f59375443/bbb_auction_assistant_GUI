"""同额快速揭价的只读补充证据。不发送输入，不从赢家或结算金额反推回执。"""
from __future__ import annotations

import re
from .vision import normalize, _panel_short_bounds


def _tokens(state, left, top, right, bottom):
    for item in state.get('ocr') or ():
        box=item.get('box') or ()
        if len(box)!=4:
            continue
        x,y,u,v=box
        if left <= (x+u)/2 <= right and top <= (y+v)/2 <= bottom:
            yield normalize(item.get('text','')),item.get('conf',0),box


def _button(state):
    hits=list(_tokens(state,2700,1580,3030,1720))
    if len(hits)!=1 or hits[0][1]<.95:
        return None
    return hits[0][0]


def _hammer(path, y):
    """实拍揭价行左侧的橙色槌头/槌柄与底座，排除历史格或单独皇冠。"""
    import numpy as np
    from PIL import Image
    try:
        with Image.open(path) as image:
            if image.size!=(3206,1840):
                return False
            a=np.asarray(image.crop((300,y+90,455,y+245)).convert('RGB'),dtype=np.int16)
    except (OSError,ValueError,TypeError,AttributeError):
        return False
    r,g,b=a.transpose(2,0,1)
    mask=(r-g>27)&(g-b>11)&(r>165)&(g<195)
    # 背景只有轻微色差；揭价动画中槌头会有少量横向移动。
    return bool(900<=mask.sum()<=5200 and mask[26:112,12:150].sum()>=750
                and mask[104:145,10:127].sum()>=260)


def prepare_receipt(before, typed, amount, rnd, owner):
    """只为本次精确金额核验成功且右下原按钮是出价的请求留下前态。"""
    if not owner or not typed or not before.get('run_id') or not before.get('funds'):
        return None
    if (before.get('screen')!='bidding' or before.get('round')!=rnd or not before.get('timer')
            or typed.get('screen')!='bid_panel' or typed.get('panel_amount')!=amount
            or typed.get('panel_check')=='conflict' or typed.get('run_id')!=before['run_id']
            or typed.get('funds')!=before['funds'] or before.get('notice_present') or typed.get('notice_present')
            or _button(before)!='出价' or _button(typed)!='出价'
            or not before.get('image') or not typed.get('image') or before['image']==typed['image']):
        return None
    name,y=owner
    if not any(t=='出价中' and conf>=.90 for t,conf,_ in _tokens(before,685,y-10,995,y+70)):
        return None
    return dict(run_id=before['run_id'],funds=before['funds'],amount=amount,round=rnd,
                name=name,y=y,images=(before['image'],typed['image']))


def rapid_receipt(awaiting, frame, owner):
    pre=awaiting.get('pre_receipt')
    if not pre or not owner or frame.get('timer') is not None or frame.get('screen')!='bidding':
        return False
    name,y=owner
    if (frame.get('round')!=pre['round'] or awaiting.get('round')!=pre['round']
            or awaiting.get('amount')!=pre['amount'] or frame.get('run_id')!=pre['run_id']
            or frame.get('funds')!=pre['funds'] or frame.get('notice_present') or frame.get('options')
            or frame.get('pass_button') or frame.get('pass_zero') or frame.get('panel_amount') is not None
            or not frame.get('image') or frame['image'] in pre['images']
            or name!=pre['name'] or abs(y-pre['y'])>18):
        return False
    label=_button(frame)
    limits=_panel_short_bounds(label or '')
    if not limits or not limits[0]<=pre['amount']<limits[1]:
        return False
    if any('出价中' in t or '情报选择中' in t for t,_,_ in _tokens(frame,680,y-10,1000,y+70)):
        return False
    row=[it for it in _tokens(frame,285,y+62,1000,y+250) if re.search(r'\d',it[0])]
    if len(row)!=1:
        return False
    text,conf,(x,top,_,bottom)=row[0]
    height=bottom-top
    return (text==label and conf>=.95 and 370<=x<=500 and height>=65 and _hammer(frame['image'],y))
