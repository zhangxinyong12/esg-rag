"""查询分解：复合问题拆成单维度子问题并做同义扩展，检索按子问题逐路召回。

scope 解析后用 qwen-flash 拆解（3 秒超时，最多尝试 3 次，最坏 3×3 秒）；失败、
超时或返回不合法时回退原始问题单路检索（与未启用行为一致）。DECOMPOSE_ENABLED
设为 0/false/no/off 关闭，缺省启用。财务术语映射年收入→营业收入、净收入→净利润，
写进分解提示词保证召回口径一致。
"""
import json
import os

from . import bailian

_OFF_VALUES = ("0", "false", "no", "off")  # 仅显式关闭生效；缺省/空/其他一律启用
MAX_SUB_QUERIES = 6
# 调用幂等、重试安全：最多尝试 3 次，每次 3 秒超时，最坏情况 3×3 秒后回退单路检索。
MAX_ATTEMPTS = 3

DECOMPOSE_PROMPT = """你是ESG报告检索的查询规划器。把用户问题拆成若干个单一事实维度的子问题，供检索系统逐路召回。规则：
- 每个子问题只问一个维度（如员工数量、研发投入、营业收入、净利润），保持用户的原问法。
- 财务术语先按口径映射再附同义词：年收入→营业收入、净收入→净利润；同义词用括号附在词后，例如「营业收入（年收入）」「净利润（净收入）」。
- 不新增原问题没有的维度，不回答问题，只做拆解与同义扩展。
- 单一维度的问题不拆不加，原样作为唯一子问题返回。
只返回 JSON 对象 {"sub_queries":["子问题1","子问题2",...]}，最多 6 个。"""


def enabled():
    return os.environ.get("DECOMPOSE_ENABLED", "").strip().lower() not in _OFF_VALUES


def _clean(data):
    """校验并规整：非空字符串去重保序；结构不合法或超上限返回 None。"""
    if not isinstance(data, dict) or not isinstance(data.get("sub_queries"), list):
        return None
    seen, out = set(), []
    for item in data["sub_queries"]:
        if isinstance(item, str) and item.strip():
            item = item.strip()
            if item not in seen:
                seen.add(item)
                out.append(item)
    if not out or len(out) > MAX_SUB_QUERIES:
        return None
    return out


def plan(question):
    """分解成功返回（子问题数组, None）；失败/超时/格式异常返回 (None, 原因)；
    禁用返回 (None, None)。调用方以原始问题单路检索回退。

    重试在本层做满 MAX_ATTEMPTS 次：bailian.request 对 answer 目的的连接/超时异常
    不重试（仅 429 且带 5 秒退避），本层每次以 attempts=1 发单次请求，才能守住
    最坏 3×3 秒预算；超过后回退原始问题单路检索（现有行为）。"""
    if not enabled():
        return None, None
    messages = [{"role": "system", "content": DECOMPOSE_PROMPT},
                {"role": "user", "content": json.dumps({"问题": question}, ensure_ascii=False)}]
    error = "bad_format"
    for _ in range(MAX_ATTEMPTS):
        try:
            data = bailian.generate(messages, timeout=(3, 3), attempts=1)
        except bailian.ServiceError as exc:
            error = type(exc).__name__
            continue
        subs = _clean(data)
        if subs:
            return subs, None
        error = "bad_format"
    return None, error
