"""对局中的只读恢复；计时使用单调时钟，只有明确的提醒关闭与本轮放弃可以例外输入。"""
from __future__ import annotations

import time
from .bridge import BridgePaused
from .lobby import HALL_RECT, identity


class Window:
    def __init__(self, seconds, cause):
        self.start=time.monotonic()
        self.limit=seconds
        self.cause=cause

    def elapsed(self):
        return time.monotonic()-self.start

    def expired(self):
        return self.elapsed() >= self.limit

    def pause(self):
        time.sleep(max(0,min(.25,self.limit-self.elapsed())))


def input_guard(layout, bridge):
    if layout.paused_at():
        raise BridgePaused('STOP')
    rect=bridge.ping().get('rect')
    if tuple(rect or ()) != HALL_RECT:
        raise RuntimeError('窗口位置变化，禁止发送输入')
    if layout.paused_at():
        raise BridgePaused('STOP')


def clear_notice(first, read, layout, bridge, log, window, latch, expected_round=None):
    """不能只凭红色点叉。图形和文字同时识别才可点一次，复核失败不再点。"""
    frame=first
    page=first.get('screen')
    log('notice_detected',{'round':expected_round,'screen':page,'timeout':window.limit})
    while not window.expired():
        if layout.paused_at():
            raise BridgePaused('STOP')
        if frame.get('screen') in ('settlement','banner'):
            return frame
        if frame.get('screen')!=page:
            break
        funds=first.get('funds')
        stable=funds is not None and frame.get('funds')==funds
        if page=='hall':
            stable=stable and identity(first) is not None and identity(first)==identity(frame)
        else:
            stable=(stable and page in ('choice','bidding','preview') and expected_round in range(1,6)
                    and first.get('timer') is not None and frame.get('timer') is not None
                    and 4<=frame['timer']<=first['timer']+1 and frame.get('_deadline',float('inf'))>time.monotonic()+3)
        if not frame.get('notice_present'):
            if stable and (page=='hall' or frame.get('round')==expected_round):
                log('notice_verified',{'round':expected_round,'elapsed':round(window.elapsed(),2)})
                return frame
            if frame.get('round') not in (None,expected_round):
                break
        elif stable and frame.get('notice_close') and not latch.get('clicked'):
            x,y=frame['notice_close']
            if abs(x-2372)<=10 and abs(y-287)<=10:
                input_guard(layout,bridge)
                if window.expired() or frame.get('_deadline',float('inf'))<=time.monotonic()+3:
                    break
                latch['clicked']=True
                log('notice_close_once',{'round':expected_round,'local':[x,y]})
                bridge.click(*bridge.to_screen(x,y))
        window.pause()
        if window.expired():
            break
        frame=read()
    log('notice_unverified',{'round':expected_round,'elapsed':round(window.elapsed(),2)})
    return None


def trusted_personal(state):
    return (state.get('screen')=='bidding' and state.get('personal_ready') is True
            and not state.get('notice_present') and not state.get('options'))


def try_pass(player, rnd, previous):
    """放弃不是输入数字0。两次独立核验后只允许确认“本回合竞拍”。"""
    mem=player.memory
    if (not previous or not trusted_personal(previous) or previous.get('round')!=rnd
            or not previous.get('pass_button') or player._remaining(previous)<7
            or mem.get('panel_started') or mem.get('awaiting_confirmation')
            or mem.get('pass_requested')==rnd or mem.get('choice_verified')!=rnd):
        return False
    fresh=player._read_frame('pass_check')
    if (not trusted_personal(fresh) or not player._same_turn(previous,fresh)
            or fresh.get('funds')!=mem.get('entry_funds')
            or not fresh.get('pass_button') or player._remaining(fresh)<6):
        return False
    x,y=fresh['pass_button']
    if abs(x-2244)>85 or abs(y-1648)>50:
        return False
    input_guard(player.layout,player.bridge)
    player._check_input(fresh,6)
    mem['pass_requested']=rnd
    player.log('pass_requested',{'round':rnd,'local':[x,y]})
    player._local_click((x,y))
    time.sleep(.25)
    dialog=player._read_frame('pass_dialog')
    if dialog.get('screen')!='pass_dialog' or dialog.get('notice_present') or not dialog.get('pass_confirm'):
        return False
    x,y=dialog['pass_confirm']
    if abs(x-1983)>85 or abs(y-1243)>50 or player._remaining(fresh)<3:
        return False
    input_guard(player.layout,player.bridge)
    player._check_input(fresh,3)
    player._local_click((x,y))
    time.sleep(.25)
    after=player._read_frame('pass_receipt')
    ok=(after.get('screen')=='bidding' and not after.get('notice_present') and player._same_turn(fresh,after)
        and after.get('pass_zero') is True and not after.get('pass_button'))
    player.log('pass_receipt',{'round':rnd,'verified':ok,'screen':after.get('screen')})
    return ok
