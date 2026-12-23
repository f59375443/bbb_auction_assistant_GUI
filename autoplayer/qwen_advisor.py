# -*- coding: utf-8 -*-
"""Qwen 顾问：只接收 OCR 结构化摘要 + 本地基线提议，不接触鼠标键盘。

通过本机 Ollama HTTP 接口调用。实时回合中默认极短超时，超时即熔断回退到本地策略；
绝不让本地小模型的延迟拖垮60秒回合。所有建议仍需 strategy.guard_advice 校验。
"""
from __future__ import annotations
import json, time, urllib.request, urllib.error
from typing import Any


class QwenAdvisor:
    def __init__(self, model: str = "qwen3.8:27b", base_url: str = "http://127.0.0.1:11434",
                 timeout_s: float = 2.5, enabled: bool = True):
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.timeout_s = float(timeout_s)
        self.enabled = enabled
        self.failures = 0
        self.healthy = enabled

    def health(self) -> bool:
        try:
            with urllib.request.urlopen(self.base_url + "/api/tags", timeout=min(2.0, self.timeout_s)) as r:
                return r.status == 200
        except Exception:
            return False

    def advise(self, state: dict[str, Any], proposal: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
        """返回（建议JSON或None, 元说明）。任何异常都不抛给游戏主循环。"""
        if not self.enabled or not self.healthy:
            return None, "Qwen未启用或已熔断"
        screen = state.get("screen")
        if screen == "choice":
            question = ("你是竞拍小游戏的文本顾问。只能看下述OCR摘要并建议，不能操作电脑。"
                        "请比较选项卡，只输出一行JSON：{\"action\":\"choose_info\",\"index\":1到3}"
                        "不要输出其他文字。\n" + _state_brief(state) + f"\n本地基线建议：选项{proposal.get('index')}")
        elif screen == "bidding":
            question = ("你是竞拍小游戏的文本顾问。只能看下述OCR摘要并建议，不能操作电脑。"
                        "硬规则：报价不得超过本地基线给出的硬帽，不得超过已揭示价值上界；不能把机械上界当真实价值。"
                        "请只输出一行JSON：{\"action\":\"bid\",\"amount\":整数}，amount=0表示放弃本轮。"
                        "若没有把握，直接同意本地基线。\n" + _state_brief(state) +
                        f"\n本地基线：建议{proposal.get('amount')}，硬帽{proposal.get('cap')}，依据{proposal.get('reason')}")
        else:
            return None, "非决策画面，不询问Qwen"
        body = {"model": self.model, "stream": False, "think": False,
                "messages": [{"role": "user", "content": question}],
                "options": {"temperature": 0, "num_predict": 48}}
        req = urllib.request.Request(self.base_url + "/api/chat", data=json.dumps(body).encode("utf-8"),
                                     headers={"Content-Type": "application/json"})
        t0 = time.perf_counter()
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            text = (data.get("message") or {}).get("content", "")
            # 只取首个JSON对象，防止模型加解释。
            m = text[text.find("{"): text.rfind("}") + 1] if "{" in text and "}" in text else ""
            adv = json.loads(m)
            self.failures = 0
            return adv, f"Qwen回复 {time.perf_counter()-t0:.2f}s: {text[:180]}"
        except Exception as exc:
            self.failures += 1
            # 实时连续失败/超时则熔断，避免每轮拖到超时。
            if self.failures >= 1:
                self.healthy = False
            return None, f"Qwen不可用/超时({type(exc).__name__}: {exec_info(exc)})，回退本地策略并熔断：{time.perf_counter()-t0:.2f}s"


def exec_info(exc: BaseException) -> str:
    return str(exc)[:160]


def _state_brief(state: dict[str, Any]) -> str:
    from .vision import state_text
    return state_text(state, max_ocr_chars=2200)
