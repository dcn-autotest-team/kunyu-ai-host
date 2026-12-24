"""ASR 开局失败的分类错误（#934）。

独立于 host.runner 的轻量模块：路由层/单测可以只按错误类型分类，
不需要加载 runner 的媒体依赖。
"""

#: 给编导的中文可行动提示。与 LLM 问答、TTS、渲染等启动失败分开归类。
ASR_UNAVAILABLE_MESSAGE = "听会服务（ASR）暂不可用，可先用「仅播放」开会，或检查 ASR 服务后重试。"


class ASRUnavailableError(RuntimeError):
    """ASR 上游在开局阶段不可达/未连接（不是问答 LLM 失败）。"""

    code = "asr_unavailable"

    def __init__(self, detail=""):
        self.detail = " ".join(str(detail or "").split()) or "ASR unavailable"
        super().__init__(ASR_UNAVAILABLE_MESSAGE)
