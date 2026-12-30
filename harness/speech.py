"""One final plain-text line for both captions and playback."""
import re
import unicodedata


# Match on a folded copy only. Reject the whole line, including an otherwise
# harmless prefix. Never strip tags to recover a possible instruction inside.
_MARKUP = re.compile(
    r"[<>{}\[\]\\\x60|]|~~~|://|&(?:#\w+|\w+);|(?<![a-z0-9])/[a-z]|"
    r"[a-z]_[a-z]|(?:session|terminal|fs)/|(?:^|\s)@[a-z]|"
    r"(?:^|\s)(?:[$#*-]\s|\*\*)"
)
_META = re.compile(
    r"(?<![a-z])(?:"
    r"analysis|reasoning|chain of thought|"
    r"jsonrpc|traceback|stderr|stdout|debug|diagnostics?|[a-z]*(?:error|exception)|"
    r"tools?[ .-]?(?:calls?|results?|outputs?)|function[ .-]?call|"
    r"api[ -]?key|bearer|powershell|cmd\.exe"
    r")(?![a-z])|"
    r"(?<![a-z])(?:user|assistant|developer|system|model|final|say|action|role|content|"
    r"intent|think(?:ing)?|thoughts?|tools?|function|result|warn(?:ing)?|info|trace|"
    r"status|code|method|token|log)(?:['\"]?\s*[:=]|\s+to=)|"
    r"^(?:thinking|思考中)(?:\s*\.{2,}|$)|"
    r"工具(?:调用|输出|结果|返回)|调用工具|(?:内部|模型)(?:思考|推理)|"
    r"思维链|(?:思考|推理)(?:过程|步骤)|"
    r"(?:思考|分析|推理|系统|助手|工具|诊断|调试|错误|日志|命令|指令|输出)(?:信息)?\s*[:=】]"
)


def speakable(text: str) -> str | None:
    """Check a validated final say or local feedback, never ACP chunks or logs."""
    if not isinstance(text, str) or not 0 < len(text) <= 160 or not text.isprintable():
        return None
    line = text.strip()
    folded = unicodedata.normalize("NFKC", line).casefold()
    if not line or _MARKUP.search(folded) or _META.search(folded):
        return None
    return line
