"""LLM 兼容性小工具：给 vLLM/Qwen 类模型关思考、截断超长上下文。"""
import os


def thinking_off_extra_body():
    """LLM_DISABLE_THINKING=1 时返回 vLLM 兼容的 extra_body，否则 None。

    Qwen3.5/3.6 系列 chat template 默认开 thinking；主持/纪要/KB 的调用
    没有传关闭参数时会把思考文本当回答播出来。
    """
    flag = os.getenv("LLM_DISABLE_THINKING", "").strip().lower()
    if flag in ("1", "true", "yes", "on"):
        return {"chat_template_kwargs": {"enable_thinking": False}}
    return None


def truncate_context(text, limit=4000):
    """按字符截断上下文，保留最近的部分（会议记录越长越靠后越相关）。"""
    if text is None:
        return ""
    text = str(text)
    return text[-limit:] if len(text) > limit else text
