"""问答全过程收集器。debug 模式记录第⓪步意图路由（routing）、范围解析（scope）、
查询分解（decompose）与 8 个检索生成阶段
（embed/recall/rerank/context/prompt/generate/verify）的中间产物与耗时；
流式问答（/api/ask/stream）额外记录阶段二合成（synthesis）。
只增不改——不参与任何检索或生成决策，trace 为 None 时路径与现状完全一致。"""
import time

VERSION = 1
STAGES = ("routing", "scope", "decompose", "embed", "recall", "rerank", "context",
          "prompt", "generate", "verify", "synthesis")


class _Stage:
    def __init__(self, trace, name):
        self.trace, self.name, self.start = trace, name, None

    def __enter__(self):
        self.trace.stages.setdefault(self.name, {})
        self.start = time.perf_counter()
        return self

    def __exit__(self, *exc):
        # 阶段抛错（如上游 503）同样记录已耗时间，供部分过程如实展示。
        ms = (time.perf_counter() - self.start) * 1000
        self.trace.stages[self.name]["ms"] = round(ms, 1)
        return False


class PipelineTrace:
    def __init__(self):
        self.stages = {}

    def stage(self, name):
        return _Stage(self, name)

    def set(self, name, **fields):
        self.stages.setdefault(name, {}).update(fields)

    def to_dict(self):
        return {"version": VERSION, "stages": self.stages}
