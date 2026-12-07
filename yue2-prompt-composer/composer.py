"""Prompt construction, JSON extraction and format validation."""
from __future__ import annotations

import json
import re
from pathlib import Path

TEMPLATE_DIR = Path(__file__).with_name("templates")
VALID_TYPES = ["文生音乐", "音乐翻唱", "ABC曲谱", "纯音乐"]
VALID_LANGUAGES = ["跟随思路", "中文", "英文"]
SECTION_RE = re.compile(r"^\[(Verse|Verse \d+|Chorus|Bridge|Outro|Intro|Pre-Chorus|Instrumental Break)\]$")
VOCAL_WORD_RE = re.compile(
    r"\b(vocal|vocals|vocalist|singer|singing|sung|voice|voices|choir|female|male|"
    r"woman|man|girl|boy|lyrics?)\b",
    re.IGNORECASE,
)


def load_template(mode: str) -> str:
    path = TEMPLATE_DIR / f"{mode}.md"
    if not path.is_file():
        raise FileNotFoundError(f"缺少制作类型模板：{path}")
    return path.read_text(encoding="utf-8")


def build_system_prompt(mode: str, language: str) -> str:
    instruction = load_template(mode)
    if mode == "纯音乐":
        lang_line = "歌词固定为空字符串。"
    elif language == "跟随思路":
        lang_line = "歌词语言根据用户的总体思路决定：思路是中文就写中文歌词，是英文就写英文歌词，两者都像就选更自然的一种。"
    else:
        lang_line = f"歌词语言固定为{language}，不要用另一种语言。"
    return (
        "你是一个 YuE2 音乐生成提示词合成器。严格按下面的制作类型模板输出，"
        "只输出一个 JSON 对象，不要 Markdown 代码块，不要解释，不要多余文字。\n"
        "不要输出任何思考过程、推理、分析或说明文字——你的第一个输出字符必须是 `{`，"
        "最后一个输出字符必须是 `}`。\n\n"
        + instruction
        + "\n\n## 本次附加约束\n"
        + lang_line
        + "\n无论用户思路里有什么音乐说明，都只映射进 style 的槽位，不要写进 lyrics。"
    )


def build_user_prompt(idea: str, mode: str, duration: int) -> str:
    return (
        f"歌曲总体思路：\n{idea.strip()}\n\n"
        f"制作类型：{mode}\n"
        f"目标时长：约 {duration} 秒。请据此控制歌词段落数量与 style 里的 BPM。\n"
        "现在按模板输出 JSON。"
    )


def _json_from_obj(text: str) -> dict | None:
    """Try hard to recover a dict from a JSON-ish blob."""
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        return None
    candidate = text[start:end + 1]
    try:
        data = json.loads(candidate)
        return data if isinstance(data, dict) else None
    except json.JSONDecodeError:
        pass
    # Control characters (real newlines/tabs inside string values) are the most
    # common failure when a model emits pretty-printed lyrics inside JSON.
    candidate = re.sub(r"[\x00-\x1f]", lambda m: {
        "\n": "\\n", "\r": "\\r", "\t": "\\t",
    }.get(m.group(0), " "), candidate)
    try:
        data = json.loads(candidate)
        return data if isinstance(data, dict) else None
    except json.JSONDecodeError:
        return None


def _field_fallback(text: str) -> dict | None:
    """Last resort: scrape "style": "..." and "lyrics": "..." fields directly."""
    def grab(field: str) -> str | None:
        m = re.search(rf'"{field}"\s*:\s*"(.*?)"\s*(?:,\s*"|}}\s*$)', text, re.DOTALL)
        if not m:
            return None
        return m.group(1).replace("\\n", "\n").replace('\\"', '"')
    style = grab("style") or grab("style ") or grab("Style")
    lyrics = grab("lyrics") or grab("Lyrics")
    if style is not None or lyrics is not None:
        return {"style": style or "", "lyrics": lyrics or ""}
    return None


def extract_json(text: str) -> dict:
    raw = str(text or "").strip()
    raw = re.sub(r"^\s*```(?:json)?\s*", "", raw)
    raw = re.sub(r"\s*```\s*$", "", raw)
    # Strip a thinking/reasoning preamble if the model leaked one.
    for marker in ("最终答案", "Final Answer", "<final>", "【回答】"):
        pos = raw.rfind(marker)
        if pos >= 0:
            raw = raw[pos + len(marker):]
            break
    try:
        data = json.loads(raw)
        if isinstance(data, dict):
            return data
    except json.JSONDecodeError:
        pass
    data = _json_from_obj(raw)
    if data is not None:
        return data
    data = _field_fallback(raw)
    if data is not None:
        return data
    raise ValueError("模型输出不是合法 JSON，无法解析 style / lyrics")


def validate_style(style: str, mode: str) -> str:
    style = str(style or "").strip().replace("\r", " ").replace("\n", " ")
    if not style:
        raise ValueError("style 为空")
    word_count = len(re.findall(r"[A-Za-z]+", style))
    if not 8 <= word_count <= 60:
        raise ValueError(f"style 词数 {word_count} 超出 8–60 范围：{style}")
    if "  " in style:
        style = re.sub(r"\s{2,}", " ", style)
    if mode == "纯音乐" and VOCAL_WORD_RE.search(style):
        raise ValueError("纯音乐 style 不得含人声词")
    return style


def validate_lyrics(lyrics: str, mode: str) -> str:
    lyrics = str(lyrics or "").replace("\r\n", "\n").replace("\r", "\n").strip("\n")
    if mode == "纯音乐":
        return ""
    if not lyrics:
        if mode == "ABC曲谱":
            return ""
        raise ValueError("lyrics 为空")
    lines = [line.strip() for line in lyrics.split("\n")]
    section_count = 0
    for line in lines:
        if not line:
            continue
        if SECTION_RE.match(line):
            section_count += 1
            continue
        if line.startswith("[") and line.endswith("]"):
            raise ValueError(f"非法 section 标签：{line}")
        if re.search(r"[（(](?:音乐|器乐|间奏|旁白|注|translate)", line, re.IGNORECASE):
            raise ValueError(f"歌词里含非歌词说明：{line}")
    if section_count < 2:
        raise ValueError(f"歌词 section 标签只有 {section_count} 个，至少需要 2 个")
    # Normalize: one blank line between sections, no blank line right after a tag.
    out: list[str] = []
    for line in lines:
        if not line:
            if out and out[-1] != "":
                out.append("")
            continue
        if SECTION_RE.match(line) and out and out[-1] != "":
            out.append("")
        out.append(line)
    while out and out[-1] == "":
        out.pop()
    return "\n".join(out)


def parse_and_validate(text: str, mode: str) -> tuple[str, str]:
    data = extract_json(text)
    style = validate_style(data.get("style", ""), mode)
    lyrics = validate_lyrics(data.get("lyrics", ""), mode)
    return style, lyrics
