"""One final plain-text line for both captions and playback."""
import re
import unicodedata

from voice_contract import split_intent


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
# Field names such as "view" and "position" also occur in ordinary dialogue.
# Match those in technical context, not as bare words. Compare enemy handles
# as complete tokens so that, for example, "phase1" remains speakable.
_FIELD = (r"(?:actions?|slots?|grants?|view|contacts?|events?|history|results?|intent|"
          r"persona|party|player|source|mode|goal|perception|policy|position|plan|focus|"
          r"orders?|target|context|epoch|sid|turn|text|say|review)")
_PROTOCOL = re.compile(
    r"(?<![a-z0-9])(?:e\s*[1-9][0-9]{0,14}|t\d+a\d+|json|jsonrpc|can-?speak|"
    r"(?:enemy|target|actor|request|session|controller|world)[ -]?id)(?![a-z0-9])|"
    rf"(?<![a-z0-9]){_FIELD}(?![a-z0-9])['\"]?\s*(?:[:=]|字段|参数|数组|列表|为空|的值|"
    r"为\s*(?:空|零|true|false|null)|(?:is |are )?(?:empty|null|undefined|missing)\b)|"
    rf"(?:字段|参数|数组|列表|协议)\s*['\"]?{_FIELD}(?![a-z0-9])|"
    r"(?<![a-z0-9])(?:view|contacts|history|result|policy|intent)\s*(?:里|中|内|显示|包含)|"
    r"^(?:actions|grants|slots)[.!?。]*$|"
    r"(?<![a-z0-9])(?:actions?|slots?|grants?)\s+(?:array|list|field)\b|"
    r"\bno (?:allowed |available )?actions (?:provided|available|allowed|to execute)\b|"
    r"(?:动作|行动)(?:列表|清单|数组|字段|模板|白名单|候选|选项)|候选(?:动作|行动)|"
    r"(?:可选|可用|可执行)(?:的)?(?:动作|行动)(?:为?空|不足|只有|中没有)|"
    r"(?:没有|未提供|未收到|缺少|无|请提供)(?:任何)?(?:可用|可执行|可选|可以执行)的?(?:动作|行动)|"
    r"(?:敌人|敌方目标|目标)(?:的)?\s*(?:编号|id)|(?:内部|协议)(?:字段|参数)"
)
_WIRE_WORD = re.compile(r"(?<![a-z0-9])(?:actions|slots|grants|picks?|review)(?![a-z0-9])")

# The scheduler owns hand-offs. A model may see an animation or a past busy
# receipt but cannot conclude the player's order is blocked. Drop that line
# only, preserving the selected action and ordinary tactical warnings.
_SCHEDULER = re.compile(
    r"(?:暂时|目前|当前|现在|还|先)?(?:无法|不能|没法|不可|不允许|不支持|没能)(?:直接|立即|强行|被)?(?:打断|中断|插队|抢占)"
    r"(?!敌人|对方|他|它|这招|施法)|"
    r"(?:我|现在|暂时|当前|还)(?:还)?打断不了(?!敌人|对方|他|它)|"
    r"(?:当前|这个|这段|上个|上一个)?(?:任务|指令|动作|动画|施法)(?:还|暂时)?(?:打断不了|停不下来|没结束|尚未结束|尚未完成)|"
    r"(?:上一|前一|当前)?(?:条|个)?(?:任务|指令|命令|动作)(?:还|已经?|仍)?(?:在处理|在执行|在排队|过期|失效|超时|被打断|未完成)|"
    r"(?:我|角色|队友|[一二三四五六七八九十\d]+号)(?:现在|目前|这会儿|当前)?(?:正忙|忙碌|还在忙|被占用)|"
    r"(?:等待|等我|等这|等上)(?:一|个|条|段|前|上|次){0,3}(?:动作|指令|任务|动画)(?:做完|完成|结束|收尾)|"
    r"(?:暂时|当前|现在)(?:无法|不能)执行(?:这条)?(?:命令|指令|动作)|"
    r"(?<![a-z])(?:busy|queued|preempted|deadline|occupancy)(?![a-z])|"
    r"(?:队列已满|战况已(?:经)?过期|无法确认原任务|(?:指令|命令|任务)(?:已|正在)?排队)"
)


def speakable(text: str) -> str | None:
    """Check a validated final say or local feedback, never ACP chunks or logs."""
    if not isinstance(text, str) or not 0 < len(text) <= 160 or not text.isprintable():
        return None
    line = text.strip()
    folded = unicodedata.normalize("NFKC", line).casefold()
    if (not line or _MARKUP.search(folded) or _META.search(folded) or _PROTOCOL.search(folded)
            or (_WIRE_WORD.search(folded) and re.search(r"[\u4e00-\u9fff]", folded))):
        return None
    return line


# These checks are for model dialogue only. The host's own receipt lines are
# allowed to report real outcomes. Never infer a command from any spoken line.
_ACK = re.compile(r"好[的嘞啊呀]?|没问题|收到了?|遵命|明白了?|交给我吧?|这就办|包在我身上")
_WHEN = r"(?:马上|立刻|立马|现在|这就|这便|先|就|会|要|准备|正在|赶紧|这次|等下)"
_MOVE = (r"靠(?:过[去来]|近|拢|上去)|跟(?:上|随|紧|着你)|归队|回(?:去|来|到|防|撤)|"
         r"后退|退(?:后|回|开|到|一|两|几|下|远|点|步|$)|"
         r"过去(?!的|也)|过来|赶(?:到|来|过)|出发|前往|撤退|绕到|冲[过上]|站(?:到|在|住)|守(?:在|住)|"
         r"(?:来|去|上|到)(?:了|[啊啦吧哦]|$)|(?:去|到|往|向)(?:你|那|这|[前后左右])")
_ACT = (r"(?:来|去)?(?:帮你|给你|替你)?(?:打(?:他|它|这|那|敌|目标|$)|攻击|对付|集火|转火|"
        r"收拾|瞄准|保护|掩护|救你|治疗|施法|加血|补血|回血|补一口|奶[你一]|招手|撤销|取消|执行|照做)")
_PROMISE = re.compile(rf"(?:我{_WHEN}{{0,3}}|{_WHEN}{{1,3}})(?:{_MOVE}|{_ACT})")
_ACTOR = r"(?:我|[一二三四五六七八九十\d]+号)?"
_RESULT = re.compile(
    rf"{_ACTOR}(?:已经?|刚刚?|成功)(?:开始|成功)?(?:在路上|在你|{_MOVE}|{_ACT}|"
    r"完成|击杀|击败|打倒|到达|到位|就位|奶上|治好|站好|发出|下达|下令|命中)|"
    rf"{_ACTOR}(?:到位|就位|归队|站好|跟上|奶上|治好|打倒|击杀|击败|靠过去|到达|完成|命中)了|"
    r"我(?:到了|在路上了|回来了|过去了|赶到了)|"
    r"(?:治疗|施法|攻击|指令|任务|行动|站位|归队)(?:已经?)?(?:成功|完成|生效|执行完毕)|"
    r"(?:敌人|目标|他|它)(?:已经?)?(?:被我(?:击杀|击败|打倒|干掉|解决)|倒下|倒了|死了)|"
    rf"{_ACTOR}(?:已经?)?(?:搞定|解决|干掉)了"
)


def filter_intent(intent: dict, *, review: bool = False, ambient: bool = False) -> dict:
    """Filter only the optional line of an already accepted model intent."""
    command, line = split_intent(intent)
    if line is None:
        return command
    line = speakable(line)
    if line is None:
        return command
    if ambient and not command and not review:
        # Keep an independent answer when the model tacks on a promise.
        # Check the entire line for protocol leaks above. Never rescue a
        # fragment of a sentence or change an action acknowledgement.
        sentences = [s.strip() for s in re.split(r"(?<=[。！？!?])", line) if s.strip()]
        if len(sentences) > 1:
            kept = "".join(filter_intent({"say": s}).get("say", "") for s in sentences)
            return filter_intent({"say": kept}) if kept else {}
    normalized = unicodedata.normalize("NFKC", line)
    folded = normalized.replace(" ", "")
    if _SCHEDULER.search(folded.casefold()):
        return command
    clauses = [part for part in re.split(r"[,、。.!;:~]+|(?<=\?)", folded) if part]
    if not command and clauses and all(_ACK.fullmatch(part) for part in clauses):
        return command
    if not command and " " in normalized:
        # Some short battle reports separate a second sentence with a space.
        # Keep the joined clauses too so spaces inside a word cannot hide it.
        clauses.extend(normalized.split()[1:])
    for part in clauses:
        if part.endswith(("?", "吗", "么", "呢", "没")):
            continue
        # The model sometimes omits punctuation after an acknowledgement.
        if prefix := _ACK.match(part):
            part = part[prefix.end():]
        if _RESULT.match(part):
            if not review:
                return command
        elif not command and _PROMISE.match(part):
            return command
    if command and (sum(not _ACK.fullmatch(part) for part in clauses) > 1
                    or re.search(r"然后|接着再|之后|随后|顺便|完(?:了|就|再)|先.+再", folded)):
        # A second promise is not covered by the first order's receipt.
        # Do not truncate a conditional sentence into a different commitment.
        return command | {"say": "收到。"}
    return command | {"say": line}
