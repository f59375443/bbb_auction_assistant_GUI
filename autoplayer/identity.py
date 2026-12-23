"""显式别名优先，否则由用户确认本次任务的大厅昵称。不写入配置或环境。"""
import os
import re
from contextvars import ContextVar
from contextlib import contextmanager

_confirmed=ContextVar('confirmed_lobby_nickname',default=None)


def _key(value):
    return re.sub(r'\s+', '', value or '').casefold()


def manual_aliases():
    return frozenset(key for key in map(_key,os.environ.get('AUCTION_PLAYER_ALIASES','').split('|')) if key)


def aliases():
    name=_confirmed.get()
    return manual_aliases() or (frozenset([name]) if name else frozenset())


@contextmanager
def identity_scope():
    token=_confirmed.set(None)
    try:
        yield
    finally:
        _confirmed.reset(token)


def lobby_nickname(state):
    """3206×1840 大厅。姓名和总资金标签须左对齐且位于相邻两行。"""
    from .lobby import identity
    if (not identity(state) or state.get('notice_present') or state.get('matching')
            or state.get('funds')!=state.get('hall_balance')):
        return None
    names=[];anchors=[]
    for item in state.get('ocr') or ():
        box=item.get('box') or ()
        if len(box)!=4:
            continue
        x,y,u,v=box
        if 2400<=(x+u)/2<=3206 and 55<=(y+v)/2<=162:
            names.append(item)
        if _key(item.get('text'))=='总资金' and 2490<=x<=2920 and 170<=(y+v)/2<=236:
            anchors.append(item)
    if len(names)!=1 or len(anchors)!=1:
        return None
    name,anchor=names[0],anchors[0]
    x,y,u,v=name['box'];ax,ay,au,av=anchor['box']
    raw=name.get('text') or ''
    if not (name.get('conf',0)>=.96 and anchor.get('conf',0)>=.95
            and 2460<=x<u<=3190 and 60<=y<v<=166 and 38<=v-y<=91
            and 155<=ay<av<=246 and 80<=au-ax<=205 and 8<=ay-v<=74
            and abs(ax-x)<=40 and 65<=((ay+av)-(y+v))/2<=116
            and raw.isprintable() and 1<=len(raw.strip())<=24
            and _key(raw) not in ('总资金','排行榜','开始匹配','返回','入场消耗','我的资金')
            and not re.fullmatch(r'[\d,.，]+万?',_key(raw))):
        return None
    return raw.strip()


def verify_identity(state):
    expected=_confirmed.get()
    if expected and _key(lobby_nickname(state))!=expected:
        raise RuntimeError('大厅昵称已变化或无法复核；已取消后续操作。')


def confirm_identity(initial,read_again):
    from .lobby import identity
    candidate=lobby_nickname(initial)
    if not candidate:
        raise RuntimeError('无法唯一核验大厅右上角昵称，已取消。请核对大厅或手动设置 AUCTION_PLAYER_ALIASES。')
    try:
        answer=input(f'识别到昵称：【{candidate}】。是否作为本次任务昵称？[y/N]：')
    except EOFError:
        answer=''
    if answer.strip().casefold() not in ('y','yes','是','确认'):
        raise RuntimeError('未确认昵称，已取消，未发送游戏输入。')
    fresh=read_again()
    if (not initial.get('image') or not fresh.get('image') or initial['image']==fresh['image']
            or identity(initial)!=identity(fresh) or _key(lobby_nickname(fresh))!=_key(candidate)):
        raise RuntimeError('确认后大厅信息或昵称不一致，已取消，未发送游戏输入。')
    _confirmed.set(_key(candidate))
    return fresh


def require_aliases():
    if not aliases():
        raise RuntimeError('未设置当前玩家的 AUCTION_PLAYER_ALIASES，已取消，不会匹配或发出输入。')


def owner_box(state, *, minimum):
    allowed=aliases()
    hits=[]
    for it in state.get('ocr') or ():
        box=it.get('box') or []
        if len(box)!=4 or not (240<=box[0]<650 and 240<=box[1]<=1220) or it.get('conf',0)<minimum:
            continue
        key=_key(it.get('text'))
        if key and key in allowed:
            hits.append((key,box))
    return hits[0] if len(hits)==1 else None
