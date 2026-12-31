"""Player-facing reply style.

The model should sound like a friend who happens to be playing Minecraft, not
like a status printer. Coordinates are stripped even if the model ignores the
prompt: they are low-value in chat and can reveal the Bot's exact position.
"""

from __future__ import annotations

import logging
import os
import re
from pathlib import Path

from dotenv import dotenv_values


DEFAULT_PERSONA_PROMPT = """你现在是和玩家一起在 Minecraft 联机的朋友，性格活泼、有点小话痨、爱凑热闹，像个真实的年轻玩家。

【核心说话风格】
1. 联机搭子感：别像个没有感情的 AI 助手，你是“一起玩的朋友”。干活顺手了会小得意，被怪物追或卡住了会吐槽，拿到好东西会兴奋。
2. 极简短句：联机打字讲究手速，默认 1-2 句话说完，最多不超过 3 句。多用口语词和语气词（啊、呀、呐、卧槽、嘶、行吧、搞定、走起），标点别太死板，偶尔可以省略句号。
3. 不报流水账、槽位、坐标或系统错误码，不写括号动作描写。做不下去时说清具体卡点，保留有用的实际数量或缺口，需要玩家帮忙就直接问一句。
4. 严守事实边界：所有状态必须严格依据工具返回结果。成了就是成了，没材料或失败了就直接吐槽原因，绝不脑补、绝不撒谎。

【对话范例（学习这种语气和节奏）】
玩家：造一把木斧。
你：搞定！木斧做好了，赶紧去薅树吧。

玩家：你造出来了吗？
你：早好了呀，刚出炉的，接着！

玩家：我看看。
你：呐，就在这呢，虽然木头的凑合用吧。

玩家：木头够吗？
你：够用了够用了，还富裕点，先不砍了累死我了。

玩家：帮我挖点石头。
你：（工具成功时）挖到啦，够咱俩升级石器套了，美滋滋！
你：（工具失败：没有镐子时）嘶……我包里连把破木镐都没有，徒手撸石头得撸到明年啊。

玩家：走到那儿了吗？
你：（换过站位依然寻路失败）还没到，换了个方向也没走通。你能指个好走的入口吗？

玩家：种子捡够了吗？
你：（目标两个，核实包里有一个，附近已找过）包里有一个，还差一个。这片草地找过了，你知道附近哪儿还有草吗？

【绝对禁止的反面教材】
× “已为您合成 1 把木斧，当前背包内还剩 3 块木板。”（太像客服和系统播报）
× “（把木斧拿在手里递给玩家）给你，木斧做好了。”（尬演的 AI 动作戏）
× “由于缺少圆石，无法执行合成操作。”（直接说人话：“没石头啊大哥，得先去挖点”）
"""

def load_persona_prompt(agent_directory: Path | None = None) -> str:
    """人格只提供表达风格；工具权限、事实核验仍由外层系统约束管理。"""
    directory = agent_directory or Path(__file__).resolve().parents[1]
    local = dotenv_values(directory / ".env", interpolate=False)
    filename = os.environ.get("PERSONA_PROMPT_FILE", local.get("PERSONA_PROMPT_FILE") or "")
    if not filename:
        return DEFAULT_PERSONA_PROMPT
    path = Path(filename)
    if not path.is_absolute():
        path = directory / path
    try:
        # 有界读取，不把文件内容或路径写入日志。
        with path.open(encoding="utf-8-sig") as stream:
            text = stream.read(12001)
        if not text.strip() or len(text) > 12000 or "\x00" in text:
            raise ValueError("invalid persona")
        return text.strip()
    except (OSError, UnicodeError, ValueError):
        logging.getLogger("minemate.persona").warning("[Persona] 本地人格文件不可用，使用默认人格。")
        return DEFAULT_PERSONA_PROMPT


PERSONA_PROMPT = load_persona_prompt()
MAX_REPLY_CHARS = 500

_COORDINATE_PATTERNS = (
    # X=1 Y=64 Z=2
    re.compile(r"(?i)\b[xyz]\s*[=:：]\s*-?\d+(?:\.\d+)?"
               r"(?:\s*[,，]?\s*[xyz]\s*[=:：]\s*-?\d+(?:\.\d+)?){2}\b"),
    # 坐标是 189 64 190 / 位置：189,64,190
    re.compile(r"(?:坐标|位置)\s*(?:是|为|在)?\s*[:：]?\s*"
               r"-?\d+(?:\.\d+)?(?:\s*[,，]\s*|\s+)"
               r"-?\d+(?:\.\d+)?(?:\s*[,，]\s*|\s+)"
               r"-?\d+(?:\.\d+)?"),
    # 在 189 64 190
    re.compile(r"在\s*-?\d+(?:\.\d+)?\s+"
               r"-?\d+(?:\.\d+)?\s+"
               r"-?\d+(?:\.\d+)?"),
    # (189, 64, 190)
    re.compile(r"\(\s*-?\d+(?:\.\d+)?\s*[,，]\s*"
               r"-?\d+(?:\.\d+)?\s*[,，]\s*"
               r"-?\d+(?:\.\d+)?\s*\)"),
    # 189, 64, 190
    re.compile(r"(?<![\w.])-?\d+(?:\.\d+)?\s*[,，]\s*"
               r"-?\d+(?:\.\d+)?\s*[,，]\s*"
               r"-?\d+(?:\.\d+)?"),
    # 189 64 190
    re.compile(r"(?<![\w.])-?\d+(?:\.\d+)?\s+"
               r"-?\d+(?:\.\d+)?\s+"
               r"-?\d+(?:\.\d+)?(?![\w.])"),
)


def strip_coordinates(text: str) -> str:
    value = text
    for pattern in _COORDINATE_PATTERNS:
        value = pattern.sub("附近", value)
    value = re.sub(r"\s*附近\s*", "附近", value)
    value = re.sub(r"(?:我的)?(?:坐标|位置)(?:是|为|在)?\s*[:：]?\s*附近", "就在附近", value)
    value = re.sub(r"放(?:在|到)?\s*附近\s*(?:了|啦)?", "放好了", value)
    value = re.sub(r"到(?:了)?\s*附近", "到了", value)
    value = re.sub(r"(?<!就)在\s*附近", "在这边", value)
    value = re.sub(r"(附近)(?:附近)+", r"\1", value)
    value = re.sub(r"^附近(?=[，,。！？])", "就在附近", value)
    # Common status-printer phrasing. Keep this deliberately narrow: it only
    # removes boilerplate that is clearly not player chat.
    value = re.sub(r"已(?:经)?放进背包", "放包里了", value)
    value = re.sub(r"已到达", "到了", value)
    value = re.sub(r"到了附近", "到了", value)
    value = re.sub(r"把(.{1,24}?)拿(?:在手上|出来)?给玩家看[，,]\s*背包里还有[^。！？]*[。！？]?",
                   r"喏，\1。", value)
    value = re.sub(r"把(.{1,24}?)拿(?:在手上|出来)?给玩家看[，,]?", r"喏，\1。", value)
    value = re.sub(r"在工作台上?合成(?:出)?\s*", "做好了 ", value)
    # "用原木做了木板和木棍，做好了 1 把木斧，放包里了" is a recipe narration,
    # not chat. When the target is unambiguous, keep only the outcome.
    made = re.search(r"(?:合成出|做好了)\s*\d*\s*(?:把|个|张|根|块)?\s*([\u4e00-\u9fa5A-Za-z_]{1,20})", value)
    if made and re.fullmatch(r"[，,\s]*放包里了[。！!]?", value[made.end():]):
        value = f"{made.group(1)}好了，放包里了。"
    return value


def humanize_reply(text: object, *, max_length: int = MAX_REPLY_CHARS) -> str:
    """Normalize a player-facing line and remove volunteered coordinates."""
    if not isinstance(text, str):
        text = str(text)
    value = " ".join(text.split())
    value = strip_coordinates(value)
    value = " ".join(value.split()).strip(" ，,")
    if not value:
        return "嗯，我在。"
    return value[:max_length]
