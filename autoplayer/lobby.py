"""大厅区域识别。只允许点击当前帧已读到的场地标题，不使用猜测坐标。"""
from __future__ import annotations

import re
from decimal import Decimal
from .strategy import ENTRY_FEES

PARTNERS = ('松雀','灯','瑟莉姆','游云','科拉莉')
PREFERENCE = ('游云','瑟莉姆','灯','松雀')
HALL_RECT = (317,160,3523,2000)
LABELS = {'跳蚤市场':(540,1350), '安禾信拍':(1165,1145), '奇珍之夜':(1970,990)}


def lobby_fields(items):
    """3206×1840：三块场地牌同时存在，用右边的入场消耗判定选中场地。"""
    def region(x0,y0,x1,y1,confidence=.90):
        return [it for it in items if it['conf'] >= confidence and x0 <= it['cx'] <= x1
                and y0 <= it['cy'] <= y1]

    def unique(seq):
        vals = set(seq)
        return next(iter(vals)) if len(vals)==1 else None

    right = region(2400,1440,3195,1610)
    fees = {amount:name for name,amount in ENTRY_FEES.items()}
    fee = unique(int(it['norm'].replace(',','')) for it in right
                 if it['cx']>2850 and re.fullmatch(r'(?:5,?000|[12]0,?000)',it['norm']))
    venue = fees.get(fee) if any('入场消耗' in it['norm'] for it in right) else None
    names=[]
    for it in region(2510,610,3050,790,.75):
        name=it['norm'].strip('「」')
        if name in ('克拉丽','克拉莉','科拉丽'):
            name='科拉莉'
        if name in PARTNERS and (it['conf']>=.90 or (name=='灯' and any('灯下无影' in i['norm'] for i in region(2400,1180,3100,1330)))):
            names.append(name)
    partner = unique(names)
    labels = {}
    for name,(x,y) in LABELS.items():
        hits = [it for it in region(x-160,y-90,x+160,y+90) if it['norm']==name]
        locked=any('解锁' in it['norm'] or '锁定' in it['norm'] for it in region(x-350,y-40,x+350,y+145,.70))
        if len(hits)==1 and not locked:
            labels[name]=[round(hits[0]['cx']),round(hits[0]['cy'])]
    starts = [it for it in region(2560,1630,3080,1770) if it['norm']=='开始匹配']
    start = [round(starts[0]['cx']),round(starts[0]['cy'])] if len(starts)==1 else None
    balances = []
    for it in region(2660,232,3205,355):
        text = it['norm']
        if re.fullmatch(r'\d{1,7}(?:\.\d{1,4})?万',text):
            balances.append(int(Decimal(text[:-1])*10000))
        elif re.fullmatch(r'\d{1,10}|\d{1,3}(?:,\d{3}){1,3}',text):
            balances.append(int(text.replace(',','')))
    return {'hall_venue':venue, 'hall_partner':partner, 'hall_fee':fee,
            'hall_balance':unique(balances), 'hall_labels':labels, 'hall_start':start}


def switch_icon(path):
    """只在大厅搭档名右侧找到成对反向弯箭头时返回实际图标中心。"""
    from PIL import Image
    import numpy as np
    import cv2
    try:
        with Image.open(path) as im:
            if im.size!=(3206,1840):
                return None
            r,g,b=np.asarray(im.crop((3042,625,3172,755)).convert('RGB')).transpose(2,0,1)
    except OSError:
        return None
    mask=((r>225)&(g>210)&(b>150)).astype('uint8')
    parts=sorted([p for p in cv2.connectedComponentsWithStats(mask)[2][1:].tolist() if p[-1]>250])
    if len(parts)!=2:
        return None
    for (x,y,w,h,n),(tx,ty) in zip(parts,[(26,37),(62,48)]):
        if abs(x-tx)>8 or abs(y-ty)>8 or not (32<=w<=47 and 40<=h<=56 and 460<n<960):
            return None
    return [3042+(parts[0][0]+parts[1][0]+parts[1][2])//2,625+(parts[0][1]+parts[1][1]+parts[1][3])//2]


def partner_menu(path,items):
    """技能+名字确认已解锁；绿色勾为当前装备，金边才表示准备确认的目标。"""
    from PIL import Image
    import numpy as np
    def at(text,x,y):
        matches=[it for it in items if it['norm']==text and it['conf']>=.90 and abs(it['cx']-x)<110 and abs(it['cy']-y)<65]
        return [round(matches[0]['cx']),round(matches[0]['cy'])] if len(matches)==1 else None
    if not at('竞拍搭档',1600,118):
        return None
    result={'screen':'partner_menu','cards':{},'partner_ok':at('确定',1603,1674),'partner_back':at('返回',311,118)}
    try:
        with Image.open(path) as im:
            if im.size!=(3206,1840):
                return result
            img=np.asarray(im.convert('RGB'),dtype=np.int16)
    except OSError:
        return result
    gold=[];equipped=[]
    skills=('掐指一算','灯下无影','揭示本场价值最高','同类项合并','越拍越富')
    for j,name in enumerate(PARTNERS):
        x=332+j*635
        labels=[it for it in items if abs(it['cx']-x)<95 and abs(it['cy']-1400)<60
                and it['norm'].strip('「」')==name and it['conf']>=(.74 if name=='灯' else .90)]
        texts=''.join(it['norm'] for it in items if abs(it['cx']-x)<295 and 1050<=it['cy']<=1350 and it['conf']>=.85)
        locked=any(abs(it['cx']-x)<295 and 300<=it['cy']<=1440 and it['conf']>=.70
                   and re.search(r'解锁|锁定|未开放|未获得|未拥有|\d+\s*/\s*\d+',it['norm']) for it in items)
        if len(labels)==1 and skills[j] in texts and name in PREFERENCE and not locked:
            result['cards'][name]=[round(labels[0]['cx']),round(labels[0]['cy'])]
        if all((img[y:y+45,x-215:x+210,0]>235).sum()>2700 for y in (225,1440)):
            gold.append(name)
        r,g,b=img[252:360,x+193:x+301].transpose(2,0,1)
        if ((g-r>36)&(g-b>40)&(g>165)).sum()>4800 and ((r>230)&(g>220)&(b>165)).sum()>700:
            equipped.append(name)
    result.update(highlight=gold[0] if len(gold)==1 else None,equipped=equipped[0] if len(equipped)==1 else None)
    return result


def table_partner(items):
    hits = {it['norm'] for it in items if it['conf']>=.94 and 1170<=it['cx']<=1820
            and 360<=it['cy']<=1520 and it['norm'] in PARTNERS}
    return next(iter(hits)) if len(hits)==1 else None


def identity(state):
    venue,partner,balance = (state.get(k) for k in ('hall_venue','hall_partner','hall_balance'))
    if (state.get('screen') != 'hall' or not state.get('hall_start') or venue not in ENTRY_FEES
            or venue not in state.get('hall_labels',{}) or state.get('hall_fee') != ENTRY_FEES[venue]
            or partner not in PARTNERS or type(balance) is not int or balance < 0):
        return None
    return venue, partner, balance
