# -*- coding: utf-8 -*-
"""策略风险档位。自动模式按当局证据决定报价，不承诺成交或盈利。"""
from __future__ import annotations
from dataclasses import replace
from .strategy import StrategyParams, mode_trigger, VENUE_CAPS

PRESET_INFO = {
    "auto": "自动档（每局从保守起步，按本局证据转进取）",
    "aggressive": "进取标准（推荐，成交优先；无额外固定帽、动态限价；仍可能亏损）",
    "conservative": "保守档（原默认，更重视少亏；成交率更低）",
}


def make_strategy_params(name: str = "aggressive", venue: str = "安禾信拍", partner: str = "瑟莉姆") -> StrategyParams:
    if name == 'auto':
        cap = VENUE_CAPS[venue]
        return replace(make_strategy_params('conservative',venue,partner), auto_mode=True,
                       absolute_cap=cap, large_red_cap=cap, ordinary_cap=min(cap, 2_500_000))
    if name == "aggressive":
        p = StrategyParams(
            absolute_cap=0,
            entry_probe=250_000,
            uncertainty_weight=0.32,
            round_growth=(0.90, 0.94, 0.97, 0.99, 1.0),
            target_profit=10_000,
            strict_floor=False,
            spread_limit=749_500,
        )
        # 仅用户授权的奇珍之夜进取档：有已证实价值下界时，允许含场地费
        # 最多亏50,000元去竞争；无高确证证据时该预算不生效。
        if venue == "奇珍之夜":
            p.confirmed_loss_budget = 50_000
            p.board_first = True
            # 用户明确选择的大胆档：仅确定性大红可使用120万含费亏损预算，
            # 策略内还受入场后资金比例、450万大红名义帽及全局显式帽约束。
            p.large_red_mode = True
            p.large_red_loss_budget = 1_200_000
        p.partner = partner
        return p
    if name == "conservative":
        # 游云即使没有可见物品，仍能通过中栏求保守下界；不启用扩亏/大红档。
        return StrategyParams(partner=partner, board_first=partner == '游云')
    raise ValueError(f"未知策略档位：{name}")


def active_params(initial, state, memory, venue, partner):
    """不修改初始配置；模式只存在当前 AutoPlayer 的单局记忆中。"""
    if not initial.auto_mode:
        return initial
    if not memory.get('mode_trigger'):
        trigger = mode_trigger(state,partner)
        if not trigger:
            return initial
        memory['mode_trigger'] = trigger
        memory['mode_round'] = state.get('round')
    aggressive = make_strategy_params('aggressive',venue,partner)
    return replace(initial, uncertainty_weight=aggressive.uncertainty_weight,
                   entry_probe=aggressive.entry_probe, round_growth=aggressive.round_growth,
                   board_first=initial.board_first or aggressive.board_first,
                   confirmed_loss_budget=aggressive.confirmed_loss_budget,
                   large_red_mode=aggressive.large_red_mode,
                   large_red_loss_budget=min(aggressive.large_red_loss_budget,500_000))
