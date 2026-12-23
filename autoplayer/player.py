# -*- coding: utf-8 -*-
"""本地自动玩家：截图→OCR→状态机→策略→管理员桥输入。

单局执行器。菜单确认或 `play --yes` 后由调度器选场；按可用卡片核验搭档。
"""
from __future__ import annotations

import argparse
from autoplayer.identity import owner_box, verify_identity
from copy import deepcopy
import json
import re
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from autoplayer.bridge import Bridge, BridgeError, BridgePaused
from autoplayer.deployment import BUILD, resolve_layout
from autoplayer.recovery import Window, clear_notice, trusted_personal, try_pass, input_guard
from autoplayer.intel_scroll import refresh_issue, compatible, displaced, stationary_board, card_displacement
from autoplayer.receipt import prepare_receipt, rapid_receipt
from autoplayer.lobby import identity, HALL_RECT
from autoplayer.vision import parse_state, state_text, normalize
from autoplayer.strategy import StrategyParams, choose_info, decide_bid, guard_advice, params_dict, ENTRY_FEES
from autoplayer.qwen_advisor import QwenAdvisor
from autoplayer.presets import make_strategy_params, active_params
from autoplayer.vision import analyze_board
from autoplayer.board_scan import merge_visual, thumb as board_thumb, diff as board_diff

# 管理员桥的物理屏幕坐标（历史多次实测；窗口 rect=(317,160)-(3523,2000)）
START = (3112, 1873)
CONFIRM_INFO = (1920, 1868)
OPEN_BID = (3116, 1856)
TYPE_CONFIRM = (1920, 1800)
CLICK_BLANK = (1600, 1700)


def reconcile_settlement(result, after_entry, after_settlement, venue, last_confirmed):
    """保留原始 OCR；只在余额差与规则吻合时补回分红，不把赢家收益算作我方分红。"""
    data = dict(result or {})
    price, value = data.get('price'), data.get('value')
    if not all(type(x) is int for x in (price,value,after_entry,after_settlement)) or venue not in ENTRY_FEES:
        data['account_check']='missing_inputs'
        return data
    delta = after_settlement - after_entry
    data.update(after_entry=after_entry, balance_delta=delta, net_after_fee=delta-ENTRY_FEES[venue],
                dividend_ocr=data.get('dividend'))
    if last_confirmed == price and delta == value-price:
        data.update(account_check='winner_balance', dividend=None, dividend_source='own_bid')
    elif delta >= 0 and abs(delta-max(0,price-value)//4) <= 1:
        if data.get('dividend') != delta:
            data.update(dividend=delta,dividend_source='verified_balance',account_check='corrected_by_balance')
        else:
            data['account_check']='matched'
    else:
        data.update(account_check='review',dividend=None,dividend_source='conflict')
    return data


class _SafeStop(Exception):
    """画面与下一步输入不匹配时中止本局，绝不自动重发。"""


class AutoPlayer:
    def __init__(self, params: StrategyParams | None = None, use_qwen: bool = False,
                 qwen_timeout: float = 2.5, exit_hall: bool = True, venue: str = "安禾信拍",
                 enable_scroll: bool = True, partner: str | None = None, preview_info: bool = True,
                 expected_lobby: tuple | None = None):
        self.bridge = Bridge()
        self.params = params or make_strategy_params('auto',venue,partner or '瑟莉姆')
        self.initial_params = self.params
        self.expected_lobby = expected_lobby
        self.venue = venue
        self.partner = partner or getattr(self.params, "partner", "瑟莉姆")
        self.enable_scroll = enable_scroll
        self.preview_info = preview_info
        self.qwen = QwenAdvisor(enabled=use_qwen, timeout_s=qwen_timeout) if use_qwen else None
        # pending_bid 是动作门闩：只有本进程亲手选卡确认后才置 True；
        # 提交一次报价后立刻置 False。OCR误读回合号绝不能再触发第二次报价。
        self.memory: dict[str, Any] = {"our_last_bid": None, "last_attempt": None, "last_confirmed": None,
                                        "pending_bid": False, "confirmed_history": [],
                                        "control_round": 0, "bids_attempted": 0, "bids_confirmed": 0,
                                        "choice_selected_at": 0.0, "awaiting_confirmation": None}
        self.exit_hall = exit_hall
        self.layout = resolve_layout()
        self.runs = self.layout.control / 'runs'
        self.runs.mkdir(exist_ok=True)
        base_name = time.strftime("run_%Y%m%d_%H%M%S")
        self.run_dir = self.runs / base_name
        suffix = 1
        while self.run_dir.exists():
            suffix += 1
            self.run_dir = self.runs / f"{base_name}_{suffix}"
        self.run_dir.mkdir(parents=True, exist_ok=False)
        self.events = self.run_dir / "events.jsonl"
        self.shot_i = 0
        self.stop_flag = self.layout.stop
        self.log("init", {"params": params_dict(self.params), "use_qwen": use_qwen,
                          'error_wait_timeout':self.layout.error_wait_timeout,
                          "qwen_timeout": qwen_timeout, "exit_hall": exit_hall, "venue": venue,
                          "partner": self.partner, "preview_info": preview_info,
                          "build": BUILD, "runtime": str(self.layout.runtime), "stop_file": str(self.stop_flag)})

    def log(self, kind: str, data: Any) -> None:
        rec = {"ts_local": time.strftime("%Y-%m-%d %H:%M:%S"), "epoch": time.time(), "kind": kind, "data": data}
        with self.events.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")
        print(f"[{rec['ts_local']}] {kind}: {json.dumps(data, ensure_ascii=False, default=str)[:420]}", flush=True)

    def _read_frame(self, prefix: str = "frame") -> dict[str, Any]:
        self.shot_i += 1
        name = f"{self.run_dir.name}_{prefix}_{self.shot_i:03d}"
        started = time.monotonic()
        t0 = time.perf_counter()
        path = self.bridge.shot(name)
        t1 = time.perf_counter()
        state = parse_state(path)
        state['run_id']=self.run_dir.name
        if self.expected_lobby and state.get('table_partner') not in (None,self.partner):
            self.log('partner_mismatch', {'hall':self.partner, 'table':state['table_partner']})
            raise _SafeStop('partner_mismatch')
        if state.get('timer') is not None:
            state['_deadline'] = started + state['timer']
        state["venue"] = self.venue   # 显式传给策略做入场费/分场地校准，不做UI猜测
        state['partner'] = self.partner
        t2 = time.perf_counter()
        # 精简状态落盘（不含过长重复信息）；原始 OCR 保留用于复盘。
        (self.run_dir / f"{name}.state.json").write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
        self.log("state", {"shot": str(path), "screen": state["screen"], "round": state["round"],
                            'notice':bool(state.get('notice_present')), 'personal_ready':state.get('personal_ready'),
                            "timer": state["timer"], "funds": state["funds"], "range": state["range"],
                            "options": [o["title"] for o in state.get("options", [])],
                            "seconds": {"shot": round(t1 - t0, 2), "ocr": round(t2 - t1, 2)}})
        return state

    def _window(self,cause):
        if 'error_window' not in self.memory:
            self.memory['error_window']=Window(self.layout.error_wait_timeout,cause)
            self.log('error_wait',{'round':self.memory.get('control_round'),'reason':cause,
                                   'timeout':self.layout.error_wait_timeout})
        return self.memory['error_window']

    def _recovered(self):
        window=self.memory.pop('error_window',None)
        if window:
            self.log('error_recovered',{'reason':window.cause,'elapsed':round(window.elapsed(),2)})

    def capture(self,prefix='frame'):
        state=self._read_frame(prefix)
        self.memory['last_frame']=state
        if state.get('notice_present') and not self.memory.get('settle_only'):
            if self.memory.get('match_started') and state['screen'] in ('choice','bidding','preview','round_intro'):
                self.memory['entered_table']=True
            rnd=self.memory['control_round']
            if state['screen'] in ('choice','preview') and not self.memory.get('pending_bid'):
                rnd+=1
            window=self._window('play_time_notice')
            new=clear_notice(state,lambda:self._read_frame('notice_check'),self.layout,self.bridge,
                             self.log,window,self.memory.setdefault('notice_latch',{}),max(1,rnd))
            if not new:
                raise _SafeStop('notice_unverified')
            state=new
            self.memory['last_frame']=new
            if window.cause=='play_time_notice':
                self._recovered()
        return state

    def _read_until(self, prefix, predicate, cause):
        """同一问题的所有复核共享首次异常时间；不调用输入方法。"""
        frame=self.capture(prefix)
        while not predicate(frame):
            if frame.get('screen') in ('settlement','banner','hall'):
                raise _SafeStop(cause)
            window=self._window(cause)
            if (window.expired() or self.layout.paused_at() or
                    (frame.get('timer') is not None and self._remaining(frame)<5)):
                raise _SafeStop(cause)
            window.pause()
            if window.expired():
                raise _SafeStop(cause)
            frame=self.capture(prefix+'_recheck')
        if self.memory.get('error_window') and self.memory['error_window'].expired():
            raise _SafeStop(cause)
        self._recovered()
        return frame

    def _wait_error(self, cause, state, reserve=5):
        window=self._window(cause)
        if self.layout.paused_at():
            raise BridgePaused('STOP')
        if window.expired() or (state.get('timer') is not None and self._remaining(state)<reserve):
            raise _SafeStop(cause)
        window.pause()

    def _bid_refresh(self, before, scan):
        """仅中栏两卡精确上移且右板稳定时可回滚一格，所有复核共用15秒预算。"""
        m=self.memory
        rnd=before['round']
        first=None
        moved=False
        window=None
        cause=None
        frame=self.capture('bid_refresh')
        while True:
            if self.layout.paused_at():
                raise BridgePaused('STOP')
            issue=refresh_issue(before,frame)
            if window and window.expired():
                raise _SafeStop(cause)
            if not issue and not moved and first is None:
                self._recovered()
                return frame
            if issue in ('bid_refresh_screen_changed','bid_turn_changed','bid_refresh_funds_changed',
                         'bid_refresh_timer_changed','bid_refresh_range_changed','bid_refresh_notice'):
                m['block_pass_round']=rnd
                self.log('bid_refresh_rejected',{'round':rnd,'reason':issue,'read_round':frame.get('round')})
                raise _SafeStop(issue)
            if not issue:
                shift=card_displacement(before,frame)
                exact=(compatible(before,frame,m) and self._same_turn(before,frame)
                       and shift is not None and abs(shift)<=2 and stationary_board(first,frame)
                       and self._remaining(frame)>=10 and self._remaining(before)>=10
                       and not self._unexpected_history(self._our_amount_values(frame)[0]))
                self.log('intel_reset_check',{'round':rnd,'shift':shift,'verified':exact,'wheel_sent':moved})
                if exact and not window.expired():
                    self._recovered()
                    return frame
                issue='intel_restore_unverified'
            if window is None:
                window=self._window(issue)
            cause=issue if first is None else 'intel_restore_unverified'
            if (self._remaining(before)<10 or window.expired() or
                    (frame.get('timer') is not None and self._remaining(frame)<10)):
                raise _SafeStop(cause)
            if (issue=='bid_refresh_missing_round' and not moved and m.get('intel_reset_round')!=rnd
                    and scan.get('scan_complete') is True and not scan.get('errors')
                    and displaced(before,frame,m)):
                m['block_pass_round']=rnd
                cause='intel_scroll_displaced'
                if first is None:
                    first=frame
                    self.log('intel_scroll_detected',{'round':rnd,'shift':card_displacement(before,frame),
                             'range_same':True,'funds_same':True,'authorization':True,'timer':frame['timer']})
                else:
                    steady=stationary_board(first,frame)
                    time_ok=(frame['timer']<=first['timer'] and self._remaining(frame)>=15
                             and self._remaining(before)>=15 and window.limit-window.elapsed()>=4)
                    own_ok=not self._unexpected_history(self._our_amount_values(frame)[0])
                    self.log('intel_reset_guard',{'round':rnd,'second_shift':card_displacement(before,frame),
                             'board_stable':steady,'time_ok':time_ok,'own_history_ok':own_ok,
                             'deadline_delta':round(frame['_deadline']-before['_deadline'],2),
                             'seconds_left':self._remaining(frame),'min_seconds':15,'max_drift':3})
                    if steady and time_ok and own_ok:
                        input_guard(self.layout,self.bridge)
                        if window.limit-window.elapsed()<3 or min(self._remaining(frame),self._remaining(before))<14:
                            raise _SafeStop(cause)
                        self._check_input(frame,14)
                        m['intel_reset_round']=rnd
                        moved=True
                        x,y=self.bridge.to_screen(1460,880)
                        self.log('intel_reset_once',{'round':rnd,'local':[1460,880],'delta':120,'count':1})
                        self.bridge.wheel(x,y,120,1)
                        time.sleep(.32)
            if not moved:
                window.pause()
            elif cause=='intel_restore_unverified':
                window.pause()
            if window.expired():
                raise _SafeStop(cause)
            frame=self.capture('intel_reset_check' if moved else 'bid_refresh_recheck')

    def _price_with_reread(self,state,rnd,scanned):
        """只重读当前画面，不重复扫描或写入残缺记忆。"""
        original=state
        while True:
            decision=dict(state,round=rnd,partner=self.partner,preview_ocr=self.memory.get('preview_ocr',[]),
                          preview_visual=self.memory.get('preview_visual'))
            if scanned is not None:
                decision['visual']=scanned
            saved={k:deepcopy(v) for k,v in self.memory.items() if k.startswith('_astra') or k=='_paired_floor'}
            try:
                amount,info=self._bid(decision)
            except (ValueError,KeyError) as exc:
                for key in list(self.memory):
                    if key.startswith('_astra') or key=='_paired_floor':
                        self.memory.pop(key)
                self.memory.update(saved)
                self.log('strategy_keyerror' if isinstance(exc,KeyError) else 'strategy_wait',
                         {'round':rnd,'error':str(exc),'timer':self._remaining(state)})
                if isinstance(exc,KeyError):
                    raise _SafeStop('strategy_unavailable') from exc
                self._wait_error('strategy_unavailable',state,10)
                state=self.capture('strategy_recheck')
                if (self.memory['error_window'].expired() or not self._same_turn(original,state)
                        or not trusted_personal(state) or self._unexpected_history(self._our_amount_values(state)[0])):
                    raise _SafeStop('strategy_unavailable')
                continue
            self._recovered()
            return state,amount,info

    def _update_mode(self, state):
        if not self.initial_params.auto_mode:
            return
        previous = self.memory.get('mode_trigger')
        self.params = active_params(self.initial_params,state,self.memory,self.venue,self.partner)
        if not previous and self.memory.get('mode_trigger'):
            self.log('mode_switch', {'round':state.get('round'), 'from':'保守','to':'进取',
                                     'reason':self.memory['mode_trigger'], 'params':params_dict(self.params)})

    def _choose(self, state: dict[str, Any]) -> tuple[int | None, str]:
        self._update_mode(state)
        proposal = choose_info(state, self.params)
        idx = proposal.get("index")
        why = str(proposal.get("reason", ""))
        if idx is None:
            return None, why
        if self.qwen:
            adv, note = self.qwen.advise(state, proposal)
            self.log("qwen_advice", {"note": note, "advice": adv})
            if adv:
                aligned, why2 = guard_advice(adv, proposal, state, self.memory, self.params)
                if aligned.get("index") is not None:
                    idx = int(aligned["index"])
                why += "；" + why2
        return idx, why

    def _bid(self, state: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        self._update_mode(state)
        dec = decide_bid(state, self.memory, self.params)
        proposal = {"amount": dec.amount, "cap": dec.cap}
        why = dec.reason
        final = dec.amount
        if dec.amount <= 0 or dec.cap <= 0:
            # 本地策略认为没有正净值预算：建议放弃本轮。绝不把0变成1。
            return 0, {"amount": 0, "baseline": dec.amount, "cap": dec.cap, "estimate": dec.estimate,
                        "low": dec.low, "high": dec.high,
                        "reason": why + "；本地策略建议0/放弃本轮（未验证放弃确认流程，程序将安全停止而非输入报价）"}
        if self.qwen:
            adv, note = self.qwen.advise(state, {**proposal, "reason": dec.reason,
                                                  "estimate": dec.estimate, "low": dec.low, "high": dec.high})
            self.log("qwen_advice", {"note": note, "advice": adv})
            if adv:
                aligned, why2 = guard_advice(adv, proposal, state, self.memory, self.params)
                why += "；" + why2
                got = int(aligned.get("amount", final))
                # Qwen建议0仅表示本轮放弃；未验证放弃确认前，同样走安全停止，不输入1。
                if got >= 0:
                    final = got
        if int(final) <= 0:
            return 0, {"amount": 0, "baseline": dec.amount, "cap": dec.cap, "estimate": dec.estimate,
                        "low": dec.low, "high": dec.high,
                        "reason": why + "；接受放弃本轮建议（程序安全停止，不点未验证按钮）"}
        # 只有正数才夹到 [1, cap]；cap 必然 >0（上面的0分支已返回）。
        final = max(1, min(int(final), int(dec.cap)))
        return final, {"amount": final, "baseline": dec.amount, "cap": dec.cap, "estimate": dec.estimate,
                        "low": dec.low, "high": dec.high, "reason": why}

    @staticmethod
    def _receipt_owner(state):
        found = owner_box(state, minimum=.92)
        return (found[0],found[1][1]) if found else None

    @staticmethod
    def _our_amount_values(state: dict[str, Any]) -> tuple[list[float], str]:
        """按我方姓名定位动态行位，只读该行金额区；右下已确认按钮另计。"""
        found = owner_box(state, minimum=.80)
        own_name = found[1] if found else None
        parts = []
        vals = []
        for it in state.get("ocr", []):
            box = it.get("box") or [0, 0, 0, 0]
            cx, cy = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
            # 报价刚被接受时，左上历史行可能只显示“已出价”尚未写入金额；
            # 右下原「出价」按钮会变成当前已确认金额（实测64.1万在右下x2787,y1613）。
            in_row_history = (own_name is not None and cx < 1000
                              and own_name[1] + 60 <= cy <= own_name[1] + 260)
            in_confirmed_button = cx > 2400 and cy > 1450
            if in_row_history or in_confirmed_button:
                t = normalize(it.get("text", ""))
                parts.append(t)
                # 每个文本框独立匹配，绝不能把左侧“253”和右下“64.1万”拼成25364.1。
                for m in re.finditer(r"(\d+(?:\.\d+)?)万", t):
                    try:
                        vals.append(float(m.group(1)) * 10000.0)
                    except ValueError:
                        pass
        return vals, " | ".join(parts)

    @classmethod
    def _our_bid_count(cls, state: dict[str, Any], amount: int) -> tuple[int, list[float], str]:
        vals, raw = cls._our_amount_values(state)
        # 游戏显示规则：≥100万显示整数万并向下截断（2,487,000→248万；
        # 上一轮2,475,000→247万），<100万显示一位小数万。不能用宽百分比
        # 容差，否则相邻轮次会被误算成同一金额，新的真实回执被漏认。
        if amount >= 1_000_000:
            target = float((amount // 10_000) * 10_000)
            tol = 1_500.0
        else:
            target = float(amount)
            tol = 700.0
        return sum(1 for v in vals if abs(v - target) <= tol), vals, raw

    def _receipt_source(self,awaiting,state,cnt_now,values,elapsed):
        if (elapsed < 0 or elapsed >= self.layout.error_wait_timeout or state.get('notice_present')
                or state.get('screen') not in ('choice','bidding')
                or state.get('round') not in (awaiting['round'],awaiting['round']+1)):
            return None
        reveal=(state['screen']=='bidding' and state.get('timer') is None and state['round']==awaiting['round'])
        if reveal and awaiting['before_count']:
            if rapid_receipt(awaiting,state,self._receipt_owner(state)):
                return 'button_and_reveal'
            return None
        if reveal and cnt_now==1 and len(values)==1:
            return None
        return 'count_increase' if cnt_now>awaiting['before_count'] else None

    @staticmethod
    def _remaining(state):
        seconds = state.get('timer') or 0
        if '_deadline' in state:
            seconds = min(seconds, state['_deadline'] - time.monotonic())
        return max(0, int(seconds))

    def _check_input(self, state, reserve):
        if self.layout.paused_at():
            raise _SafeStop('stop_flag')
        if self._remaining(state) < reserve:
            raise _SafeStop('insufficient_time')

    def _unexpected_history(self, values):
        # 已确认过的更高历史价不是用户插入的新报价（同局后续轮允许降价）。
        history = self.memory['confirmed_history']
        highest = max(history, default=self.memory.get('last_confirmed') or 0)
        return [v for v in values if v > highest * 1.005]

    def _local_click(self, xy):
        x, y = self.bridge.to_screen(*xy)
        self.bridge.click(x, y)

    @staticmethod
    def _same_turn(old, new):
        return (not old.get('notice_present') and not new.get('notice_present')
                and old.get('funds') is not None and old['funds'] == new.get('funds')
                and old.get('round') is not None and old['round'] == new.get('round')
                and old.get('timer') is not None and new.get('timer') is not None and 0 < new['timer'] <= old['timer'] + 1)

    def _verify_panel(self, state, rnd, expected, *, opening=False):
        """只重读画面，不重输金额、不按确认。清晰错价直接作废。"""
        prefix = 'bid_open' if opening else 'bid_typed'
        failure = 'empty_bid_panel_not_verified' if opening else 'typed_amount_not_verified'
        reserve = 6 if opening else 3
        window=None
        for attempt in range(128):
            if attempt:
                self._check_input(state, reserve + 3)
                if window.expired():
                    break
                window.pause()
                if window.expired():
                    break
            panel = self.capture(prefix if not attempt else f'{prefix}_recheck')
            amount = panel.get('panel_amount')
            self.log('bid_open_check' if opening else 'bid_panel_check', {
                'round':rnd, 'planned':expected, 'read':amount, 'reading':attempt+1,
                'upper':panel.get('panel_upper'), 'short':panel.get('panel_short'),
                'evidence':panel.get('panel_check'), 'screen':panel['screen']})
            self._check_input(state, reserve)
            if window is not None and window.expired():
                break
            if panel['screen'] != 'bid_panel':
                raise _SafeStop(failure)
            if panel.get('timer') is not None and (self._remaining(panel) < reserve or panel['timer'] > state['timer']+1):
                raise _SafeStop('bid_timer_changed')
            if amount == expected and panel.get('panel_check') != 'conflict':
                if window is not None:
                    self._recovered()
                return panel
            # 已有清晰的非零错价或两行相互矛盾，不能靠反复读到“满意”为止。
            if amount not in (None, 0) or panel.get('panel_check') == 'conflict':
                break
            window=self._window(failure)
        raise _SafeStop(failure)

    def _preview(self, original, rnd):
        """选卡暂时收起不授权报价。重新识别同轮三张卡之后才允许选择。"""
        if original.get('range_unknown') is True:
            self.log('preview_skipped', {'round':rnd, 'reason':'顶栏问号，右侧尚无揭示'})
            return original
        if (not self.preview_info or not self.enable_scroll or self._remaining(original) < 36
                or len(original.get('options', [])) != 3 or original.get('round') is None
                or original.get('funds') is None or self.memory.get('previewed_round') == rnd):
            return original
        self.memory['previewed_round'] = rnd
        self._check_input(original, 35)
        # 不能用结算 CLICK_BLANK，它在三选一时会点到卡片。只点本帧确认的空棕格。
        point = (original.get('visual') or {}).get('empty_board_point')
        if not point or not (1980 <= point[0] <= 3100 and 400 <= point[1] <= 980):
            self.log('preview_skipped', {'round':rnd, 'reason':'未找到账面空白格，跳过预览'})
            return original
        self.log('preview_open', {'round':rnd, 'local':point})
        self._local_click(point)
        time.sleep(.4)
        hidden = self._read_until('info_hidden',lambda s:s.get('round') is not None,'preview_turn_changed')
        if not self._same_turn(original, hidden):
            raise _SafeStop('preview_turn_changed')
        if hidden['screen'] == 'choice':
            self.log('preview_not_collapsed', {'round':rnd, 'msg':'仍显示三选一，不重复点击空白'})
            return hidden
        if hidden['screen'] != 'preview' or not hidden.get('info_button'):
            raise _SafeStop('preview_not_verified')
        scan = self.scan_board(f'r{rnd}_preview', hidden, reserve=30)
        if not scan or scan.get('scan_complete') is not True:
            raise _SafeStop('preview_scan_incomplete')
        ready = self._read_until('info_ready',lambda s:s.get('round') is not None,'preview_reopen_not_safe')
        if not self._same_turn(hidden, ready) or ready['screen'] != 'preview' or not ready.get('info_button'):
            raise _SafeStop('preview_reopen_not_safe')
        if any(abs(a-b)>30 for a,b in zip(hidden['info_button'],ready['info_button'])):
            raise _SafeStop('preview_button_moved')
        self._check_input(ready, 17)
        self._local_click(ready['info_button'])
        time.sleep(.4)
        opened = self._read_until('info_reopened',lambda s:s.get('round') is not None,'preview_reopen_not_verified')
        if (not self._same_turn(ready, opened) or opened['screen'] != 'choice'
                or len(opened.get('options', [])) != 3):
            raise _SafeStop('preview_reopen_not_verified')
        # 避免把底部重新展开的三张卡误当成新增情报。预览与选后各自独立扫描。
        opened['preview_ocr'] = ready.get('ocr', [])
        opened['preview_visual'] = scan
        self.log('preview_verified', {'round':rnd, 'timer':self._remaining(opened),
                                     'colors':(scan or {}).get('color_counts'),
                                     'catalog_boxes':(scan or {}).get('catalog_boxes', [])})
        return opened

    def scan_board(self, tag: str, initial: dict[str, Any] | None = None, reserve: int = 17) -> dict[str, Any] | None:
        """把右侧牌面滚到顶部，再逐格向下直至到底，聚合所有可见帧的颜色/几何。

        每局占格数/行数可能不同；单帧只覆盖视口。滚轮位置用物理屏幕坐标=窗口原点+牌面内一点。
        """
        if (initial or {}).get('range_unknown') is True:
            self.log('board_scan_skipped', {'tag':tag, 'reason':'顶栏问号，只用中栏'})
            return None
        if not self.enable_scroll or not hasattr(self.bridge, "wheel"):
            return (initial or {}).get("visual")
        x = int(self.bridge.origin[0] + 2650)
        y = int(self.bridge.origin[1] + 880)
        frames: list[dict[str, Any]] = []
        reached_bottom = reached_top = False
        first = (initial or {}).get('visual') or {}
        marker = first.get('scroll') or {}
        reverse = bool(marker.get('at_bottom') and not marker.get('at_top'))
        # 预览结束常在底端；下一次反向扫，省去先滚回顶端的数秒。
        started = time.monotonic()
        def time_ok():
            return (not self.layout.paused_at() and (initial is None or self._remaining(initial) > reserve)
                    and time.monotonic() - started < 16)
        try:
            if not reverse and not marker.get('at_top') and time_ok():
                steps = min(44, int(marker.get('offset', 3500) / 125) + 4)
                self.bridge.wheel(x, y, 120, steps)
                time.sleep(0.32)
            prev = None
            still = 0
            for i in range(15):
                if not time_ok():
                    break
                if i > 0:
                    self.bridge.wheel(x, y, 120 if reverse else -120, 4)
                    time.sleep(.26)
                shot = self.bridge.shot(f"{self.run_dir.name}_{tag}_scan{i:02d}")
                v = analyze_board(shot)
                pos = v.get('scroll') or {}
                reached_top |= bool(pos.get('at_top'))
                reached_bottom |= bool(pos.get('at_bottom'))
                sig = board_thumb(shot)
                frames.append(v)
                changed = None if prev is None else board_diff(sig, prev)
                self.log("board_scan_frame", {"tag": tag, "i": i, "red_count": v.get("red_count"),
                                               "red_cells": v.get("red_cells"), "red_3x3": v.get("red_3x3"),
                                               "red_shapes": v.get("red_shapes"), 'scroll':pos,
                                               "diff_from_prev": None if changed is None else round(changed, 3)})
                still = still+1 if changed is not None and changed < 1.20 and not pos else 0
                if (reached_top if reverse else reached_bottom) or still >= 2:
                    break
                prev = sig
        except Exception as exc:
            self.log("board_scan_error", {"tag": tag, "error": f"{type(exc).__name__}: {str(exc)[:180]}", "frames": len(frames)})
        if not frames:
            return {'source':'scroll_scan','scan_complete':False,'errors':['未取得扫描帧']}
        agg = merge_visual(frames); agg["reached_bottom"] = reached_bottom
        agg['reached_top'] = reached_top
        agg["scan_complete"] = reached_top and reached_bottom and not agg['errors']
        self.log("board_scan_summary", {"tag": tag, "frames": len(frames), "reached_bottom": reached_bottom,
                                         'reached_top':reached_top, 'complete':agg['scan_complete'],
                                         'catalog_boxes':agg['catalog_boxes'], 'seconds':round(time.monotonic()-started,2),
                                         "red_3x3": agg["red_3x3"], "red_cells_max": agg["red_cells"],
                                         "red_count_max": agg["red_count"]})
        return agg

    def _wait_round_intro(self, state):
        """主循环从未主动收卡。等待遮罩自行消失，不点击背景，不授权报价。"""
        screen = state.get('screen')
        wait = self.memory.get('intro_wait')
        if not wait and screen not in ('round_intro','preview'):
            return False
        if self.memory.get('pending_bid') or self.memory.get('awaiting_confirmation'):
            raise _SafeStop('intro_during_bid')
        if screen in ('settlement','banner','hall','bid_panel'):
            self.memory.pop('intro_wait',None)
            return False
        now=time.monotonic()
        if not wait:
            wait={'start':now,'round':self.memory['control_round']+1,'frames':0,'funds':state.get('funds')}
            self.memory['intro_wait']=wait
            self._window('round_intro_timeout')
            self.log('round_intro_wait',{'round':wait['round'],'screen':screen,'msg':'只读等待回合说明结束并出现三张卡'})
        if now-wait['start']>=self.layout.error_wait_timeout or (state.get('timer') is not None and self._remaining(state)<14):
            raise _SafeStop('round_intro_timeout')
        if state.get('round') not in (None,wait['round']) or (wait['funds'] is not None and state.get('funds') not in (None,wait['funds'])):
            raise _SafeStop('round_intro_changed')
        options=state.get('options') or []
        if (screen=='choice' and state.get('round')==wait['round'] and state.get('funds') is not None
                and state.get('timer') is not None and len(options)==3 and all(o.get('title') and o['title']!='未识别' for o in options)):
            self.memory.pop('intro_wait')
            self._recovered()
            self.log('round_intro_ready',{'round':wait['round'],'frames':wait['frames']})
            return False
        wait['frames']+=1
        return True

    def _guard_pending(self, state):
        """选卡授权仅限当前轮。过渡帧可重拍，但不得把旧授权带进新一轮。"""
        if not self.memory.get('pending_bid'):
            return
        rnd = self.memory['control_round']
        seen = state.get('round')
        if type(seen) is int and seen > rnd:
            raise _SafeStop('pending_round_advanced')
        if state.get('screen') not in ('bidding','choice','unknown'):
            raise _SafeStop('pending_screen_changed')
        if state.get('timer') is not None and self._remaining(state) < 11:
            raise _SafeStop('bid_fields_timeout')
        window=self.memory.get('error_window')
        if window and window.expired():
            raise _SafeStop('bid_fields_timeout')

    def _abandon(self, reason, *, unconfirmed=False):
        """清空当轮授权，终局前绝不再次提交这一轮。"""
        m=self.memory
        if self.layout.paused_at():
            raise BridgePaused('STOP')
        rnd=m['control_round']
        if not m.get('pending_bid') and not unconfirmed:
            rnd+=1
        rnd=min(5,max(1,rnd))
        window=m.pop('error_window',None)
        elapsed=round(window.elapsed(),2) if window else round(time.monotonic()-m['awaiting_confirmation']['started_at'],2) if unconfirmed else 0
        last=m.get('last_frame')
        allow_pass=(m.get('pending_bid') and not unconfirmed and m.get('block_pass_round')!=rnd
                    and reason not in ('notice_unverified','pending_round_advanced'))
        m.update(pending_bid=False,control_round=rnd,skip_round=rnd,preview_ocr=[],preview_visual=None)
        for key in ('pending_since','intro_wait','awaiting_confirmation','choice_request'):
            m.pop(key,None)
        if unconfirmed or reason=='notice_unverified':
            m['settle_only']=True
        m.setdefault('skipped_rounds',[]).append(rnd)
        confirmed=bool(allow_pass and try_pass(self,rnd,last))
        self.log('round_abandoned',{'round':rnd,'reason':reason,'cause':window.cause if window else reason,
                                    'elapsed':elapsed,'pass_verified':confirmed,'settle_only':bool(m.get('settle_only')),
                                    'msg':'放弃本轮，未确认前不重发'})

    def _drive(self):
        recoverable={'preview_turn_changed','preview_not_verified','preview_scan_incomplete',
                     'preview_reopen_not_safe','preview_button_moved','preview_reopen_not_verified',
                     'round_intro_timeout','round_intro_changed','pending_round_advanced','pending_screen_changed',
                     'bid_fields_timeout','bid_scan_time_insufficient','bid_scan_incomplete','bid_turn_changed',
                     'bid_refresh_missing_range','unknown_range_insufficient_intel','empty_bid_panel_not_verified',
                     'bid_refresh_missing_round','bid_refresh_missing_timer','bid_refresh_missing_funds',
                     'bid_refresh_missing_personal','bid_refresh_screen_changed','bid_refresh_range_changed',
                     'bid_refresh_funds_changed','bid_refresh_timer_changed','bid_refresh_notice',
                     'intel_scroll_displaced','intel_restore_unverified',
                     'typed_amount_not_verified','bid_timer_changed','insufficient_time','notice_unverified',
                     'unverified_choice','strategy_unavailable','abstain_unverified','unexpected_bid_panel',
                     'unexpected_pass_dialog','intro_during_bid'}
        for _ in range(6):
            try:
                return self._play_one()
            except _SafeStop as exc:
                if (str(exc) not in recoverable or not self.memory.get('match_started')
                        or self.memory.get('settle_only') or not self.memory.get('entered_table')):
                    raise
                self._abandon(str(exc),unconfirmed=bool(self.memory.get('awaiting_confirmation')))
        raise _SafeStop('recovery_limit')

    def play_one(self) -> dict[str, Any]:
        try:
            flag = self.layout.paused_at()
            if flag:
                self.log('stop_flag', {'path': str(flag), 'msg':'已暂停，未连接桥。请在菜单 5 手动解除。'})
                raise _SafeStop('by_flag')
            result = self._drive()
        except (_SafeStop, BridgePaused) as exc:
            status = 'stopped_by_flag' if isinstance(exc, BridgePaused) else 'stopped_' + str(exc)
            result = {'status':status, 'round':self.memory['control_round'],
                      'last_attempt':self.memory['last_attempt'], 'last_confirmed':self.memory['last_confirmed'],
                      'our_last_bid':self.memory['our_last_bid'], 'bids_attempted':self.memory['bids_attempted'],
                      'bids_confirmed':self.memory['bids_confirmed']}
            self.log('finish', result)
        finally:
            self.memory['pending_bid']=False
            self.memory.pop('pending_since',None)
        if self.memory.get('match_started') and result.get('status') not in ('completed','completed_with_skips','match_timeout','stopped_notice_unverified','recovery_timeout') and not self.layout.paused_at():
            try:
                with self.stop_flag.open('x',encoding='utf8') as f:
                    f.write(f"本局异常停止：{result.get('status')}，请核对游戏后在菜单 5 解除暂停。")
                print('已暂停后续任务：',self.stop_flag,flush=True)
            except FileExistsError:
                pass
            except OSError as error:
                self.log('pause_failed',{'error':str(error)})
        return result

    def _play_one(self) -> dict[str, Any]:
        """从大厅开始，只玩一局；在结算或安全退出时返回。"""
        status = self.bridge.ping()
        if not status.get("ok"):
            raise BridgeError("辅助桥无响应")
        # 原有选卡、出价常量是绝对屏幕坐标，布局不符时不能与预览相对坐标混用。
        if (self.expected_lobby or status.get('rect')) and tuple(status.get('rect') or ()) != HALL_RECT:
            raise _SafeStop('window_layout_changed')
        started = bool(self.memory.get('match_started'))
        entered_table = bool(self.memory.get('entered_table'))
        start_mono = self.memory.setdefault('game_start',time.monotonic())
        result: dict[str, Any] = {}
        for loop_i in range(500):
            if self.layout.paused_at():
                self.log("stop_flag", {"msg": "发现 STOP，安全停止"})
                result = {"status": "stopped_by_flag"}; break
            if time.monotonic() - start_mono > 340:
                self.log('timeout',{'msg':'单局超过340秒，停止自动输入'})
                result={'status':'recovery_timeout' if self.memory.get('skip_round') else 'timeout'};break
            state = self.capture("play")
            if self.layout.paused_at():
                raise _SafeStop('by_flag')
            state["partner"] = self.partner
            screen = state.get("screen")
            self.memory['last_frame']=state
            if not entered_table and started and screen in ('hall','unknown') and time.monotonic()-self.memory.get('match_at',start_mono)>90:
                result={'status':'match_timeout','reason':'未确认进入牌桌'};break
            if screen not in ('hall','unknown'):
                self.memory['entered_table']=True
            if screen in ('choice','bidding') and 'entry_funds' not in self.memory:
                # 首轮标题可能被遮，余额仅用于验明入场扣款，不用它授权轮次。
                hall_money=self.memory.get('match_funds')
                funds=state.get('funds')
                if (type(hall_money) is int and type(funds) is int
                        and 0 <= funds + ENTRY_FEES[self.venue] - hall_money < 100):
                    self.memory['entry_funds']=funds
            if self.memory.get('skip_round') and screen not in ('settlement','banner','hall'):
                if (self.memory.get('settle_only') or screen!='choice' or state.get('round')!=self.memory['skip_round']+1
                        or state.get('funds') is None or state.get('funds')!=self.memory.get('entry_funds') or self._remaining(state)<14):
                    time.sleep(.45);continue
                self.memory.pop('skip_round')
                self.memory.pop('panel_started',None)
                self.memory.pop('choice_verified',None)
                self.log('resume_next_round',{'round':state['round']})
            if self.memory.get('pending_bid') and screen in ('settlement','banner','hall'):
                self._abandon('round_ended')
            self._guard_pending(state)
            if screen in ('choice','bidding') and type(state.get('funds')) is int and state.get('round'):
                if self.memory.setdefault('entry_funds',state['funds'])!=state['funds']:
                    self._wait_error('bid_fields_timeout',state);continue
            if not started and self.expected_lobby and identity(state) != self.expected_lobby:
                raise _SafeStop('lobby_changed_before_match')
            # —— 游戏回执确认门：输入动作发出≠游戏接受报价 ——
            awaiting = self.memory.get("awaiting_confirmation")
            if awaiting:
                amount = int(awaiting["amount"])
                cnt_now, vals, raw = self._our_bid_count(state, amount)
                elapsed = time.monotonic() - float(awaiting["started_at"])
                reveal=(screen=='bidding' and state.get('timer') is None and state.get('round')==awaiting['round']
                        and cnt_now==1 and len(vals)==1 and not state.get('notice_present'))
                if reveal and not awaiting.get('reveal_seen'):
                    awaiting['reveal_seen']=True
                    self.log('bid_reveal_evidence',{'round':awaiting['round'],'amount':amount,
                                                   'msg':'揭价阶段同额，仅佐证，不作为新增回执'})
                source=self._receipt_source(awaiting,state,cnt_now,vals,elapsed)
                if source and time.monotonic()-awaiting['started_at']<self.layout.error_wait_timeout:
                    self.memory['last_confirmed'] = amount
                    self.memory['our_last_bid'] = amount
                    self.memory['confirmed_history'].append(amount)
                    self.memory["bids_confirmed"] = int(self.memory.get("bids_confirmed", 0)) + 1
                    self.log("bid_confirmed", {"round": awaiting["round"], "amount": amount,
                                               "latency_s": round(elapsed, 2), "our_amount_values": vals,
                                               "ocr": raw[:180], "confirmed_total": self.memory["bids_confirmed"],
                                               'source':source,
                                               "evidence": '本轮出价按钮转为金额，且我方单笔锤形揭价同额' if source=='button_and_reveal' else '我方金额出现次数较提交前增加'})
                    self.memory["awaiting_confirmation"] = None
                    self.memory.pop('panel_started',None)
                    self._recovered()
                else:
                    if elapsed >= self.layout.error_wait_timeout or screen in ('settlement','banner','hall'):
                        self.log("unconfirmed_bid", {"round": awaiting["round"], "amount": amount,
                                                     "waited_s": round(elapsed, 2), "screen": screen,
                                                     "our_amount_values": vals, "ocr": raw[:180],
                                                     "msg": "未见可靠回执，不再报价，仅等待结算"})
                        if self.memory.get('match_started'):
                            self._abandon('unconfirmed_bid',unconfirmed=True)
                            if screen not in ('settlement','banner','hall'):
                                continue
                        else:
                            result={'status':'stopped_unconfirmed_bid','round':awaiting['round'],'amount':amount,
                                    'our_last_bid':self.memory.get('our_last_bid'),'last_attempt':amount,
                                    'last_confirmed':self.memory.get('last_confirmed'),
                                    'bids_attempted':self.memory['bids_attempted'],'bids_confirmed':self.memory['bids_confirmed']}
                            break
                    else:
                        if not awaiting.get('wait_logged'):
                            awaiting['wait_logged']=True
                            window=self._window('bid_receipt_pending')
                            window.start=awaiting['started_at']
                        time.sleep(.25);continue
            if self._wait_round_intro(state):
                time.sleep(.25); continue
            if screen == "unknown":
                if self.memory.get('pending_bid'):
                    self._wait_error('bid_fields_timeout',state);continue
                time.sleep(0.45); continue
            if screen in ('bid_panel','pass_dialog'):
                raise _SafeStop('unexpected_' + screen)
            if screen == "hall":
                if not started:
                    verify_identity(state)
                    point = self.bridge.to_screen(*state['hall_start']) if self.expected_lobby else START
                    self.log("start_match", {"msg": "当前识别为大厅；点击开始匹配，仅此一局", "funds_text": state.get("funds_text")})
                    self.bridge.click(*point); started = True
                    self.memory['match_started']=True
                    self.memory['match_at']=time.monotonic()
                    self.memory['match_funds']=state.get('funds')
                    time.sleep(2.0)
                else:
                    if not entered_table:
                        if state.get('matching'):
                            self.memory['queued']=True
                            self.memory.pop('match_idle_at',None)
                        elif state.get('hall_start') and state.get('funds')==self.memory.get('match_funds'):
                            idle=self.memory.setdefault('match_idle_at',time.monotonic())
                            if time.monotonic()-idle>=self.layout.error_wait_timeout:
                                result={'status':'match_timeout','reason':'未扣费返回大厅','queued':bool(self.memory.get('queued'))}
                                self.log('match_timeout',result);break
                        # 入场费已扣但匹配转场仍停留大厅：继续等，绝不能误判为已完成。
                        self.log("waiting_for_table", {"msg": "已开始匹配但仍在转场大厅，等待进入对局", "funds": state.get("funds")})
                        time.sleep(0.45); continue
                    self.log("back_in_hall", {"funds": state.get("funds"), "funds_text": state.get("funds_text")})
                    if self.expected_lobby and not identity(state):
                        raise _SafeStop('hall_return_unverified')
                    result = {"status": "completed", "hall_screen":"hall", "hall_funds": state.get("funds"), "hall_funds_text": state.get("funds_text")}; break
                continue
            entered_table = True
            if not started:
                # 可能程序启动时已经在局内：允许接管当前一局，但明确记录。
                self.log("adopt_existing_table", {"screen": screen, "round": state.get("round")}); started = True
                if screen == "bidding":
                    # 中途接管的仅限已经揭示后的当前回合：允许一次报价，不受OCR回合号反复影响。
                    ocr_rnd = state.get("round")
                    self.memory["control_round"] = ocr_rnd if isinstance(ocr_rnd, int) and 1 <= ocr_rnd <= 5 else 1
                    self.memory["pending_bid"] = True
                    self.memory['pending_since']=time.monotonic()
                    self.log("adopt_bidding_authorization", {"control_round": self.memory["control_round"], "once": True})
            if screen == "choice":
                # 已选过本轮就绝不再点。必须等画面变成揭示后的 bidding，提交后再等下一次真正的 choice。
                if self.memory["pending_bid"]:
                    self._wait_error('unverified_choice',state);continue
                new_round = int(self.memory['control_round'])+1
                if (state.get('round')!=new_round or state.get('funds') is None or state.get('timer') is None
                        or len(state.get('options',[]))!=3 or state.get('notice_present')):
                    self.log("wait_choice_timer", {"msg": "选卡画面未稳定读到倒计时，先等待不点击", "ocr_round": state.get("round")})
                    self._wait_error('unverified_choice',state,14);continue
                if self.memory.get('error_window') and self.memory['error_window'].expired():
                    raise _SafeStop('unverified_choice')
                self._recovered()
                if new_round > 5:
                    self.log("protocol_error", {"msg": "控制轮次将超过5，疑似界面误判，停止输入", "control_round": self.memory["control_round"]})
                    result = {"status": "stopped_protocol_error", "reason": "超过最大控制轮次5"}; break
                state = self._preview(state, new_round)
                current_visual = state.get("visual")
                remembered = self.memory.get("last_full_visual")
                preview = state.get('preview_visual')
                if (remembered or preview) and not state.get('range_unknown'):
                    frames_for_merge = [v for v in (remembered, current_visual, preview) if v]
                    state["visual"] = merge_visual(frames_for_merge)
                    state['visual']['catalog_boxes'] = (preview or remembered).get('catalog_boxes', [])
                    self.log("choice_uses_remembered_visual", {"red_3x3": state["visual"].get("red_3x3"),
                                                               "red_cells": state["visual"].get("red_cells")})
                decision_state = dict(state); decision_state["round"] = new_round
                decision_state['partner'] = self.partner
                decision_state["intel_memory"] = self.memory.get("_astra_a40")
                try:
                    idx, why = self._choose(decision_state)
                except ValueError as exc:
                    self.log("strategy_wait", {"error": str(exc), "timer": state.get("timer")})
                    self._wait_error('unverified_choice',state,14);continue
                if idx is None:
                    self.log('wait_choice',{'msg':why})
                    raise _SafeStop('unverified_choice')
                opt = next((o for o in state.get("options", []) if o["index"] == idx), None)
                click_xy = opt.get("click_screen") if opt else None
                if not click_xy or not 1<=idx<=3 or not opt.get('title') or opt['title']=='未识别':
                    raise _SafeStop('unverified_choice')
                x, y = click_xy
                self.log("choose_info", {"round": new_round, "ocr_round": state.get("round"), "timer": state.get("timer"), "choice": idx,
                                          "option_title": opt.get("title") if opt else None, "why": why})
                self._check_input(state, 13)
                self.bridge.click(int(x), int(y)); time.sleep(0.28)
                self._check_input(state, 12)
                self.bridge.click(*CONFIRM_INFO)
                self.memory['choice_request']={'round':new_round,'funds':state['funds'],'timer':state['timer']}
                self.memory.pop('choice_verified',None)
                self.log('choice_requested',{'round':new_round,'index':idx})
                self.memory["control_round"] = new_round
                self.memory["pending_bid"] = True
                self.memory['pending_since']=time.monotonic()
                self.memory["choice_selected_at"] = time.time()
                self.memory['preview_ocr'] = state.get('preview_ocr', [])
                self.memory['preview_visual'] = preview
                time.sleep(0.65); continue
            if screen == "bidding":
                # 没选过新卡或本轮已提交：不管OCR把回合号读成什么，都绝不再报价。
                if not self.memory["pending_bid"]:
                    time.sleep(0.45); continue
                request=self.memory.get('choice_request')
                if request and (not self._same_turn(request,state) or not trusted_personal(state)):
                    self._wait_error('unverified_choice',state,11);continue
                if request and self.memory.get('choice_verified')!=request['round']:
                    self.memory['choice_verified']=request['round']
                    self.log('choice_verified',{'round':request['round'],'evidence':'同轮新个人情报卡'})
                # 防外部/未知输入混入：我方历史行出现高于本进程最后报价的金额时，
                # 不把它当自己的报价，也不尝试发更低金额（会被游戏拒绝/造成假回执）。
                known_last = int(self.memory.get("our_last_bid") or 0)
                if known_last > 0:
                    seen_vals, seen_raw = self._our_amount_values(state)
                    higher = self._unexpected_history(seen_vals)
                    if higher:
                        self.log("unexpected_own_amount", {"round": self.memory.get("control_round"), "known_last": known_last,
                            "higher_seen": higher, "ocr": seen_raw[:220],
                            "msg": "我方历史出现高于本进程报价的未知金额，停止输入等待人工核对"})
                        result = {"status": "stopped_unexpected_own_amount", "round": self.memory.get("control_round"),
                                  "known_last": known_last, "higher_seen": higher}
                        break
                # 关键安全条件：必须稳定读到倒计时、资金、区间齐全才允许提交。
                price_range_ready = bool(state.get("range")) or state.get("range_unknown") is True
                if (state.get('timer') is None or state.get('funds') is None or not price_range_ready
                        or state.get('round') != self.memory['control_round']):
                    now_wait = time.time()
                    if now_wait - float(self.memory.get("last_field_wait_log", 0)) >= 2.0:
                        self.memory["last_field_wait_log"] = now_wait
                        self.log("waiting_for_bid_fields", {"msg": "已选卡等待报价，但关键字段未齐，不盲报", "timer": state.get("timer"),
                            "funds": state.get("funds"), "range": state.get("range"), "ocr_round": state.get("round"),
                            "range_unknown": state.get("range_unknown"),
                            "pending_bid": self.memory.get("pending_bid"), "control_round": self.memory.get("control_round")})
                    self._wait_error('bid_fields_timeout',state,11);continue
                rnd = int(self.memory["control_round"])
                self._recovered()
                if not state.get('range_unknown') and self.enable_scroll and hasattr(self.bridge,'wheel') and self._remaining(state) <= 19:
                    raise _SafeStop('bid_scan_time_insufficient')
                scanned = self.scan_board(f"r{rnd}_bid", state)
                if scanned and scanned.get('source') == 'scroll_scan':
                    if not scanned.get('scan_complete'):
                        raise _SafeStop('bid_scan_incomplete')
                    before=state
                    fresh = self._bid_refresh(state,scanned)
                    if fresh['screen'] != 'bidding' or not self._same_turn(state, fresh):
                        raise _SafeStop('bid_turn_changed')
                    if not (fresh.get('range') or fresh.get('range_unknown') is True):
                        raise _SafeStop('bid_refresh_missing_range')
                    state = fresh
                    state['before_scan']={k:before.get(k) for k in ('run_id','image','venue','partner','round','screen',
                        'timer','funds','range','ocr','personal_ready','notice_present','range_open','range_unknown')}
                    seen, _ = self._our_amount_values(state)
                    if self._unexpected_history(seen):
                        raise _SafeStop('unexpected_own_amount')
                if scanned is not None:
                    state["visual"] = scanned
                    self.memory["last_full_visual"] = scanned
                state,amount,info=self._price_with_reread(state,rnd,scanned)
                if amount <= 0:
                    self.log("abstain_unverified", {"round": rnd, "timer": state.get("timer"), **info})
                    raise _SafeStop('abstain_unverified')
                if not 0 < amount <= min(info['cap'], state['funds']):
                    raise _SafeStop('invalid_bid_limit')
                self._check_input(state, 10)
                self.log("place_bid", {"round": rnd, "ocr_round": state.get("round"), "timer": self._remaining(state),
                                       "auto_mode": ('进取' if self.memory.get('mode_trigger') else '保守') if self.initial_params.auto_mode else '固定',
                                       "mode_trigger":self.memory.get('mode_trigger'), **info})
                before_count, before_vals, _ = self._our_bid_count(state, amount)
                self.memory['panel_started']=True
                self.bridge.click(*OPEN_BID); time.sleep(.35)
                self._verify_panel(state, rnd, 0, opening=True)
                self._check_input(state, 6)
                self.bridge.type_text(str(amount)); time.sleep(.20)
                typed=self._verify_panel(state, rnd, amount)
                pre_receipt=prepare_receipt(state,typed,amount,rnd,self._receipt_owner(state)) if before_count else None
                self._check_input(state, 3)
                self.memory["pending_bid"] = False
                self.memory.pop('pending_since',None)
                self.memory['last_attempt'] = amount
                self.memory['submitted_round'] = rnd
                self.bridge.click(*TYPE_CONFIRM)
                self.memory["bids_attempted"] = int(self.memory.get("bids_attempted", 0)) + 1
                self.memory["awaiting_confirmation"] = {"round": rnd, "amount": int(amount),
                                                        'pre_receipt':pre_receipt,
                                                        "before_count": int(before_count),
                                                        "started_at": time.monotonic()}
                self.log("bid_attempted", {"round": rnd, "ocr_round": state.get("round"), "amount": amount,
                                           "our_last_bid": self.memory["our_last_bid"],
                                           "bids_attempted": self.memory["bids_attempted"],
                                           "before_match_count": before_count, "before_our_amounts": before_vals,
                                           "msg": "输入框金额已核验，等待游戏回执"})
                time.sleep(.45)
                continue
            if screen == "banner":
                self.log("banner_seen", {"banner_price": state.get("banner_price")})
                self.bridge.click(*CLICK_BLANK); time.sleep(0.60)
                self.bridge.key("m"); time.sleep(1.25); continue
            if screen == "settlement":
                accounting = reconcile_settlement(state.get('result'),self.memory.get('entry_funds'),
                                                  state.get('funds'),self.venue,self.memory.get('last_confirmed'))
                result = {"status": "completed", "result": accounting, "funds": state.get("funds"),
                          "our_last_bid": self.memory.get("our_last_bid"),
                          "bids_attempted": self.memory.get("bids_attempted", 0),
                          "bids_confirmed": self.memory.get("bids_confirmed", 0)}
                self.log("settlement", result)
                if self.exit_hall:
                    # 动画刚结束时空格可能尚未生效；按空格后必须确认已回到大厅。
                    for attempt in range(3):
                        self.bridge.key("space"); time.sleep(1.3 + 0.5 * attempt)
                        try:
                            hall = self.capture("hall_after")
                            result["hall_screen"] = hall.get("screen"); result["hall_funds"] = hall.get("funds") or hall.get("funds_text")
                            self.log("hall_after", {"attempt": attempt + 1, "screen": hall.get("screen"), "funds_text": hall.get("funds_text")})
                            if hall.get("screen") == "hall":
                                if self.expected_lobby and not identity(hall):
                                    result['status']='stopped_hall_return_unverified'
                                break
                        except (_SafeStop, BridgePaused):
                            raise
                        except Exception as exc:
                            self.log("hall_after_error", {"attempt": attempt + 1, "error": str(exc)})
                break
        if not result.get('status'):
            result['status']='match_timeout' if not entered_table else 'recovery_timeout'
        if self.memory.get('skipped_rounds'):
            result['skipped_rounds']=self.memory['skipped_rounds']
            if result['status']=='completed':
                result['status']='completed_with_skips' if result.get('hall_screen')=='hall' else 'recovery_timeout'
        result.update(last_attempt=self.memory['last_attempt'], last_confirmed=self.memory['last_confirmed'])
        self.log("finish", result)
        return result


def cmd_analyze(path: str) -> None:
    st = parse_state(path)
    print(state_text(st, max_ocr_chars=5000))
    print("字段:", json.dumps({k: st.get(k) for k in ("screen", "round", "timer", "funds", "range", "options", "result", "banner_price")}, ensure_ascii=False))


def cmd_propose(path: str) -> None:
    st = parse_state(path)
    if st["screen"] == "choice":
        print(json.dumps(choose_info(st), ensure_ascii=False))
    elif st["screen"] == "bidding":
        d = decide_bid(st, {"our_last_bid": None})
        print(d.reason); print("建议金额", d.amount)
    else:
        print("该画面不是决策画面：", st["screen"])


def cmd_observe(tag: str) -> None:
    b = Bridge(); print(json.dumps(b.ping(), ensure_ascii=False))
    p = b.shot(tag)
    st = parse_state(p)
    print(state_text(st, max_ocr_chars=5000))


def main() -> None:
    ap = argparse.ArgumentParser(description="一槌定暴富本地识别自动玩家")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p1 = sub.add_parser("analyze", help="只读分析一张截图")
    p1.add_argument("image")
    p2 = sub.add_parser("propose", help="只读给出策略建议")
    p2.add_argument("image")
    p3 = sub.add_parser("observe", help="通过管理员桥截图并识别一次（不发输入）")
    p3.add_argument("--tag", default="auto_observe")
    p4 = sub.add_parser("play", help="真实操作：只玩一局")
    p4.add_argument("--yes", action="store_true", help="确认已授权本次真机输入")
    p4.add_argument("--use-qwen", action="store_true", help="启用Qwen顾问（超时即熔断，默认本地策略）")
    p4.add_argument("--qwen-timeout", type=float, default=2.5)
    p4.add_argument("--no-exit", action="store_true", help="结算后不按空格回大厅")
    p4.add_argument('--no-preview', action='store_true', help='跳过选卡前收起与预览；不关闭选卡后的核验')
    p4.add_argument('--preset', choices=['auto','aggressive','conservative'], default='auto',
                    help='统一使用 auto，旧脚本的原档位名称也映射为自动模式')
    p4.add_argument("--absolute-cap", type=int, default=None, help="额外绝对出价硬帽（元），0=关闭；覆盖预设")
    p4.add_argument("--entry-probe", type=int, default=None, help="首轮探价下限（元）；覆盖预设")
    p4.add_argument("--uncertainty-weight", type=float, default=None, help="估值权重；覆盖预设")
    p4.add_argument('--venue', choices=['安禾信拍','跳蚤市场','奇珍之夜'], help='限定场地，默认自动优先最高可用场')
    p4.add_argument('--partner', choices=['瑟莉姆','游云','松雀','灯','科拉莉'], help='可选：要求识别到指定搭档，否则停止')
    args = ap.parse_args()
    if args.cmd == "analyze":
        cmd_analyze(args.image)
    elif args.cmd == "propose":
        cmd_propose(args.image)
    elif args.cmd == "observe":
        cmd_observe(args.tag)
    elif args.cmd == "play":
        if not args.yes:
            print("拒绝真实输入：必须显式 --yes。当前可用只读命令 analyze/propose/observe。")
            raise SystemExit(2)
        from autoplayer.series import run_series
        result = run_series(resolve_layout(), cli=args)
        print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
