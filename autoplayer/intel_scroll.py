"""只识别右侧扫描后中栏被带动一个刻度的情况。图像匹配永远不产生报价授权。"""
from __future__ import annotations

from .recovery import trusted_personal


def refresh_issue(before, frame):
    if frame.get('notice_present'):
        return 'bid_refresh_notice'
    if frame.get('screen') != 'bidding' or frame.get('options'):
        return 'bid_refresh_screen_changed'
    if frame.get('round') is not None and frame['round'] != before.get('round'):
        return 'bid_turn_changed'
    if frame.get('funds') is not None and frame['funds'] != before.get('funds'):
        return 'bid_refresh_funds_changed'
    if frame.get('timer') is not None and (frame['timer'] <= 0 or frame['timer'] > before['timer']+1):
        return 'bid_refresh_timer_changed'
    for key in ('round', 'funds', 'timer'):
        if frame.get(key) is None:
            return 'bid_refresh_missing_' + key
    if not frame.get('range') and not frame.get('range_unknown'):
        return 'bid_refresh_missing_range'
    if before.get('range') != frame.get('range') or bool(before.get('range_open')) != bool(frame.get('range_open')):
        return 'bid_refresh_range_changed'
    if before.get('personal_ready') and not trusted_personal(frame):
        return 'bid_refresh_missing_personal'
    return None


def card_displacement(before, frame):
    """两个互不重叠的模板（个人及公共卡），返回向上位移量；低纹理或非刚性位移拒绝。"""
    import cv2
    import numpy as np
    from PIL import Image

    def read(state):
        with Image.open(state['image']) as image:
            if image.size != (3206,1840):
                raise ValueError('layout')
            return np.asarray(image.crop((1070,240,1830,1400)).convert('L'))

    try:
        original, actual = read(before),read(frame)
    except (KeyError,TypeError,OSError,ValueError):
        return None
    offsets=[]
    for y in (175,467):
        template=original[y:y+229,55:746]
        if template.std()<15:
            return None
        # 只在原卡上方约一格以内搜寻，不匹配更下方的历史卡片。
        region=actual[y-156:y+233,51:750]
        _,score,_,(x0,y0)=cv2.minMaxLoc(cv2.matchTemplate(region,template,cv2.TM_CCOEFF_NORMED))
        if score<.985 or abs(x0-4)>2:
            return None
        offsets.append(156-y0)
    return offsets[0] if abs(offsets[0]-offsets[1])<=2 else None


def compatible(before, frame, memory):
    rnd=before.get('round')
    return bool(rnd in range(1,6) and rnd==memory.get('control_round')==memory.get('choice_verified')
                and memory.get('pending_bid') and not memory.get('panel_started')
                and not memory.get('awaiting_confirmation') and not memory.get('settle_only')
                and memory.get('submitted_round')!=rnd and memory.get('pass_requested')!=rnd
                and memory.get('skip_round')!=rnd and (memory.get('choice_request') or {}).get('round')==rnd
                and trusted_personal(before) and before.get('pass_button') and frame.get('pass_button')
                and not frame.get('pass_zero') and frame.get('screen')=='bidding' and not frame.get('options')
                and not frame.get('notice_present') and 'panel_amount' not in frame
                and before.get('run_id') and before['run_id']==frame.get('run_id')
                and before.get('venue')==frame.get('venue') and before.get('partner')==frame.get('partner')
                and before.get('funds') and before['funds']==frame.get('funds')==memory.get('entry_funds')
                and before.get('range') and before['range']==frame.get('range')
                and not any(s.get('range_unknown') or s.get('range_open') for s in (before,frame))
                and frame.get('timer') and 0<frame['timer']<=before['timer']
                and all('_deadline' in s for s in (before,frame))
                and abs(before['_deadline']-frame['_deadline'])<=3)


def displaced(before, frame, memory):
    if frame.get('round') is not None or frame.get('personal_ready') or not compatible(before,frame,memory):
        return False
    # 必须能看到个人卡标题移到原轮次位置，而非单纯标题 OCR 缺失。
    def personal_at(s,y):
        for it in s.get('ocr') or []:
            if it.get('text','').strip()!='个人情报' or it.get('conf',0)<.94 or not it.get('box'):
                continue
            x,top,right,bottom=it['box']
            if 1250<=(x+right)/2<=1630 and abs(top-y)<=20:
                return True
        return False
    if not personal_at(before,406) or not personal_at(frame,281):
        return False
    shift=card_displacement(before,frame)
    return shift is not None and 119<=shift<=131


def stationary_board(first, second):
    """比较扫完以后的两帧；不能要求扫前顶端与扫后底端相同。"""
    from PIL import Image
    import numpy as np
    try:
        crops=[]
        for s in (first,second):
            if (s.get('visual') or {}).get('error'):
                return False
            with Image.open(s['image']) as im:
                if im.size!=(3206,1840):
                    return False
                crops.append(np.asarray(im.crop((1940,375,3140,1510)).convert('L'),dtype=np.int16))
        if min(x.std() for x in crops)<6:
            return False
        diff=np.abs(crops[0]-crops[1])
        return bool(diff.mean()<=1.2 and (diff>24).mean()<=.006)
    except (OSError,KeyError,TypeError,ValueError):
        return False
