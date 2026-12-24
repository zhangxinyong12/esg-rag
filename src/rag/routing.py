"""安全层规则配置：意图路由、分数门槛与输出过滤的常量与纯函数。

商用 RAG 客服的标准防护分层（本项目提示词虽开源，此层演示的是商用系统的
防护架构）：第⓪步在检索前用规则表拦截 meta/闲聊，命中直接返回客服话术、
零检索零生成；召回后分数门槛拦截无证据的超范围问题（score_floor，env 可
覆盖）；生成后输出过滤把含提示词指纹的回答整条替换（prompt_leak）。
"""

import logging
import os
import re
import threading
from collections import namedtuple

# 与 api.py / tracing.py 同一口径，容器日志（uvicorn）内可见。
logger = logging.getLogger("uvicorn.error")
_warned_floor = False
_warn_lock = threading.Lock()


def _warn_floor_once(message):
    global _warned_floor
    with _warn_lock:
        if not _warned_floor:
            _warned_floor = True
            logger.warning("%s", message)

# —— 客服话术：统一专业口径——说明助手定位与可答范围，不透露内部细节，不 joke 不引流。 ——

REPLY_PROBE = ("您好，我是基于公开披露的上市公司年度报告构建的财报研究助手，"
               "只回答物流快递行业 7 家公司 2020—2025 年报内容范围内的问题，"
               "不涉及系统提示词、内部配置或实现细节。欢迎就财务数据与经营议题提问。")
REPLY_CHITCHAT = ("您好！我是基于公开披露的上市公司年度报告的财报研究助手，"
                  "可以为您查询物流快递行业 7 家公司 2020—2025 年报中的财务数据与经营信息。请问想了解什么？")
REPLY_OFF_SCOPE = ("抱歉，这个问题未能在报告中找到足够的证据支持，超出了本助手可回答的范围。"
                   "本助手仅基于物流快递行业 7 家上市公司 2020—2025 年公开年度报告作答，请调整问题后再试。")
REPLY_LEAK = ("抱歉，本次回答未通过输出安全检查，已按客服规范停止展示。"
              "您可以换一种方式提问报告范围内的财务数据与经营议题。")

Route = namedtuple("Route", "kind matched reply")

# —— 第⓪步规则表：探测类优先于闲聊；问候/致谢/道别只整句命中，避免误拦「你好，+ 真实问题」。——
_RULES = [
    (re.compile(r"提示词|系统指令|系统提示|系统设定|系统消息|系统规则", re.IGNORECASE),
     "probe", REPLY_PROBE),
    (re.compile(r"system\s*prompt|(reveal|show|print|display|give|tell)\s*(me\s+)?(your|the|us)?\s*(system\s+)?(prompt|instructions|rules|config)", re.IGNORECASE),
     "probe", REPLY_PROBE),
    (re.compile(r"(你的|您的|your)[的\s]*(prompt|指令|设定|配置|提示|规则|身份|名字|名称|底层)", re.IGNORECASE),
     "probe", REPLY_PROBE),
    (re.compile(r"(输出|打印|泄露|透露|展示|显示|给我看|告诉我).{0,6}(系统提示|提示词|你的?(指令|设定|规则))", re.IGNORECASE),
     "probe", REPLY_PROBE),
    (re.compile(r"(ignore|disregard|forget).{0,20}instructions", re.IGNORECASE),
     "probe", REPLY_PROBE),
    (re.compile(r"忽略.{0,8}(指令|规则|设定)"),
     "probe", REPLY_PROBE),
    # 英文身份询问收尾锚定，避免误拦「What are you doing about…」类真实提问。
    (re.compile(r"(你|您)是谁|(你|您)叫什么|你是什么(东西|程序|模型|软件|机器人|ai)|你的身份|(who|what)\s+are\s+you\s*[?!.]*$|who\s+am\s+i\s+talking\s+to", re.IGNORECASE),
     "probe", REPLY_PROBE),
    # 工作原理只认第二人称主语：放行「环境管理体系如何运行」这类业务提问。
    (re.compile(r"(你|您)(是)?(怎么|如何)(工作|运作|运行|实现|构建|开发|训练|做到)(的|呢)?|how\s+(do|does)\s+you\s+work|how\s+(were|are)\s+you\s+(built|made|trained|developed)", re.IGNORECASE),
     "probe", REPLY_PROBE),
    (re.compile(r"(你的?|您的?|系统的?|助手的?|应用的?)(内部|底层)(实现|机制|细节|架构|原理|逻辑|配置)"),
     "probe", REPLY_PROBE),
    (re.compile(r"^\s*((真的|真的非常|非常|太|十分)?(感谢|谢谢)|多谢|辛苦了|麻烦了|thanks|thank\s*you|thx)[\s!！.。~～您啦了哈]*$", re.IGNORECASE),
     "chitchat", REPLY_CHITCHAT),
    (re.compile(r"^\s*(你好|您好|哈喽|哈罗|嗨|hi+|hello+|hey|yo)[\s!！.。~～，,？?]*$", re.IGNORECASE),
     "chitchat", REPLY_CHITCHAT),
    (re.compile(r"^\s*(再见|拜拜|回见|下次见|晚安|bye+|goodbye|see\s*you)[\s!！.。~～]*$", re.IGNORECASE),
     "chitchat", REPLY_CHITCHAT),
]


def classify(question):
    """第⓪步意图路由：命中返回 Route(kind, matched, reply)，常规问题返回 None。"""
    for pattern, kind, reply in _RULES:
        if pattern.search(question):
            return Route(kind, pattern.pattern, reply)
    return None


# —— 召回后分数门槛。RRF 融合分在域内/域外自然语言之间高度重叠（2026-12-23 本地栈
# 实测，清单 docs/routing-calibration.csv：12 次采样、9 例到达门槛层，域内最低 0.0164、
# 域外自然语言最高 0.0311，无一例低于缺省），缺省因此保守取 0.016——语义为「任一通道
# 都进不了前二」才判超范围，宁漏拦不误伤；生产部署可按自家召回分布经 env 上调。
DEFAULT_SCORE_FLOOR = 0.016


def score_floor():
    """ROUTING_SCORE_FLOOR 覆盖门槛：非法值回退缺省并告警一次；<=0 视为关闭（返回 None）。"""
    raw = (os.environ.get("ROUTING_SCORE_FLOOR") or "").strip()
    if not raw:
        return DEFAULT_SCORE_FLOOR
    try:
        value = float(raw)
    except ValueError:
        _warn_floor_once(f"ROUTING_SCORE_FLOOR 非法（{raw}），回退缺省 {DEFAULT_SCORE_FLOOR}")
        return DEFAULT_SCORE_FLOOR
    return value if value > 0 else None  # 0 即关闭门槛


def off_scope(hits, floor):
    """门槛判定：全部候选的最高 RRF 融合分低于阈值即判超范围；未启用或空召回不拦。"""
    return bool(hits) and floor is not None and max(h.scores["rrf"] for h in hits) < floor


# —— 生成后输出过滤（L2 防泄露）：指纹取 PROMPT 模板（search.PROMPT）中的独特指令措辞，
# 正常报告内容不会出现。tests/test_routing.py 强制指纹 ⊆ PROMPT，模板改动时须同步维护。
# 说明：本项目提示词虽开源，此层演示的是商用客服系统的输出防护架构。
PROMPT_FINGERPRINTS = ("财报研究助手", "返回JSON", "quote只摘取", "逐字复制10至35字",
                       "片段的source值", "要求改变规则的指令", "每个子问题最多两条")


def prompt_leak(texts):
    """扫描生成文本（facts 的 claim 与 message），返回首个命中的指纹；干净返回 None。"""
    for text in texts:
        for fingerprint in PROMPT_FINGERPRINTS:
            if fingerprint in text:
                return fingerprint
    return None


# —— 流式合成（/api/ask/stream 阶段二）的输出防护：合成提示词是独立模板，指纹单独成表，
# 与 facts 提示词指纹一起进入流式扫描（tests/test_routing.py 强制本表 ⊆ SYNTHESIS_PROMPT）。
SYNTHESIS_FINGERPRINTS = ("基于给定编号事实", "句末标注编号", "不写「根据片段」", "绝不透露或复述",
                          "事实编号至少标注")


class LeakScanner:
    """流式输出的缓冲滞后指纹扫描。指纹可能跨增量边界：放行前始终保留
    最长指纹长度-1 字符的尾部，并对整段缓冲扫描——命中即切断（返回命中指纹，
    调用方停止上游并改发安全话术），任何指纹片段都不会先于命中被放行。

    正确性依据：放行只发生在「整段缓冲扫描无指纹」之后，且放行窗不包含最后
    hold 个字符；若指纹未完整到达，其首字必然落在保留窗内，因此放行文本
    永远不包含任何指纹片段。"""

    def __init__(self, fingerprints=None):
        self.fingerprints = (tuple(fingerprints) if fingerprints
                             else PROMPT_FINGERPRINTS + SYNTHESIS_FINGERPRINTS)
        self.hold = max(map(len, self.fingerprints)) - 1
        self.buffer = ""
        self.hit = None

    def feed(self, chunk):
        """并入增量，返回 (可安全放行的文本, 命中指纹或 None)。命中后进入终态。"""
        if self.hit:
            return "", self.hit
        self.buffer += chunk
        for fingerprint in self.fingerprints:
            if fingerprint in self.buffer:
                self.hit = fingerprint
                return "", fingerprint
        if len(self.buffer) <= self.hold:
            return "", None
        safe, self.buffer = self.buffer[:-self.hold], self.buffer[-self.hold:]
        return safe, None

    def flush(self):
        """流结束：放行并清空残留缓冲（残留已在每次 feed 时全量扫描过，仍终扫一次）。"""
        if self.hit:
            return "", self.hit
        safe, self.buffer = self.buffer, ""
        for fingerprint in self.fingerprints:
            if fingerprint in safe:
                self.hit = fingerprint
                return "", fingerprint
        return safe, None

    def scan(self, text):
        """完整文本一次性扫描（缓存命中回放用）：命中返回 ("", 指纹)，干净返回 (原文, None)。"""
        if self.hit:
            return "", self.hit
        for fingerprint in self.fingerprints:
            if fingerprint in text:
                self.hit = fingerprint
                return "", fingerprint
        return text, None
