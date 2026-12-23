"""用户确认一次后按指定条件运行；每局重识别、重建记忆，不补发未确认的动作。"""
from __future__ import annotations

import time

from .bridge import Bridge, BridgePaused
from .identity import aliases, confirm_identity, identity_scope, require_aliases, verify_identity
from .deployment import resolve_layout
from .lobby import HALL_RECT, identity, PREFERENCE, PARTNERS
from .player import AutoPlayer
from .presets import make_strategy_params
from .strategy import ENTRY_FEES
from .vision import parse_state
from .recovery import Window, clear_notice, input_guard

MAX_GAMES = 100


def _check(layout):
    if layout.paused_at():
        raise BridgePaused('已暂停')
    if resolve_layout() != layout:
        raise RuntimeError('运行目录已变化，已停止')


def read_lobby(layout, bridge, *, readonly=False):
    _check(layout)
    status = bridge.ping()
    if not status.get('ok') or tuple(status.get('rect') or ()) != HALL_RECT:
        raise RuntimeError('窗口位置或尺寸不符，不执行点击')
    def read():
        _check(layout)
        return parse_state(bridge.shot(f'lobby_{time.time_ns()}'))
    state = read()
    _check(layout)
    if state.get('notice_present'):
        if readonly:
            raise RuntimeError('大厅有遮挡，自动确认昵称前不会关闭提示或点击。请清理画面后重试。')
        if not hasattr(bridge,'notice_latch'):
            bridge.notice_latch={}
        state=clear_notice(state,read,layout,bridge,lambda k,d:print(k,d,flush=True),
                           Window(layout.error_wait_timeout,'lobby_notice'),bridge.notice_latch)
        if state is None:
            raise RuntimeError('大厅时长提示未核验，未点击匹配，不再尝试关闭。')
    _check(layout)
    if not identity(state):
        raise RuntimeError('请停在游戏大厅；未同时确认场地、入场费、搭档、余额和开始匹配按钮')
    verify_identity(state)
    return state


def choose_lobby(layout, bridge, state, requested=None):
    """尝试更高场一次。未切换时必须再读到稳定的原大厅，禁止盲点。"""
    current, partner, balance = identity(state)
    ranking = [requested] if requested else sorted(ENTRY_FEES,key=ENTRY_FEES.get,reverse=True)
    for venue in ranking:
        if balance <= ENTRY_FEES[venue]:
            continue
        if venue == current:
            return state
        if venue=='奇珍之夜' and balance<5_000_000:
            continue
        point = state['hall_labels'].get(venue)
        if not point:
            continue
        _check(layout)
        print(f'尝试选择 {venue}，等待入场费复核…',flush=True)
        bridge.click(*bridge.to_screen(*point))
        time.sleep(.65)
        for attempt in range(2):
            state = read_lobby(layout,bridge)
            actual, name, funds = identity(state)
            if name not in PARTNERS or funds != balance or actual not in (current,venue):
                raise RuntimeError('切场后搭档、余额或场地与预期不符，未开始匹配')
            if name != partner:
                print(f'切场后搭档变为{name}，将重新验证可用卡片。',flush=True)
                partner=name
            if actual == venue:
                return state
            if not attempt:
                time.sleep(.35)
    raise RuntimeError('没有可确认且能支付入场费的场地')


def choose_partner(layout,bridge,state):
    venue,current,balance=identity(state)
    if current==PREFERENCE[0]:
        return state
    point=state.get('partner_switch')
    if not point:
        if current not in PREFERENCE:
            raise RuntimeError('无合格搭档：无法核验切换图标，拒绝使用科拉莉')
        print('未见可靠的切换图标，仅保留当前已确认搭档：',current,flush=True)
        return state
    def click(xy):
        _check(layout)
        input_guard(layout,bridge)
        bridge.click(*bridge.to_screen(*xy))
        time.sleep(.5)
    def read_cards():
        _check(layout)
        s=parse_state(bridge.shot(f'partner_{time.time_ns()}'))
        if (s.get('screen')!='partner_menu' or s.get('notice_present') or s.get('equipped')!=current
                or not s.get('partner_ok') or not s.get('partner_back')):
            raise RuntimeError('无合格搭档：搭档菜单或原搭档勾选状态未核实，不匹配')
        return s
    click(point)
    menu=read_cards()
    eligible=[name for name in PREFERENCE if name in menu['cards'] or name==current]
    if not eligible:
        raise RuntimeError('无合格搭档：没有识别到已解锁的情报搭档')
    target=eligible[0]
    if target==current:
        click(menu['partner_back'])
    else:
        print(f'搭档选择：{current} → {target}',flush=True)
        click(menu['cards'][target])
        check=read_cards()
        if check.get('highlight')!=target or target not in check['cards']:
            raise RuntimeError('无合格搭档：未核实目标金框，未确认或入场')
        click(check['partner_ok'])
    fresh=read_lobby(layout,bridge)
    if identity(fresh)!=(venue,target,balance):
        raise RuntimeError('切换后大厅的场地、搭档或余额不一致，未开始匹配')
    return fresh


@identity_scope()
def run_series(layout, count=1, target=None, *, cli=None):
    if type(count) is not int or not 1 <= count <= MAX_GAMES:
        raise ValueError(f'局数应为 1 至 {MAX_GAMES}')
    if target is not None and (type(target) is not int or target<=0):
        raise ValueError('目标必须为正整数余额')
    limit = MAX_GAMES if target is not None else count
    done = 0
    partial = 0
    balance = None
    def finish(status):
        return {'status':status, 'completed_games':done,'games_with_skips':partial,
                'settled_games':done+partial, 'balance':balance, 'target':target}
    try:
        for i in range(limit):
            _check(layout)
            bridge = Bridge()
            if aliases():
                state=read_lobby(layout,bridge)
            else:
                def read_only():
                    return read_lobby(layout,bridge,readonly=True)
                state=confirm_identity(read_only(),read_only)
            _check(layout)
            require_aliases()
            _, partner, balance = identity(state)
            if target is not None and balance >= target:
                return finish('target_reached')
            state = choose_lobby(layout,bridge,state,getattr(cli,'venue',None))
            state = choose_partner(layout,bridge,state)
            selected = identity(state)
            venue,partner,balance = selected
            if partner not in PREFERENCE or getattr(cli,'partner',None) not in (None,partner):
                raise RuntimeError(f'无合格搭档：实际为{partner}，未开始匹配')
            params = make_strategy_params('auto',venue,partner)
            if cli is not None:
                if cli.absolute_cap is not None:
                    if cli.absolute_cap < 0:
                        raise ValueError('出价上限不可为负数')
                    params.absolute_cap = min(params.absolute_cap,cli.absolute_cap or params.absolute_cap)
                if cli.entry_probe is not None:
                    params.entry_probe = cli.entry_probe
                if cli.uncertainty_weight is not None:
                    params.uncertainty_weight = cli.uncertainty_weight
            print(f'第{i+1}局 | {venue} | {partner} | 余额 {balance:,} | 上限 {params.absolute_cap:,}',flush=True)
            _check(layout)
            player = AutoPlayer(params, venue=venue,partner=partner,expected_lobby=selected,
                                preview_info=not getattr(cli,'no_preview',False),
                                use_qwen=getattr(cli,'use_qwen',False),qwen_timeout=getattr(cli,'qwen_timeout',2.5),
                                exit_hall=not getattr(cli,'no_exit',False))
            if isinstance(getattr(bridge,'notice_latch',None),dict):
                player.memory['notice_latch']=bridge.notice_latch
            player.log('series',{'index':i+1,'limit':limit,'target':target,'balance':balance})
            result = player.play_one()
            print('本局结果：',result,'日志：',player.run_dir,flush=True)
            if result.get('status')=='completed_with_skips':
                if result.get('hall_screen')!='hall' or not isinstance(result.get('result'),dict):
                    return finish('stopped_hall_return_unverified')
                partial += 1
            elif result.get('status')!='completed':
                return finish(result.get('status','incomplete'))
            elif player.memory['bids_confirmed'] != player.memory['bids_attempted'] or not player.memory['bids_confirmed']:
                return finish('stopped_receipt_missing')
            else:
                done += 1
            if cli is not None:
                return result
            balance = result.get('hall_funds')
            if type(balance) is not int or balance < 0:
                return finish('stopped_hall_balance_missing')
            # 大厅以万显示，结算页有时能拿到被大厅截去的末两位。
            exact = result.get('funds')
            if type(exact) is int and balance <= exact < balance + 100:
                balance = exact
            if target is not None and balance >= target:
                return finish('target_reached')
            if done+partial < limit:
                _check(layout)
                time.sleep(.8)
        return finish('target_limit' if target is not None else 'completed_with_skips' if partial else 'completed')
    except BridgePaused:
        return finish('stopped_by_flag')
