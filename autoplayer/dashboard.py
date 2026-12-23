# -*- coding: utf-8 -*-
"""只读本地竞拍助手状态看板（标准库实现，不上传数据、不操作游戏）。"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from .deployment import BUILD, pause_reason

DASHBOARD_VERSION = "1.2"
STALE_SECONDS = 15.0

PHASES = {
    'error_wait':('异常复核中','只读重识别，不重复报价'),
    'notice_close_once':('关闭时长提示','已请求关闭一次，正在核对当前画面'),
    'round_abandoned':('已放弃本轮','等待下一轮或结算'),
    'round_intro_wait':('回合说明','等说明消失后重新识别选卡'),
    'strategy_keyerror':('情报字段异常','本轮不使用不完整的情报报价'),
    "state": ("读取画面", "已获取当前画面，正在判断下一步"),
    "init": ("初始化", "程序已启动，等待第一张状态帧"),
    "start_match": ("请求匹配", "即将进入对局"),
    "waiting_for_table": ("等待转场", "已开始匹配，等待牌桌加载"),
    "wait_choice": ("思考选卡", "等待可用选项或更多情报"),
    "choose_info": ("已选情报", "正在确认选中的情报卡"),
    "preview_open": ("收起情报卡", "点击空棕格，准备查看右侧藏品"),
    "preview_not_collapsed": ("预览未收起", "画面仍为三选一，不重复盲点"),
    "preview_skipped": ("跳过预览", "本帧无安全空格或时间不足，直接按原流程"),
    "preview_verified": ("预览完成", "扫描结束，三张卡已重新打开"),
    "strategy_wait": ("等待报价条件", "策略暂不建议出价，正在重读或等待字段"),
    "waiting_for_bid_fields": ("等待报价字段", "关键字段未齐，不盲报"),
    "place_bid": ("填写报价", "正在输入并核对金额"),
    "bid_attempted": ("等待回执", "报价已提交，等待游戏确认我方金额入账"),
    "bid_confirmed": ("报价已确认", "游戏已接受本轮报价"),
    "unconfirmed_bid": ("回执未确认", "等待超时，已安全停止，不重复发送"),
    "settlement": ("已结算", "本局结果已出"),
    "banner_seen": ("成交横幅", "准备进入结算页"),
    "back_in_hall": ("回到大厅", "本局结束"),
    "finish": ("已结束", "本局运行记录已写入"),
    "board_scan_frame": ("扫描牌面", "正在读取右侧物品"),
    "board_scan_summary": ("扫描完成", "已汇总当前牌面证据"),
    "timeout": ("超时停止", "单局超时，自动输入已停止"),
    "protocol_error": ("协议保护", "界面与预期不符，已停止"),
}


def _load_events(run_dir: Path) -> list[dict[str, Any]]:
    path = run_dir / "events.jsonl"
    out: list[dict[str, Any]] = []
    try:
        with path.open("r", encoding="utf-8", errors="replace") as f:
            for line in f:
                try:
                    obj = json.loads(line)
                    if isinstance(obj, dict) and isinstance(obj.get("kind"), str):
                        out.append(obj)
                except (ValueError, TypeError):
                    continue
    except OSError:
        pass
    return out


def _int(v: Any) -> int | None:
    try:
        return int(v) if v is not None and not isinstance(v, bool) else None
    except (TypeError, ValueError):
        return None


def _phase_for(kind: str, data: dict[str, Any]) -> tuple[str, str]:
    if kind in PHASES:
        return PHASES[kind]
    if kind.startswith("stop_flag"):
        return ("已暂停", "检测到 STOP，自动输入已停止")
    return (kind or "未知", "正在处理")


def summarize_run(run_dir: Path, stop_files: list[Path] | None = None, now: float | None = None,
                  stale_seconds: float = STALE_SECONDS) -> dict[str, Any]:
    """把一局事件压缩为看板状态。只读取日志，不检查/控制进程。"""
    now = time.time() if now is None else float(now)
    stop_files = stop_files or []
    ev = _load_events(run_dir)
    active_stop = next((p for p in stop_files if p.exists()), None)
    base: dict[str, Any] = {
        "server_time": now, "dashboard_version": DASHBOARD_VERSION, "build": BUILD,
        "mode": "idle", "mode_label": "未在运行", "phase": "idle", "phase_label": "待机",
        "description": "暂无运行记录", "run": run_dir.name, "updated_ago_s": None,
        "stale": False, "stop": {"active": active_stop is not None,
                                  "reason": pause_reason(active_stop) if active_stop else ""},
        "version": None, "partner": None, "venue": None, "funds": None, "round": None,
        "timer": None, "choice": None, "estimate": None, "cap": None,
        "last_attempt": None, "last_confirmed": None, "rounds": [], "activity": [],
        "finish_status": None, "result": None, "error": None,
    }
    if not ev:
        if active_stop:
            base.update(mode="paused", mode_label="已暂停", phase="paused", phase_label="已暂停",
                        description="STOP 生效中，不会自动开始或继续")
        return base

    init = next((e.get("data") or {} for e in ev if e.get("kind") == "init"), {})
    params = init.get("params") if isinstance(init.get("params"), dict) else {}
    base.update(partner=init.get("partner"), venue=init.get("venue"), version=init.get("build"),
                strategy=init.get('strategy'), auto_mode='保守' if params.get('auto_mode') else None,
                preview=init.get("preview_info"))
    rounds: dict[int, dict[str, Any]] = {}
    last_state: dict[str, Any] = {}
    activity: list[dict[str, Any]] = []
    finish: dict[str, Any] | None = None
    for i, e in enumerate(ev):
        k = str(e.get("kind") or "")
        d = e.get("data") if isinstance(e.get("data"), dict) else {}
        t = e.get("epoch") or e.get("ts_local")
        if k == "state":
            last_state = d
            r = _int(d.get("round"))
            if r is not None:
                base["round"] = r
            if d.get("timer") is not None:
                base["timer"] = _int(d.get("timer"))
            if d.get("funds") is not None:
                base["funds"] = _int(d.get("funds"))
        elif k == "choose_info":
            base['choice'] = d.get('option_title')
            r = _int(d.get("round"))
            if r is not None:
                rounds.setdefault(r, {"round": r})["choice"] = d.get("option_title")
                rounds[r]["choice_timer"] = d.get("timer")
        elif k == "place_bid":
            strategy = re.match(r'^(A\d+\.\d+(?:\.\d+)?)\b', str(d.get('reason','')))
            if strategy:
                base['strategy'] = strategy[1]
            base['auto_mode'] = d.get('auto_mode') or base.get('auto_mode')
            r = _int(d.get("round")) or 0
            rec = rounds.setdefault(r, {"round": r})
            rec.update(amount=_int(d.get("amount")), estimate=_int(d.get("estimate")),
                       cap=_int(d.get("cap")), tier=("大红" if "档位=大红" in str(d.get("reason", ""))
                                                     else "中栏确证" if "档位=中栏确证" in str(d.get("reason", "")) else "普通"))
            base["estimate"], base["cap"] = _int(d.get("estimate")), _int(d.get("cap"))
        elif k == "bid_attempted":
            r = _int(d.get("round")) or 0
            rounds.setdefault(r, {"round": r}).update(attempted=_int(d.get("amount")), confirmed=None)
            base["last_attempt"] = _int(d.get("amount"))
            if r:
                base["round"] = r
        elif k == "bid_confirmed":
            r = _int(d.get("round")) or 0
            rounds.setdefault(r, {"round": r}).update(confirmed=_int(d.get("amount")), latency_s=d.get("latency_s"))
            base["last_confirmed"] = _int(d.get("amount"))
        elif k == 'round_abandoned':
            r=_int(d.get('round')) or 0
            rounds.setdefault(r,{'round':r}).update(skipped=True,reason=d.get('reason'),tier='已放弃')
            base.pop('error_deadline',None)
        elif k == 'error_wait':
            base['error_deadline']=float(e.get('epoch') or now)+float(d.get('timeout') or 15)
        elif k in ('error_recovered','finish','settlement'):
            base.pop('error_deadline',None)
            if k=='finish':
                finish=d
        if k not in ("state", "board_scan_frame"):
            friendly = {
                "init": "日志初始化", "stop_flag": "发现 STOP，安全停止", "finish": "本局结束",
                "start_match": "点击开始匹配", "waiting_for_table": "等待转场进入牌桌",
                "preview_open": "收起情报卡，预览右侧物品", "preview_verified": "预览完成，重新打开三张卡",
                "preview_skipped": "跳过预览", "strategy_wait": "等待报价条件", "waiting_for_bid_fields": "等待报价字段",
                "settlement": "对局结算", "hall_after": "返回大厅", "banner_seen": "进入成交横幅",
                "bid_open": "打开空报价面板", "board_scan_summary": "牌面扫描完成",
                'unconfirmed_bid':'回执不明，不再发价，等待结算', 'preview_not_collapsed':'预览未收起，不重复盲点',
                'notice_detected':'发现游玩时长提示','notice_close_once':'请求关闭红色叉号一次',
                'notice_verified':'提示消失，已核验画面','notice_unverified':'未核实关闭，暂停本局出价',
                'pass_requested':'请求放弃本回合','choice_requested':'已请求选卡，等待新情报',
                'choice_verified':'新情报已核验','bid_reveal_evidence':'揭价金额仅供佐证，未加计回执',
                'strategy_keyerror':'报价计算缺失字段','match_timeout':'匹配超时或未入场',
                'resume_next_round':'已核实下一回合','round_intro_wait':'等候回合说明消失',
                'round_intro_ready':'三张情报卡已出现','board_scan_skipped':'无需扫描右侧',
            }
            msg = friendly.get(k, k)
            if k=='error_wait':
                msg=f"只读复核（最多 {d.get('timeout',15):g} 秒）：{d.get('reason','')}"
            elif k=='error_recovered':
                msg=f"复核恢复，用时 {d.get('elapsed',0)} 秒"
            elif k=='round_abandoned':
                msg=f"第{d.get('round')}轮放弃（{d.get('elapsed',0)} 秒）：{d.get('reason','')}"
            elif k=='pass_receipt':
                msg='已核实放弃回执' if d.get('verified') else '放弃回执不明，不重发'
            elif k == "choose_info":
                msg = f"选卡：{d.get('option_title') or ''}"
            elif k == "bid_attempted":
                msg = f"尝试报价 {_int(d.get('amount')) or 0:,}"
            elif k == "bid_confirmed":
                msg = f"确认报价 {_int(d.get('amount')) or 0:,}"
            elif k == "place_bid":
                msg = f"填写报价 {_int(d.get('amount')) or 0:,}"
            elif k == 'mode_switch':
                base['auto_mode']=d.get('to')
                msg='转入'+str(d.get('to'))+'：'+str(d.get('reason',''))
            elif k == 'series':
                msg=f"任务进度：第{d.get('index')}局，上限{d.get('limit')}局"
            elif k in ('bid_open_check','bid_panel_check'):
                msg=('核验空面板' if k=='bid_open_check' else '核验出价')+'：'+str(d.get('read') if d.get('read') is not None else '未读清')
            elif k == 'settlement':
                result=d.get('result') or {}
                if result.get('account_check') in ('review','missing_inputs'):
                    msg='结算金额待复核'
                elif result.get('net_after_fee') is not None:
                    msg=f"含费净额 {result['net_after_fee']:+,}"
            elif k == "finish":
                msg += "：" + str(d.get("status") or "")
            activity.append({"index": i, "time": e.get("ts_local") or "", "kind": k, "text": msg})
    last = ev[-1]
    last_data = last.get("data") if isinstance(last.get("data"), dict) else {}
    last_kind = str(last.get("kind") or "")
    epoch = float(last.get("epoch") or now)
    age = max(0.0, now - epoch)
    base["updated_ago_s"] = round(age, 1)
    # 一次状态扫描可能频繁刷新；活动只展示最新且排除高频 state。
    base["activity"] = activity[-9:][::-1]
    base["rounds"] = [rounds[k] for k in sorted(rounds)][-7:]
    if finish is not None:
        base['timer']=None
        if _int(finish.get('funds')) is not None:
            base['funds']=_int(finish['funds'])
        base["finish_status"] = finish.get("status")
        base["last_attempt"] = _int(finish.get("last_attempt"))
        base["last_confirmed"] = _int(finish.get("last_confirmed"))
        base["result"] = finish.get("result")
        if active_stop:
            base.update(mode="paused", mode_label="已暂停", phase="paused",
                        phase_label="上局已结束，当前暂停", description="STOP 生效中，不会自动开始新局")
        elif finish.get('status')=='completed_with_skips':
            base.update(mode='partial',mode_label='含放弃轮次',phase='partial',phase_label='已结算，含放弃轮次',description='不计入正常完成局')
        elif finish.get("status") == "completed":
            base.update(mode="completed", mode_label="已完成", phase="completed",
                        phase_label="对局已完成", description="本局已正常结束，后续运行以任务设置为准")
        else:
            base.update(mode="error", mode_label="异常停止", phase="error",
                        phase_label="安全停止", description=str(finish.get("status") or "异常结束"))
        return base
    label, desc = _phase_for(last_kind, last_data)
    base["phase"], base["phase_label"], base["description"] = last_kind, label, desc
    if active_stop:
        base.update(mode="paused", mode_label="已暂停", phase="paused", phase_label="已暂停",
                    description=f"STOP 生效中 · 停止前最后阶段：{label}")
    elif age > stale_seconds:
        base.update(mode="stale", mode_label="未检测到实时更新", stale=True,
                    description=f"事件已 {int(age)} 秒未更新；可能已停止或日志延迟，不能视为正在运行")
    else:
        base.update(mode="running", mode_label="正在运行")
        if base.get('error_deadline'):
            remaining=max(0,base['error_deadline']-now)
            base.update(phase_label='异常复核中',description=f'等待上限剩余约 {remaining:.1f} 秒，不重发已提交报价。')
    if base['mode'] != 'running':
        base['timer']=None
    base["error"] = last_data.get("error") or last_data.get("reason") or last_data.get("msg")
    return base


def collect_status(runs_dir: Path, stop_files: list[Path] | None = None, now: float | None = None) -> dict[str, Any]:
    now = time.time() if now is None else float(now)
    stop_files = stop_files or []
    dirs = sorted((p for p in runs_dir.glob("run_*") if p.is_dir() and (p / "events.jsonl").is_file()),
                  key=lambda p: ((p / "events.jsonl").stat().st_mtime, p.name), reverse=True)
    if not dirs:
        return {"server_time": now, "dashboard_version": DASHBOARD_VERSION, "build": BUILD,
                "current_mode": "paused" if any(p.exists() for p in stop_files) else "idle", "last_run_status": None,
                "mode": "idle" if not any(p.exists() for p in stop_files) else "paused",
                "mode_label": "未在运行" if not any(p.exists() for p in stop_files) else "已暂停",
                "phase": "idle", "phase_label": "待机", "description": "暂无运行记录",
                "stale": False, "stop": {"active": any(p.exists() for p in stop_files),
                                          "reason": next((pause_reason(p) for p in stop_files if p.exists()), "")},
                "rounds": [], "activity": []}
    # 某些只读烟测会留下只有 init 的目录；若它不是正在刷新的新进程，
    # 优先展示最近一局有实质事件的对局，避免把烟测目录误当成“当前正在运行”。
    primary = dirs[0]
    first_events = _load_events(primary)
    if first_events and all(e.get("kind") == "init" for e in first_events):
        last_epoch = max(float(e.get("epoch") or 0) for e in first_events)
        if now - last_epoch > STALE_SECONDS:
            for candidate in dirs[1:]:
                kinds = {e.get("kind") for e in _load_events(candidate)}
                if kinds - {"init"}:
                    primary = candidate
                    break
    out = summarize_run(primary, stop_files, now)
    # mode 保留旧客户端的记录语义，current_mode 表示日志中当前是否有活跃对局。
    out['last_run_status'] = out.get('finish_status')
    out['current_mode'] = out['mode']
    if out.get('finish_status') and out['mode'] != 'paused':
        out['current_mode'] = 'idle'
        out['mode_label'] = '当前无活跃对局'
        out['phase_label'] = {'completed':'上一局已完成','partial':'上一局已结算，含放弃轮次'}.get(out['mode'],'上一局异常停止')
        out['description'] = '以下是上一局的历史记录，不是当前游戏画面。'
        if out['mode']=='error':
            reason = {'stopped_unknown_range_insufficient_intel':'问号区间缺少可核验情报',
                      'stopped_bid_scan_incomplete':'物品扫描未完成',
                      'stopped_pending_round_advanced':'报价前已换轮'}.get(out['finish_status'],out['finish_status'])
            out['description'] += ' 上局原因：'+str(reason)
    out["available_runs"] = len(dirs)
    return out


INDEX_HTML = r"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>竞拍自动助手 · 实时状态</title>
<style>
:root{--bg:#071521;--card:#0e2335;--border:#1d3b54;--text:#e8f3fb;--muted:#86a9c4;--teal:#22d3a7;--amber:#ffc857;--red:#ff6b6b;--blue:#63b3ff}
*{box-sizing:border-box}body{margin:0;background:radial-gradient(1200px 700px at 85% -10%,#17415e 0,var(--bg) 55%);color:var(--text);font-family:"Segoe UI","Microsoft YaHei",sans-serif;min-height:100vh}
main{max-width:1180px;margin:auto;padding:28px 22px 42px}header{display:flex;align-items:center;justify-content:space-between;gap:16px;flex-wrap:wrap;margin-bottom:22px}
h1{font-size:24px;margin:0;letter-spacing:1px}.brandsmall{color:var(--muted);font-size:13px;margin-top:6px}.pill{border:1px solid var(--border);border-radius:999px;padding:9px 16px;background:#0b1c2b;display:flex;align-items:center;gap:9px;font-weight:700}
.dot{width:10px;height:10px;border-radius:50%;background:var(--muted);box-shadow:0 0 0 4px #86a9c426}.running .dot{background:var(--teal);box-shadow:0 0 0 4px #22d3a726;animation:pulse 1.6s infinite}@keyframes pulse{50%{opacity:.45}}
.paused .dot{background:var(--amber)}.error .dot{background:var(--red)}.stale .dot{background:var(--amber)}.completed .dot{background:var(--blue)}
.hero{background:linear-gradient(135deg,#102d43,#0c2132);border:1px solid var(--border);border-radius:20px;padding:26px 28px;display:grid;grid-template-columns:1.5fr 1fr;gap:20px;margin-bottom:16px;box-shadow:0 14px 40px #0003}
.eyebrow{color:var(--teal);letter-spacing:2px;font-size:12px;text-transform:uppercase}.phase{font-size:36px;font-weight:800;margin:8px 0 4px}.desc{color:#bdd5e6;line-height:1.6;min-height:1.6em}.runid{color:var(--muted);font-size:12px;margin-top:12px}
.timerbox{border-left:1px solid var(--border);padding-left:24px;display:flex;flex-direction:column;justify-content:center}.big{font-size:42px;font-weight:800;font-variant-numeric:tabular-nums}.small{color:var(--muted);font-size:13px}.bar{height:8px;background:#081724;border-radius:9px;overflow:hidden;margin-top:10px}.bar span{display:block;height:100%;background:linear-gradient(90deg,var(--teal),var(--blue));width:0%;transition:width .4s}
.alert{border:1px solid #a87925;background:#3a2b11;color:#ffda8a;padding:13px 18px;border-radius:12px;margin:12px 0;font-weight:600}.alert.hidden{display:none}.alert.danger{border-color:#8f3b42;background:#35191d;color:#ffc2c2}
.grid{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;margin:16px 0}.card{background:var(--card);border:1px solid var(--border);border-radius:14px;padding:16px 18px}.label{color:var(--muted);font-size:12px;margin-bottom:7px}.value{font-size:23px;font-weight:750;font-variant-numeric:tabular-nums}.value.smaller{font-size:18px}.accent{color:var(--teal)}.confirm{color:var(--blue)}.warn{color:var(--amber)}
.twocol{display:grid;grid-template-columns:1.45fr 1fr;gap:14px}.panel{background:var(--card);border:1px solid var(--border);border-radius:16px;padding:18px 20px;min-width:0}h2{font-size:15px;margin:0 0 13px;color:#dcedf9;letter-spacing:.5px}
table{width:100%;border-collapse:collapse;font-size:13px}th{text-align:left;color:var(--muted);font-weight:500;padding:8px 6px;border-bottom:1px solid var(--border)}td{padding:10px 6px;border-bottom:1px solid #173248;font-variant-numeric:tabular-nums}tr:last-child td{border-bottom:0}.none{color:var(--muted);font-size:13px;padding:15px 0}
.timeline{list-style:none;padding:0;margin:0;max-height:300px;overflow:auto}.timeline li{padding:8px 0;display:flex;gap:10px;font-size:13px;border-bottom:1px solid #173248}.timeline time{color:var(--muted);white-space:nowrap;font-size:12px;min-width:60px}.badge{font-size:11px;border-radius:6px;padding:2px 6px;background:#17384e;color:#b8d8ee}.badge.hot{background:#3f2525;color:#ffc2c2}.badge.mid{background:#163d37;color:#8ff1d4}
footer{margin-top:18px;color:var(--muted);font-size:12px;display:flex;justify-content:space-between;gap:12px;flex-wrap:wrap}button{background:#16354b;color:#d9efff;border:1px solid #2a506b;border-radius:9px;padding:7px 13px;cursor:pointer}button:hover{background:#1d4560}
@media(max-width:850px){.grid{grid-template-columns:repeat(2,1fr)}.twocol{grid-template-columns:1fr}.hero{grid-template-columns:1fr}.timerbox{border-left:0;border-top:1px solid var(--border);padding:16px 0 0}}
@media(max-width:480px){.grid{grid-template-columns:1fr}.phase{font-size:29px}}
</style></head><body><main>
<header><div><h1>竞拍自动助手 <span style="color:var(--teal)">· 运行看板</span></h1><div class="brandsmall">只读本地状态页 · 数据直接来自运行日志</div></div><div id="modePill" class="pill idle"><span class="dot"></span><span id="modeText">连接中…</span></div></header>
<div id="alert" class="alert hidden"></div>
<section class="hero"><div><div class="eyebrow">CURRENT ACTIVITY</div><div id="phase" class="phase">读取状态…</div><div id="desc" class="desc"></div><div id="runid" class="runid"></div></div><div class="timerbox"><div class="small">本轮倒计时（估算）</div><div id="timer" class="big">--</div><div class="bar"><span id="timerBar"></span></div><div id="labelHint" class="small" style="margin-top:10px"></div></div></section>
<section class="grid">
 <div class="card"><div class="label">最后读取余额</div><div id="funds" class="value accent">—</div></div>
 <div class="card"><div class="label">轮次 / 选中的情报</div><div id="round" class="value smaller">—</div></div>
 <div class="card"><div class="label">场面 / 搭档</div><div id="setup" class="value smaller">—</div></div>
 <div class="card"><div class="label">记录中的程序 / 策略</div><div id="ver" class="value smaller">—</div></div>
</section>
<section class="grid">
 <div class="card"><div class="label">最近报价估值 V</div><div id="est" class="value">—</div></div>
 <div class="card"><div class="label">可承受硬帽</div><div id="cap" class="value warn">—</div></div>
 <div class="card"><div class="label">最后尝试报价</div><div id="attempt" class="value">—</div></div>
 <div class="card"><div class="label">最后实际确认</div><div id="confirm" class="value confirm">—</div></div>
</section>
<section class="twocol">
 <div class="panel"><h2>逐轮报价</h2><div id="rounds"></div></div>
 <div class="panel"><h2>最近活动</h2><ul id="timeline" class="timeline"></ul></div>
</section>
<footer><span>仅展示真实事件；倒计时为根据最后一次快照的本地估算。⏱ 刷新时间 <span id="updated">—</span></span><button onclick="refresh()">立即刷新</button></footer>
</main><script>
const $=id=>document.getElementById(id),money=v=>v==null?'—':Number(v).toLocaleString('zh-CN')+' 竞拍币';
let state=null,receivedAt=0;
function esc(v){return String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));}
function render(s){state=s;receivedAt=performance.now();const mode=s.current_mode||s.mode||'idle';$('modePill').className='pill '+mode;$('modeText').textContent=s.mode_label||'状态未知';$('phase').textContent=s.phase_label||'—';$('desc').textContent=s.description||'';$('runid').textContent=s.run?'最近记录：'+s.run+(s.available_runs>1?'　·　共有 '+s.available_runs+' 局记录':''):'';
document.querySelector('.brandsmall').textContent='只读本地状态页 · 看板 '+s.dashboard_version+' · 配套程序 '+s.build;
document.querySelector('.eyebrow').textContent=s.last_run_status?'历史对局':'当前状态';
const stop=s.stop||{},alert=$('alert');if(stop.active){alert.className='alert';alert.textContent='⏸ 已暂停：'+(stop.reason||'STOP 生效中').replace(/[。.!！]+$/,'')+'。暂停期间不会自动开始或继续对局。';}else if(mode==='error'){alert.className='alert danger';alert.textContent='⚠ 异常停止：'+(s.description||'请查看最近活动');}else if(mode==='stale'){alert.className='alert danger';alert.textContent='⚠ 数据已过期：'+(s.description||'');}else alert.className='alert hidden';
$('funds').textContent=s.funds==null?'—':money(s.funds);$('round').textContent=(s.round==null?'—':(s.round===0?'第 0 轮':'第 '+s.round+' 轮'))+(s.choice?' · '+s.choice:'');$('setup').textContent=(s.funds==null&&!(s.rounds||[]).length)?'尚未进入对局':(s.venue||'—')+' / '+(s.partner||'—')+(s.auto_mode?' · '+s.auto_mode:'');$('ver').textContent=(s.version||s.build||'—')+' / '+(s.strategy||'—');$('est').textContent=money(s.estimate);$('cap').textContent=money(s.cap);$('attempt').textContent=money(s.last_attempt);$('confirm').textContent=money(s.last_confirmed);
const rs=s.rounds||[];if(!rs.length){$('rounds').innerHTML='<div class="none">本局还没有报价记录。</div>';}else{let h='<table><thead><tr><th>轮次</th><th>情报</th><th>尝试报价</th><th>实际确认</th><th>档位</th></tr></thead><tbody>';for(const r of rs){h+='<tr><td>第 '+esc(r.round)+' 轮</td><td>'+esc(r.choice||'—')+'</td><td>'+money(r.attempted)+'</td><td style="color:var(--blue)">'+(r.confirmed==null?'未确认':money(r.confirmed))+'</td><td><span class="badge '+(r.tier==='大红'?'hot':r.tier==='中栏确证'?'mid':'')+'">'+esc(r.tier||'—')+'</span></td></tr>';}$('rounds').innerHTML=h+'</tbody></table>';}
const acts=s.activity||[];if(!acts.length){$('timeline').innerHTML='<div class="none">暂无活动。</div>';}else{$('timeline').innerHTML=acts.map(a=>'<li><time>'+esc((a.time||'').slice(-8)||'—')+'</time><span>'+esc(a.text||a.kind)+'</span></li>').join('');}
$('updated').textContent=new Date(s.server_time*1000).toLocaleTimeString('zh-CN',{hour12:false});tickTimer();}
function tickTimer(){if(!state)return;let t=state.timer;if(t==null){$('timer').textContent='--';$('timerBar').style.width='0%';$('labelHint').textContent=state.mode==='running'?'本阶段无倒计时':'当前无活跃计时';return;}let remain=Math.max(0,t-(performance.now()-receivedAt)/1000);let n=Math.ceil(remain);$('timer').textContent=n+' 秒';$('timer').style.color=n<=10?'var(--red)':'var(--text)';$('labelHint').textContent=n<=0?'快照计时已归零，等待下一次更新':'根据最后快照估算，实际以游戏为准';$('timerBar').style.width=Math.min(100,remain/Math.max(1,t)*100)+'%';}
async function refresh(){try{const r=await fetch('/api/status',{cache:'no-store'});if(!r.ok)throw Error(r.status);render(await r.json());}catch(e){$('modePill').className='pill error';$('modeText').textContent='看板连接断开';$('alert').className='alert danger';$('alert').textContent='无法读取状态接口，请确认看板程序仍在运行。';$('phase').textContent='断开';}}
refresh();setInterval(refresh,1000);setInterval(tickTimer,250);
</script></body></html>"""


def _config_paths(args: argparse.Namespace) -> tuple[Path, list[Path]]:
    base = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent.parent
    cfg_path = Path(args.config) if args.config else base / "dashboard.config.json"
    cfg: dict[str, Any] = {}
    if cfg_path.is_file():
        cfg = json.loads(cfg_path.read_text(encoding="utf-8-sig"))
        if not isinstance(cfg, dict):
            raise ValueError("看板配置必须是 JSON 对象")
    if cfg.get('runs_dir','runs') != 'runs' or cfg.get('stop_files',['STOP']) != ['STOP']:
        raise ValueError('请使用全新配置：仅允许应用目录内的 runs 和 STOP。')
    if args.runs or args.stop:
        raise ValueError('发行版不接受外部数据路径。')
    if args.host != '127.0.0.1':
        raise ValueError('仅允许本机回环地址。')
    runs, stops = base / 'runs', [base / 'STOP']
    for item in (runs,*stops):
        if item.resolve()!=item or item.is_symlink():
            raise ValueError('看板数据路径不可链接到外部。')
    return runs, stops


def make_server(host: str, port: int, runs_dir: Path, stop_files: list[Path], stale_seconds: float = STALE_SECONDS):
    class Handler(BaseHTTPRequestHandler):
        server_version = "AuctionDashboard/" + DASHBOARD_VERSION

        def log_message(self, *args):
            return

        def do_GET(self):
            path = urlparse(self.path).path
            if path == "/api/status":
                body = json.dumps(collect_status(runs_dir, stop_files), ensure_ascii=False).encode("utf-8")
                ctype = "application/json; charset=utf-8"
            elif path in ("/", "/index.html"):
                body, ctype = INDEX_HTML.encode("utf-8"), "text/html; charset=utf-8"
            elif path == "/favicon.ico":
                self.send_response(204)
                self.end_headers()
                return
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'unsafe-inline'; script-src 'unsafe-inline'")
            self.end_headers()
            self.wfile.write(body)

    return ThreadingHTTPServer((host, port), Handler)


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    ap = argparse.ArgumentParser(description="竞拍助手只读可视化状态看板")
    ap.add_argument("--host", default="127.0.0.1", help="监听地址；默认仅本机")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--runs", help=argparse.SUPPRESS)
    ap.add_argument("--stop", action="append", help=argparse.SUPPRESS)
    ap.add_argument("--config", help="看板配置 JSON 路径")
    ap.add_argument("--open", action="store_true", help="启动后自动打开默认浏览器")
    ap.add_argument("--print-status", action="store_true", help="只打印当前状态 JSON 后退出，不启动服务")
    args = ap.parse_args(argv)
    try:
        runs, stops = _config_paths(args)
    except Exception as exc:
        print(f"看板配置错误：{exc}", file=sys.stderr)
        return 2
    if args.print_status:
        print(json.dumps(collect_status(runs, stops), ensure_ascii=False, indent=2))
        return 0
    try:
        httpd = make_server(args.host, args.port, runs, stops)
    except OSError as exc:
        print(f"无法监听 {args.host}:{args.port}：{exc}。可改用 --port 指定其他端口。", file=sys.stderr)
        return 1
    host, port = httpd.server_address[:2]
    url = f"http://{host}:{port}/"
    print("竞拍助手只读状态看板", DASHBOARD_VERSION)
    print("打开地址：", url)
    print("日志目录：", runs)
    print("仅读取事件，不发送鼠标键盘输入；按 Ctrl+C 关闭看板。")
    if args.open:
        try:
            webbrowser.open(url)
        except Exception:
            pass
    try:
        httpd.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        print("\n看板已关闭。")
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
