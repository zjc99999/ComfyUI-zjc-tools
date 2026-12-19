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

# ---------------------------------------------------------------------------
# ACE Music V1 Flash adapter.  Kept separate from the YuE2 functions above so
# the original YuE2 node keeps its exact lower-case style/lyrics contract.
# ---------------------------------------------------------------------------
ACE_TEMPLATE_DIR = Path(__file__).with_name("templates_ace")
ACE_VALID_TYPES = ["歌曲创作", "纯音乐", "翻唱"]
ACE_LYRIC_TAG_RE = re.compile(r"^\[[^\]\n]+\]\s*$")
ACE_MAX_PROMPT_CHARS = 4096

# Language codes follow the ACE-Music-V1-Flash model card (30 languages).
# Values: (ACE code, English display name, phrase to put in Caption).
ACE_LANGUAGE_SPECS: dict[str, tuple[str, str, str]] = {
    "跟随思路": ("", "", ""),
    "中文": ("zh", "Chinese", "Chinese-language vocals"),
    "英文": ("en", "English", "English-language vocals"),
    "日文": ("ja", "Japanese", "Japanese-language vocals"),
    "韩文": ("ko", "Korean", "Korean-language vocals"),
    "西班牙文": ("es", "Spanish", "Spanish-language vocals"),
    "葡萄牙文": ("pt", "Portuguese", "Portuguese-language vocals"),
    "法文": ("fr", "French", "French-language vocals"),
    "德文": ("de", "German", "German-language vocals"),
    "俄文": ("ru", "Russian", "Russian-language vocals"),
    "意大利文": ("it", "Italian", "Italian-language vocals"),
    "泰文": ("th", "Thai", "Thai-language vocals"),
    "越南文": ("vi", "Vietnamese", "Vietnamese-language vocals"),
    "印尼文": ("id", "Indonesian", "Indonesian-language vocals"),
    "瑞典文": ("sv", "Swedish", "Swedish-language vocals"),
    "波兰文": ("pl", "Polish", "Polish-language vocals"),
    "马来西亚文": ("ms", "Malay", "Malay-language vocals"),
    "乌克兰文": ("uk", "Ukrainian", "Ukrainian-language vocals"),
    "罗马尼亚文": ("ro", "Romanian", "Romanian-language vocals"),
    "他加禄文": ("tl", "Tagalog", "Tagalog-language vocals"),
    "匈牙利文": ("hu", "Hungarian", "Hungarian-language vocals"),
    "土耳其文": ("tr", "Turkish", "Turkish-language vocals"),
    "丹麦文": ("da", "Danish", "Danish-language vocals"),
    "捷克文": ("cs", "Czech", "Czech-language vocals"),
    "印地文": ("hi", "Hindi", "Hindi-language vocals"),
    "荷兰文": ("nl", "Dutch", "Dutch-language vocals"),
    "塞尔维亚文": ("sr", "Serbian", "Serbian-language vocals"),
    "南非荷兰文": ("af", "Afrikaans", "Afrikaans-language vocals"),
    "保加利亚文": ("bg", "Bulgarian", "Bulgarian-language vocals"),
    "挪威文": ("no", "Norwegian", "Norwegian-language vocals"),
    "希腊文": ("el", "Greek", "Greek-language vocals"),
}
ACE_VALID_LANGUAGES = list(ACE_LANGUAGE_SPECS)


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


# ---------------------------------------------------------------------------
# ACE Music V1 Flash implementation
# ---------------------------------------------------------------------------
def ace_load_template(mode: str) -> str:
    path = ACE_TEMPLATE_DIR / f"{mode}.md"
    if not path.is_file():
        raise FileNotFoundError(f"缺少 ACE 制作类型模板：{path}")
    return path.read_text(encoding="utf-8")


def ace_language_spec(language: str) -> tuple[str, str, str]:
    """Return (ACE code, English name, Caption phrase) for a UI language."""
    return ACE_LANGUAGE_SPECS.get(str(language), ACE_LANGUAGE_SPECS["跟随思路"])


def lyrics_metric_hint(reference_lyrics: str) -> str:
    """Build a per-line syllable/count template from reference lyrics.

    Chinese cover lyrics must match the original line count and rough syllable
    count, otherwise the ACE score cannot be sung cleanly.  This turns a pasted
    original-lyrics txt into a compact section -> per-line character-count map
    that the LLM can follow without copying the original words verbatim.
    """
    sections: list[tuple[str, list[int]]] = []
    current = "Verse"
    for raw in str(reference_lyrics or "").replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        line = raw.strip()
        if not line:
            continue
        if ACE_LYRIC_TAG_RE.match(line):
            current = line.strip("[] ").strip() or "Verse"
            sections.append((current, []))
            continue
        # Count singable units: CJK chars, letters and digits; ignore punctuation.
        count = len(re.findall(r"[\u3400-\u9fffA-Za-z0-9]", line))
        if count:
            if not sections:
                sections.append((current, []))
            sections[-1][1].append(count)
    if not sections:
        return ""
    lines = []
    for label, counts in sections:
        if not counts:
            continue
        lines.append(
            f"[{label}] " + "；".join(f"第{i}句{n}字" for i, n in enumerate(counts, 1))
        )
    if not lines:
        return ""
    return (
        "原歌词字数/断句模板（仅供统计：段落数、每段句数与每句字数都要对齐，允许换词；"
        "注意这是统计表，不是歌词排版——输出 Lyrics 时每句必须独占一行，"
        "禁止用斜杠或竖线把多句拼在同一行，也不要写出字数标注）：\n"
        + "\n".join(lines)
    )


def lyrics_metric_mismatch(reference_lyrics: str, lyrics: str) -> bool:
    """True when generated lyrics don't follow the reference section/line metrics."""

    def parse(text: str) -> list[tuple[str, list[int]]]:
        out: list[tuple[str, list[int]]] = []
        label = "Verse"
        for raw in str(text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n"):
            line = raw.strip()
            if not line:
                continue
            if ACE_LYRIC_TAG_RE.match(line):
                label = line.strip("[] ").strip() or "Verse"
                out.append((label, []))
                continue
            count = len(re.findall(r"[\u3400-\u9fffA-Za-z0-9]", line))
            if count:
                if not out:
                    out.append((label, []))
                out[-1][1].append(count)
        return [(label, counts) for label, counts in out if counts]

    ref = parse(reference_lyrics)
    got = parse(lyrics)
    if not ref or not got or len(ref) != len(got):
        return True
    for (ref_label, ref_counts), (got_label, got_counts) in zip(ref, got):
        if ref_label.lower() != got_label.lower() or ref_counts != got_counts:
            return True
    return False


def ace_build_system_prompt(mode: str, language: str) -> str:
    instruction = ace_load_template(mode)
    if mode == "纯音乐":
        lang_line = (
            "本次是纯音乐：Lyrics 只输出结构标签行（如 [Intro]、[Theme A]、[Outro]），"
            "不要输出任何唱词；Caption 必须非空，且只能描述器乐声音。"
        )
    elif language == "跟随思路":
        lang_line = (
            "歌词语言跟随总体思路自行决定；只要歌词不是英文，Caption 里就必须点名语言，"
            "例如 Chinese-language vocals / Japanese-language vocals。"
        )
    else:
        _code, english_name, caption_phrase = ace_language_spec(language)
        if not english_name:
            lang_line = (
                "歌词语言跟随总体思路自行决定；只要歌词不是英文，Caption 里就必须点名语言。"
            )
        else:
            lang_line = (
                f"歌词语言固定为 {english_name}；Caption 里必须包含 `{caption_phrase}`。"
            )
    return (
        "你是一个 ACE Music V1 Flash 提示词合成器。严格按下面的制作类型模板输出，"
        "只输出一个 JSON 对象，不要 Markdown 代码块，不要解释，不要多余文字。\n"
        "不要输出任何思考过程、推理、分析或说明文字——你的第一个输出字符必须是 `{`，"
        "最后一个输出字符必须是 `}`。\n"
        "字段只允许 Caption 和 Lyrics；不要输出 plan、abc、bpm、key 等额外字段，"
        "ACE 基础生成会自行生成曲谱与 plan。\n\n"
        + instruction
        + "\n\n## 本次附加约束\n"
        + lang_line
        + "\nLyrics 每一句唱词必须独占一行；禁止用 /、|、／ 等符号把多句拼在同一行；"
          "禁止输出字数标注、序号、翻译或任何说明文字。"
        + "\nCaption 不能为空；Caption 与 Lyrics 合计不得超过 4096 个字符。"
        + (
            "\n翻唱模式禁止输出空 Lyrics；必须输出带 [Verse]/[Chorus] 等结构标签的实际唱词，"
            "按思路里的原曲结构填写，不允许输出空字符串或纯音乐。"
            if mode == "翻唱"
            else ""
        )
    )


def ace_build_user_prompt(idea: str, mode: str, duration: int) -> str:
    duration = int(duration)
    if duration < 1 or duration > 600:
        raise ValueError("ACE 时长必须在 1–600 秒之间")
    return (
        f"歌曲总体思路：\n{idea.strip()}\n\n"
        f"制作类型：{mode}\n"
        f"目标时长：约 {duration} 秒（ACE 上限 600 秒）。请据此控制歌词段落数量，"
        "并在 Caption 里自然写入与思路相符的速度/编制描述。\n"
        "现在按模板输出 JSON。"
    )


def _ace_field_fallback(text: str) -> dict | None:
    """Scrape Caption/Lyrics fields when strict JSON recovery fails."""
    def grab(*names: str) -> str:
        for name in names:
            match = re.search(
                r'"' + re.escape(name) + r'"\s*:\s*"((?:\\.|[^"\\])*)"',
                text,
                re.IGNORECASE,
            )
            if match:
                raw = match.group(1)
                try:
                    return json.loads('"' + raw + '"')
                except json.JSONDecodeError:
                    return raw.replace("\\n", "\n").replace('\\"', '"')
        return ""

    caption = grab("Caption", "caption", "style", "Style")
    lyrics = grab("Lyrics", "lyrics")
    if not caption and not lyrics:
        return None
    return {"Caption": caption, "Lyrics": lyrics}


def ace_extract_json(text: str) -> dict:
    try:
        return extract_json(text)
    except ValueError:
        data = _ace_field_fallback(text)
        if data is not None:
            return data
        raise ValueError("模型输出不是合法 JSON，无法解析 Caption / Lyrics")


def _ace_get(data: dict, *names: str):
    for name in names:
        if name in data and data[name] is not None:
            return data[name]
    return ""


def _ace_pure_caption_has_vocal_words(caption: str) -> bool:
    """Allow 'no vocals' / 'instrumental', reject actual vocal descriptions."""
    cleaned = re.sub(
        r"\b(?:no|without|free of)\s+(?:vocals?|singing|voices?|lyrics?)\b"
        r"|\b(?:vocal[- ]free|instrumental)\b",
        " ",
        caption,
        flags=re.IGNORECASE,
    )
    return bool(VOCAL_WORD_RE.search(cleaned))


def ace_validate_caption(caption, mode: str) -> str:
    text = str(caption or "").strip().replace("\r", " ").replace("\n", " ")
    if not text:
        raise ValueError("Caption 为空；ACE 的 Caption 必须非空")
    if re.fullmatch(r"[\s.。…]+", text):
        raise ValueError("Caption 不能只写省略号/占位符；请写实际的英文声音描述")
    text = re.sub(r"\s{2,}", " ", text)
    if mode == "纯音乐" and _ace_pure_caption_has_vocal_words(text):
        raise ValueError("纯音乐 Caption 不得出现人声/演唱描述（no vocals 除外）")
    return text


def _ace_normalize_lyrics(lines: list[str]) -> str:
    out: list[str] = []
    for line in lines:
        stripped = line.strip()
        if not stripped:
            if out and out[-1] != "":
                out.append("")
            continue
        if ACE_LYRIC_TAG_RE.match(stripped) and out and out[-1] != "":
            out.append("")
        out.append(stripped)
    while out and out[-1] == "":
        out.pop()
    return "\n".join(out)


def ace_validate_lyrics(lyrics, mode: str) -> str:
    text = str(lyrics or "").replace("\r\n", "\n").replace("\r", "\n").strip("\n")
    if mode == "纯音乐":
        # Same rule as the bundled web UI: keep only bracketed structure lines.
        kept = [line.strip() for line in text.split("\n") if ACE_LYRIC_TAG_RE.match(line.strip())]
        if not kept:
            return ""
        return _ace_normalize_lyrics(kept)
    if not text:
        # ACE treats empty lyrics as instrumental.
        return ""
    if re.fullmatch(r"[\s.。…]+", text):
        raise ValueError("Lyrics 不能只写省略号/占位符；请输出带结构标签的实际唱词")
    lines = [line.strip() for line in text.split("\n")]
    tag_count = 0
    word_lines = 0
    for line in lines:
        if not line:
            continue
        if line.startswith("[") and not ACE_LYRIC_TAG_RE.match(line):
            raise ValueError(f"ACE 结构标签必须独占一行：{line}")
        if ACE_LYRIC_TAG_RE.match(line):
            tag_count += 1
            continue
        if re.search(r"[（(](?:音乐|器乐|间奏|旁白|注|translate)", line, re.IGNORECASE):
            raise ValueError(f"歌词里不要写音乐说明或旁白：{line}")
        if len(re.findall(r"\s[/|／]\s", line)) >= 1 or re.search(r"\d+\s*字", line):
            raise ValueError(
                f"歌词一行只能写一句；不要用 / 或 | 把多句拼在同一行，也不要写字数标注：{line}"
            )
        word_lines += 1
    if tag_count == 0:
        raise ValueError("ACE 歌词缺少结构标签（如 [Verse]），请把标签单独写成一行")
    if word_lines == 0:
        raise ValueError("歌词只有结构标签没有唱词；纯音乐请选制作类型『纯音乐』")
    return _ace_normalize_lyrics(lines)


def ace_parse_and_validate(text: str, mode: str) -> tuple[str, str]:
    data = ace_extract_json(text)
    caption = ace_validate_caption(_ace_get(data, "Caption", "caption", "style"), mode)
    lyrics = ace_validate_lyrics(_ace_get(data, "Lyrics", "lyrics"), mode)
    total = len(caption) + len(lyrics)
    if total > ACE_MAX_PROMPT_CHARS:
        raise ValueError(
            f"Caption + Lyrics 共 {total} 字符，超过 ACE 的 {ACE_MAX_PROMPT_CHARS} 字符上限"
        )
    return caption, lyrics
