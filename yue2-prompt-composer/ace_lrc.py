"""Turn timestamp-only LRC lyrics into ACE section-tagged lyrics.

Downloaded .lrc files contain time labels but no [Verse]/[Chorus] markers.
SheetSage2 already gives us the song's section sequence and bar counts, so we
can map each timed lyric line onto the matching section by timestamp.
"""
from __future__ import annotations

import re

_LRC_LINE_RE = re.compile(r"\[(\d{1,3}):(\d{1,2})(?:[.:](\d{1,3}))?\]")
_METADATA_RE = re.compile(r"^\[(ar|ti|al|by|offset|length|re|ve|au|la|tool)\s*:", re.I)
_PLACEHOLDER_RE = re.compile(
    r"^(前奏|间奏|尾奏|伴奏|纯音乐|音乐|过门|music|instrumental|intro|outro)$", re.I
)
_CREDIT_KEYWORDS = (
    "Lyricist", "Composer", "Arranger", "Mixing", "Master tape", "Publicity",
    "co ordination", "Planning", "Marketing", "Director", "Publisher",
    "OP：", "OP:", "SP：", "SP:", "未经著作权人", "版权所有", "作词", "作曲", "编曲", "混音", "母带",
    "宣传", "统筹", "企划", "营销", "总监", "出品", "发行", "制作人",
)
_CREDIT_RE = re.compile(
    r"^(?:.{0,40}(?:" + "|".join(re.escape(k) for k in _CREDIT_KEYWORDS) + r"))",
    re.I,
)
# Credit/sign-off lines that start with a short label + colon, e.g. "词：陈大力",
# "曲：陈大力/陈秀男", "演唱：...".  The colon requirement keeps real lyric lines
# (which never start with a bare "词："/"曲：" label) safe from false positives.
_CREDIT_LINE_RE = re.compile(
    r"^\s*(?:"
    r"词|詞|曲|作词|作詞|作曲|词曲|詞曲|编曲|編曲|混音|录音|錄音|"
    r"演唱|原唱|主唱|说唱|制作|制作人|監製|监制|出品|发行|發行|"
    r"Lyricist|Composer|Arranger|Mixing|Mastered?|Produced?|OP|SP|"
    r"版权|版權|Copyright"
    r")\s*[:：]",
    re.I,
)
_SECTION_ITEM_RE = re.compile(r"^(.+?)\s*(\d+)\s*小节$")
_STRUCTURE_FIELD_RE = re.compile(r"原曲结构(?:（由ABC提取）)?\s*[：:]\s*(.+?)(?:[；;]|$)")
_TIMELINE_FIELD_RE = re.compile(r"原曲时间轴\s*[：:]\s*\[([^\]]+)\]")
_TIMELINE_ITEM_RE = re.compile(
    r"^(.+?)\s+(\d+(?:\.\d+)?)\s*[-–—~]\s*(\d+(?:\.\d+)?)\s*s?$"
)
# LRC vocal onsets can lead SheetSage2's measure-aligned boundaries by a beat
# or two; a line inside this window belongs to the section it introduces.
_SECTION_LEAD_SECONDS = 2.0

_LABEL_MAP = {
    "intro": "Intro",
    "前奏": "Intro",
    "preshot": "Intro",
    "verse": "Verse",
    "主歌": "Verse",
    "chorus": "Chorus",
    "副歌": "Chorus",
    "pre-chorus": "Pre-Chorus",
    "prechorus": "Pre-Chorus",
    "预副歌": "Pre-Chorus",
    "post-chorus": "Post-Chorus",
    "postchorus": "Post-Chorus",
    "bridge": "Bridge",
    "桥段": "Bridge",
    "outro": "Outro",
    "尾奏": "Outro",
    "fade-out": "Outro",
    "pre-outro": "Outro",
    "inst": "Instrumental",
    "instrumental": "Instrumental",
    "solo": "Instrumental",
    "silence": "Instrumental",
    "theme": "Instrumental",
    "development": "Instrumental",
    "variation": "Instrumental",
    "interlude": "Interlude",
    "间奏": "Interlude",
    "rap": "Rap",
    "loop": "Loop",
    "irregular": "Verse",
    "intro and verse": "Verse",
    "pre-chorus and chorus": "Chorus",
    "verse and pre-chorus": "Verse",
}


def _to_seconds(match: re.Match) -> float:
    minute = int(match.group(1))
    second = int(match.group(2))
    frac = match.group(3) or "0"
    # LRC fractions are often hundredths; [mm:ss:ff] uses frames, treat as /100.
    sub = float(frac) / (10 ** len(frac))
    return minute * 60 + second + sub


def parse_lrc(text: str) -> list[tuple[float, str]]:
    """Return [(seconds, lyric_text)] sorted by time; metadata lines are dropped."""
    entries: list[tuple[float, str]] = []
    last_time = 0.0
    for raw in str(text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        line = raw.strip()
        if not line or _METADATA_RE.match(line):
            continue
        times = list(_LRC_LINE_RE.finditer(line))
        if not times:
            # Continuation line without a timestamp: append to the previous entry.
            if entries:
                prev_time, prev_text = entries[-1]
                entries[-1] = (prev_time, (prev_text + " " + line).strip())
            continue
        content = _LRC_LINE_RE.sub("", line).strip()
        if not content or _PLACEHOLDER_RE.match(content):
            continue
        # A line can carry several timestamps (repeated chorus); keep the first
        # occurrence and let the user decide whether to duplicate it.
        stamp = _to_seconds(times[0])
        if _CREDIT_RE.match(content) or _CREDIT_LINE_RE.match(content) or (stamp < 5.0 and " - " in content):
            continue
        last_time = stamp
        entries.append((stamp, content))
    entries.sort(key=lambda item: item[0])
    return entries


def parse_structure(structure: str) -> list[tuple[str, int]]:
    """Parse 'intro 2小节 / verse 4小节' or a caption containing that field."""
    text = str(structure or "").strip()
    field = _STRUCTURE_FIELD_RE.search(text)
    if field:
        text = field.group(1)
    out: list[tuple[str, int]] = []
    for part in re.split(r"[/／]", text):
        match = _SECTION_ITEM_RE.match(part.strip())
        if not match:
            continue
        label, bars = match.group(1).strip(), int(match.group(2))
        if bars > 0:
            out.append((_normalize_label(label), bars))
    return out


def _normalize_label(label: str) -> str:
    key = label.strip().lower()
    if key in _LABEL_MAP:
        return _LABEL_MAP[key]
    # Keep unknown ASCII labels readable, e.g. "Verse 2" -> "Verse 2".
    return label.strip()[:32] or "Verse"


def _fallback_blocks(entries: list[tuple[float, str]]) -> list[tuple[str, int]]:
    """When no ABC structure is available, split on long silences."""
    if not entries:
        return []
    gaps = [
        entries[i][0] - entries[i - 1][0]
        for i in range(1, len(entries))
        if entries[i][0] > entries[i - 1][0]
    ]
    median = sorted(gaps)[len(gaps) // 2] if gaps else 1.0
    threshold = max(3.0, median * 2.2)
    blocks: list[tuple[str, int]] = []
    count = 1
    for index, (stamp, _text) in enumerate(entries):
        if index == 0 or stamp - entries[index - 1][0] >= threshold:
            blocks.append([f"Verse {count}" if count % 2 else f"Chorus {count // 2}", 0])
            count += 1
        blocks[-1][1] += 1
    return [(label, size) for label, size in blocks]


def parse_structure_timeline(structure: str) -> list[tuple[str, float, float]]:
    """Parse ``原曲时间轴：[intro 0.000-21.333s / ...]`` from the structure hint."""
    text = str(structure or "")
    field = _TIMELINE_FIELD_RE.search(text)
    if not field:
        return []
    timeline: list[tuple[str, float, float]] = []
    for part in re.split(r"[/／]", field.group(1)):
        match = _TIMELINE_ITEM_RE.match(part.strip())
        if not match:
            continue
        start = float(match.group(2))
        end = float(match.group(3))
        if 0.0 <= start < end:
            timeline.append((_normalize_label(match.group(1)), start, end))
    return timeline


def _refine_timeline(
    timeline: list[tuple[str, float, float]], entries: list[tuple[float, str]]
) -> list[tuple[str, float, float]]:
    """Snap a section start back to an early vocal pickup line.

    LRC timestamps mark when the singer starts a phrase, which can be a beat or
    two before SheetSage2's measure-aligned section boundary.  Moving the
    boundary to the first such line keeps the phrase in the section it
    introduces (for example, the first vocal line of a verse instead of Intro).
    """
    if len(timeline) < 2 or not entries:
        return timeline
    refined = [list(item) for item in timeline]
    for index in range(1, len(refined)):
        prev_start = refined[index - 1][1]
        boundary = refined[index][1]
        early = [
            stamp
            for stamp, _text in entries
            if prev_start <= stamp < boundary
            and boundary - stamp < _SECTION_LEAD_SECONDS
        ]
        if not early:
            continue
        new_start = min(early)
        if new_start <= prev_start:
            continue
        refined[index - 1][2] = new_start
        refined[index][1] = new_start
    return [(str(label), start, end) for label, start, end in refined]


def _build_timeline(
    sections: list[tuple[str, int]],
    structure: str,
    bpm: float,
    meter: int,
    duration: float,
    entries: list[tuple[float, str]],
) -> list[tuple[str, float, float]]:
    """Use the real ABC timestamps when present; otherwise fall back to bar counts."""
    timeline = parse_structure_timeline(structure)
    if len(timeline) == len(sections):
        return _refine_timeline(timeline, entries)
    total_bars = sum(bars for _label, bars in sections)
    if total_bars <= 0:
        return []
    last_stamp = entries[-1][0] if entries else 0.0
    timeline = []
    cursor = 0.0
    for label, bars in sections:
        if bpm and bpm > 0:
            end = cursor + bars * 60.0 / float(bpm) * (meter if meter > 0 else 4)
        else:
            total_seconds = float(duration) if duration and duration > 0 else last_stamp + 2.0
            end = cursor + bars / total_bars * total_seconds
        timeline.append((label, cursor, end))
        cursor = end
    return timeline


def _bucket_entries(
    entries: list[tuple[float, str]], timeline: list[tuple[str, float, float]]
) -> dict[int, list[str]]:
    """Assign each timed line to a section; before/after the timeline clips to edges."""
    buckets: dict[int, list[str]] = {}
    for stamp, text in entries:
        target = 0
        for index, (_label, start, end) in enumerate(timeline):
            if start <= stamp:
                target = index
            if start <= stamp < end:
                break
        buckets.setdefault(target, []).append(text)
    return buckets


def lrc_to_structured_lyrics(
    lrc_text: str,
    structure: str = "",
    bpm: float = 0,
    meter: int = 4,
    duration: float = 0,
) -> str:
    """Produce ACE-ready lyrics from a timestamp-only LRC.

    Only an explicit ABC ``structure`` counts as a confirmed section layout.
    Without it the structure is unknown, so return plain lyric lines and do
    not guess [Verse]/[Chorus] tags (the composer will align only when the
    structure can actually be confirmed).
    """
    entries = parse_lrc(lrc_text)
    if not entries:
        return ""

    sections = parse_structure(structure)
    if not sections:
        return "\n".join(text for _stamp, text in entries)

    timeline = _build_timeline(sections, structure, bpm, meter, duration, entries)
    if not timeline:
        return "\n".join(text for _stamp, text in entries)

    # Key buckets by section INDEX, not label: a song often repeats the same
    # label (e.g. [Verse] ... [Chorus] ... [Verse] ... [Chorus]).  Keying by
    # label merged separate sections and duplicated their lines in every
    # occurrence, which made the reference structure twice as long as the
    # actual lyric and caused the composer's output to look "misaligned".
    buckets = _bucket_entries(entries, timeline)

    blocks = []
    for index, (label, _start, _end) in enumerate(timeline):
        lines = buckets.get(index)
        if not lines:
            continue
        blocks.append(f"[{label}]\n" + "\n".join(lines))
    return "\n\n".join(blocks)


def structure_debug(lrc_text: str, structure: str, bpm: float = 0, meter: int = 4, duration: float = 0) -> str:
    """Human-readable section -> time-range -> line-count report."""
    entries = parse_lrc(lrc_text)
    sections = parse_structure(structure)
    if not sections:
        return "未确认原曲结构（没有可用的 ABC 段落信息）：输出纯歌词，不添加结构标签。"
    timeline = _build_timeline(sections, structure, bpm, meter, duration, entries)
    buckets = _bucket_entries(entries, timeline)
    lines = []
    for index, (label, start, end) in enumerate(timeline):
        lines.append(f"{label}: {start:.3f}s-{end:.3f}s, {len(buckets.get(index, []))}句")
    return "\n".join(lines)
