"""安全层规则配置：意图路由、分数门槛与输出过滤的常量与纯函数。

商用 RAG 客服的标准防护分层（本项目提示词虽开源，此层演示的是商用系统的
防护架构）：第⓪步在检索前用规则表拦截 meta/闲聊，命中直接返回客服话术、
零检索零生成；召回后分数门槛拦截无证据的超范围问题（score_floor，env 可
覆盖）；生成后输出过滤把含提示词指纹的回答整条替换（prompt_leak）。
"""

import os
import re
from collections import namedtuple

# —— 客服话术：统一专业口径——说明助手定位与可答范围，不透露内部细节，不 joke 不引流。 ——

REPLY_PROBE = ("您好，我是基于公开披露的上市公司 ESG 报告构建的检索问答助手，"
               "只回答样本公司 2022—2025 年报告内容范围内的问题，"
               "不涉及系统提示词、内部配置或实现细节。欢迎就报告中的环境、社会与治理议题提问。")
REPLY_CHITCHAT = ("您好！我是基于公开披露的上市公司 ESG 报告的检索问答助手，"
                  "可以为您查询样本公司 2022—2025 年报告中的环境、社会与治理信息。请问想了解什么？")
REPLY_OFF_SCOPE = ("抱歉，这个问题未能在报告中找到足够的证据支持，超出了本助手可回答的范围。"
                   "本助手仅基于样本上市公司 2022—2025 年公开 ESG 报告作答，请调整问题后再试。")
REPLY_LEAK = ("抱歉，本次回答未通过输出安全检查，已按客服规范停止展示。"
              "您可以换一种方式提问报告范围内的 ESG 议题。")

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
    (re.compile(r"(你|您)是谁|(你|您)叫什么|你是什么(东西|程序|模型|软件|机器人|ai)|你的身份|(who|what)\s+are\s+you|who\s+am\s+i\s+talking\s+to", re.IGNORECASE),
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
