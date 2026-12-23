# -*- coding: utf-8 -*-
"""Windows 入口。菜单、命令行与候选包共用暂停标记和日志目录。"""
from __future__ import annotations

import sys
import re
from decimal import Decimal
from pathlib import Path

if __package__ in (None, ''):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from autoplayer.deployment import BUILD, pause_reason, resolve_layout, resume_manually, stop_token
from autoplayer.player import main
from autoplayer.identity import aliases
from autoplayer.series import run_series, MAX_GAMES
from autoplayer.strategy import STRATEGY_VERSION


def confirmed(text: str) -> bool:
    return (text or '').strip().lstrip('\ufeff').upper() in {'YES', 'Y', '是', '确认'}


def show_status(layout):
    print(f'程序 {BUILD} | 策略 {STRATEGY_VERSION}')
    print('运行目录：', layout.runtime)
    print('日志目录：', layout.control / 'runs')
    print('昵称配置：', '已设置 AUCTION_PLAYER_ALIASES' if aliases() else '未手动设置，任务授权后将从大厅读取并请本人确认')
    flag = layout.paused_at()
    if flag:
        print('【已暂停】', pause_reason(flag))
        print('暂停文件：', flag)
        print('如需继续，请选 5 解除暂停，再单独选择运行方式。')
    else:
        print('【未暂停】如需阻止后续输入，可选 5 暂停，或创建：', layout.stop)
    if layout.ready_marker().is_file():
        print('发现桥就绪标记；尚未测试连接。')
    else:
        print('未找到桥就绪标记，请检查运行目录及管理员桥。')


def manage_pause(layout):
    flag = layout.paused_at()
    if not flag:
        with layout.stop.open('x', encoding='utf-8') as f:
            f.write('用户通过菜单手动暂停。')
        print('已暂停。已发出的输入无法撤回。')
        return
    token = stop_token(flag)
    print('暂停原因：', pause_reason(flag))
    print('这会解除共用此目录的程序的暂停。请先确认没有其他任务在运行。')
    answer = input('仅解除暂停，不开局。输入 RESUME 或 解除暂停 确认，其他输入取消：')
    archived = resume_manually(layout, flag, token, answer)
    if not archived:
        print('已取消，继续暂停。')
    elif layout.paused_at():
        print('还有另一处暂停标记，仍不会运行：', layout.paused_at())
    else:
        print('已解除暂停，旧标记已归档。尚未开始游戏。')


def parse_target(value):
    value = value.strip().replace('，',',')
    if re.fullmatch(r'[0-9]{1,8}(?:\.[0-9]{1,4})?万',value):
        return int(Decimal(value[:-1])*10000)
    if re.fullmatch(r'[0-9]{1,12}|[0-9]{1,3}(?:,[0-9]{3}){1,3}',value):
        return int(value.replace(',',''))
    return 0


def play_menu(layout, choice='1'):
    if layout.paused_at():
        print('已暂停，未发送任何请求。请先选 5 解除暂停。')
        return
    layout.require_runtime()
    count, target = 1, None
    if choice == '2':
        raw = input(f'局数（1～{MAX_GAMES}）：').strip()
        if not re.fullmatch(r'[0-9]{1,3}',raw) or not 1 <= int(raw) <= MAX_GAMES:
            print('已取消，局数无效。')
            return
        count = int(raw)
    elif choice == '3':
        target = parse_target(input('目标总余额（例如 1500万 或 15000000）：'))
        if target <= 0:
            print('已取消，目标金额无效。')
            return
    print(f'目标余额 {target:,}，达到即停，最多 {MAX_GAMES} 局。' if target else f'计划运行 {count} 局。')
    print('请停在大厅。自动识别搭档，优先最高可用场，默认预览。上限：跳蚤100万 / 安禾300万 / 奇珍600万。')
    print('奇珍确证大红含费风险预算不超过核验下界10%及50万，识别有误时可能超出。Ctrl+C 停止。')
    if not confirmed(input('确认控制鼠标键盘并开始？[y/N]：')):
        print('已取消，未发送任何输入。')
        return
    if layout.paused_at() or resolve_layout() != layout:
        print('已暂停或运行目录发生变化，本局取消。')
        return
    result = run_series(layout,count,target)
    label = {'target_reached':'已达到目标余额','target_limit':'已达本次局数安全上限，尚未达标',
             'stopped_by_flag':'已暂停','completed':'已完成',
             'stopped_receipt_missing':'未收到完整报价回执，已停止',
             'stopped_hall_balance_missing':'回厅余额不明，已停止',
             'stopped_partner_mismatch':'搭档与局内情报不一致，已停止',
             'stopped_lobby_changed_before_match':'匹配前大厅发生变化，未开局'}.get(result['status'],result['status'])
    print(f"{label} | 正常完成 {result['completed_games']} 局 | 有放弃轮次 {result.get('games_with_skips',0)} 局 | 最后读取余额 {result['balance']}")


def menu():
    while True:
        print('\n================ 竞拍自动助手 ================')
        layout = resolve_layout()
        print(f'{BUILD} | {"已暂停" if layout.paused_at() else "待命"} | 自动选场、识别搭档、预览')
        print('1. 单局运行\n2. 按局数运行\n3. 按目标金额运行')
        print('5. ' + ('解除暂停（单独确认，不开局）' if layout.paused_at() else '暂停后续输入'))
        print('0. 退出')
        choice = input('请选择：').strip().lstrip('\ufeff')
        if choice.lower() in ('', '0', 'q'):
            break
        try:
            if choice in ('1','2','3'):
                play_menu(layout,choice)
            elif choice == '5':
                manage_pause(layout)
            else:
                print('请选择 1、2、3、5 或 0。')
        except (EOFError, KeyboardInterrupt):
            raise
        except Exception as exc:
            print('已中止：', type(exc).__name__, str(exc)[:500])


if __name__ == '__main__':
    try:
        if len(sys.argv) == 1:
            menu()
        elif sys.argv[1:] == ['--status']:
            show_status(resolve_layout())
        else:
            main()
    except (EOFError, KeyboardInterrupt):
        print('\n已退出。')
    except (OSError, RuntimeError, ValueError) as exc:
        print('启动已中止：', exc)
        if len(sys.argv) == 1 and sys.stdin.isatty():
            input('按回车退出…')
        raise SystemExit(1)
