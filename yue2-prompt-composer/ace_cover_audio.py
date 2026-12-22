"""Pure helpers for turning a SheetSage2 ABC score into an ACE Music Flash plan.

No ComfyUI imports here so the parsing/plan logic can be unit-tested standalone.
"""
from __future__ import annotations

import json
import re

# ABC key signatures emitted by comfy.audio_encoders.sheetsage2_abc.key_symbol_to_abc.
_KEY_NAMES = {
    "C": "C major",
    "G": "G major",
    "D": "D major",
    "A": "A major",
    "E": "E major",
    "B": "B major",
    "F#": "F♯ major",
    "C#": "C♯ major",
    "F": "F major",
    "Bb": "B♭ major",
    "Eb": "E♭ major",
    "Ab": "A♭ major",
    "Db": "D♭ major",
    "Gb": "G♭ major",
    "Cb": "C♭ major",
    "Am": "A minor",
    "Em": "E minor",
    "Bm": "B minor",
    "F#m": "F♯ minor",
    "C#m": "C♯ minor",
    "G#m": "G♯ minor",
    "D#m": "D♯ minor",
    "A#m": "A♯ minor",
    "Dm": "D minor",
    "Gm": "G minor",
    "Cm": "C minor",
    "Fm": "F minor",
    "Bbm": "B♭ minor",
    "Ebm": "E♭ minor",
    "Abm": "A♭ minor",
}

_METER_RE = re.compile(r"(?m)^M:\s*(\d+)\s*/\s*(\d+)\s*$")
_TEMPO_RE = re.compile(r"(?m)^Q:\s*\d+/\d+\s*=\s*(\d+(?:\.\d+)?)\s*$")
_KEY_RE = re.compile(r"(?m)^K:\s*([^\s%]+)")
_ABC_TIME_COMMENT_RE = re.compile(
    r"^@time\s*:\s*(-?\d+(?:\.\d+)?)\s*-\s*(-?\d+(?:\.\d+)?)$"
)


def normalize_keyscale(abc_key: str) -> str:
    """Map an ABC K: token such as Ab / Fm to the plan's 'A♭ major' spelling."""
    key = (abc_key or "").strip()
    return _KEY_NAMES.get(key, key)


def parse_abc_header(abc: str) -> dict:
    """Read bpm / keyscale / timesignature from an ABC score's first header."""
    meter = _METER_RE.search(abc)
    tempo = _TEMPO_RE.search(abc)
    key = _KEY_RE.search(abc)
    bpm = int(round(float(tempo.group(1)))) if tempo else 0
    numerator = int(meter.group(1)) if meter else 0
    denominator = int(meter.group(2)) if meter else 0
    timesignature = numerator or 0
    keyscale = normalize_keyscale(key.group(1)) if key else ""
    return {
        "bpm": bpm,
        "keyscale": keyscale,
        "timesignature": timesignature,
        "meter": f"{numerator}/{denominator}" if meter else "",
    }


_LANGUAGE_NAMES = {
    "ar": "Arabic",
    "bg": "Bulgarian",
    "cs": "Czech",
    "da": "Danish",
    "de": "German",
    "el": "Greek",
    "en": "English",
    "es": "Spanish",
    "fa": "Persian",
    "fi": "Finnish",
    "fr": "French",
    "he": "Hebrew",
    "hi": "Hindi",
    "hu": "Hungarian",
    "id": "Indonesian",
    "it": "Italian",
    "ja": "Japanese",
    "ko": "Korean",
    "ms": "Malay",
    "nl": "Dutch",
    "no": "Norwegian",
    "pl": "Polish",
    "pt": "Portuguese",
    "ro": "Romanian",
    "ru": "Russian",
    "sv": "Swedish",
    "th": "Thai",
    "tl": "Filipino",
    "tr": "Turkish",
    "uk": "Ukrainian",
    "vi": "Vietnamese",
    "yue": "Cantonese",
    "zh": "Chinese",
}


def _transcription_clause(meta: dict, duration: float, mode: str, language: str = "") -> str:
    """The transcription-derived part of a caption: key/BPM/meter/mode/language/length."""
    key = meta.get("keyscale") or "the original key"
    bpm = meta.get("bpm") or "the original tempo"
    meter = meta.get("meter") or "the original meter"
    words = "melody and chords" if mode == "full" else "melody only"
    clause = (
        f"{key} song at {bpm} BPM in {meter} time, "
        f"following the transcribed {words}"
    )
    code = (language or "").strip().split(",")[0].strip().lower()
    if code and code not in ("auto", "unknown", "und", "zxx", "none", "null", "n/a"):
        name = _LANGUAGE_NAMES.get(code, code)
        clause += f", {name}-language vocals"
    return f"{clause}, {duration:.1f} seconds long"


def default_caption(meta: dict, duration: float, mode: str, language: str = "") -> str:
    """Fallback style caption when the user leaves the caption input empty."""
    return f"cover of a {_transcription_clause(meta, duration, mode, language)}"


def compose_caption(caption: str, meta: dict, duration: float, mode: str, language: str = "") -> str:
    """Combine the user's style caption with the transcribed song elements.

    The user caption supplies the desired sound/style; the key, BPM, meter,
    transcribed parts (melody/chords), language and duration are always
    appended from the SheetSage2 result so they are never lost when the user
    fills in a caption.
    """
    user = (caption or "").strip().rstrip(" ,.;，；。")
    clause = _transcription_clause(meta, duration, mode, language)
    if not user:
        return f"cover of a {clause}"
    return f"{user}, {clause}"


def abc_structure_sections(abc: str) -> list[tuple[str, int]]:
    """Return coalesced ``(label, bars)`` sections emitted by SheetSage2.

    Multi-measure rests (``Z`` / ``Z4``) count as 1 / 4 measures, and inline
    field lines such as ``M:2/4`` between ``V: Vocal`` and its music line do
    not hide the following bars.
    """
    sections: list[list] = []
    voice = ""
    for raw in (abc or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("%"):
            label = line[1:].strip()
            if _ABC_TIME_COMMENT_RE.match(label):
                continue
            if label and (not sections or sections[-1][0] != label):
                sections.append([label, 0])
            continue
        if line.startswith("V:"):
            voice = line[2:].strip().split()[0] if line[2:].strip() else ""
            continue
        if line.startswith(("X:", "T:", "M:", "L:", "Q:", "K:", "W:", "w:")):
            continue
        if voice.lower() != "vocal" or not sections:
            continue
        body = re.sub(r'"[^"]*"', "", line)
        body = re.sub(r"(?<![A-Za-z])(?:M|L):\s*\d+/\d+\s*", "", body)
        for part in body.split("|"):
            part = part.strip()
            if not part:
                continue
            zm = re.fullmatch(r"Z(\d*)", part)
            if zm:
                sections[-1][1] += int(zm.group(1) or 1)
            else:
                sections[-1][1] += 1
    return [(label, bars) for label, bars in sections]


def abc_structure_summary(abc: str) -> str:
    """Summarise the section tags and bar counts emitted by SheetSage2.

    The ABC is written by ``sheetsage2_abc.score_to_abc``: every measure group
    starts with a ``% <structure label>`` comment, followed by a ``V: Vocal``
    line with that group's music and a ``V: Ins`` line.  Counting the complete
    measures on the Vocal lines gives a compact "section -> bars" map that the
    LLM can use to keep the generated lyrics structurally identical to the
    reference song (same number of sections and lines per section).
    """
    return " / ".join(
        f"{label} {bars}小节" for label, bars in abc_structure_sections(abc)
    )


def abc_structure_timeline(abc: str) -> list[tuple[str, float, float]]:
    """Read ``% label`` + ``% @time: start-end`` comments emitted by score_to_abc.

    Returns coalesced ``(label, start_sec, end_sec)`` entries.  Older ABC files
    without ``@time`` comments yield an empty list; callers can fall back to
    :func:`estimated_abc_structure_timeline`.
    """
    timeline: list[tuple[str, float, float]] = []
    last_label = ""
    for raw in (abc or "").splitlines():
        line = raw.strip()
        if not line.startswith("%"):
            continue
        comment = line[1:].strip()
        match = _ABC_TIME_COMMENT_RE.match(comment)
        if match:
            if last_label:
                start = float(match.group(1))
                end = float(match.group(2))
                if 0.0 <= start < end:
                    timeline.append((last_label, start, end))
            continue
        if comment:
            last_label = comment
    return timeline


def estimated_abc_structure_timeline(abc: str) -> list[tuple[str, float, float]]:
    """Estimate section times from ``% label`` bar counts, BPM and meter.

    Upstream ComfyUI's SheetSage2 ``score_to_abc`` writes only ``% label``
    comments and does not emit the ``% @time`` timestamps that some locally
    patched core builds add.  When timestamps are absent the composer hint
    would otherwise lose its time axis entirely.  Here each section advances
    by its bar count using one bar of ``numerator/denominator`` as
    ``numerator / denominator * 4 * 60 / bpm`` seconds.
    """
    meta = parse_abc_header(abc)
    bpm = meta.get("bpm") or 0
    meter = meta.get("meter") or ""
    try:
        numerator_text, denominator_text = meter.split("/", 1)
        numerator = int(numerator_text)
        denominator = int(denominator_text)
    except (ValueError, AttributeError):
        return []
    if bpm <= 0 or numerator <= 0 or denominator <= 0:
        return []
    bar_seconds = (numerator / denominator) * 4.0 * 60.0 / float(bpm)
    timeline: list[tuple[str, float, float]] = []
    cursor = 0.0
    for label, bars in abc_structure_sections(abc):
        if bars <= 0:
            continue
        end = cursor + bars * bar_seconds
        timeline.append((label, cursor, end))
        cursor = end
    return timeline


def structure_hint(abc: str) -> str:
    """Chinese instruction appended to the caption/思路 for the cover template."""
    summary = abc_structure_summary(abc)
    if not summary:
        return ""
    timeline = abc_structure_timeline(abc) or estimated_abc_structure_timeline(abc)
    parts = [f"原曲结构（由ABC提取）：{summary}"]
    if timeline:
        entries = " / ".join(
            f"{label} {start:.3f}-{end:.3f}s" for label, start, end in timeline
        )
        parts.append(f"原曲时间轴：[{entries}]")
    parts.append(
        "歌词必须严格按此结构，段落数、每段句数与小节数对齐，不要自由加段或改长度。"
    )
    return "；".join(parts)


def _yaml_string(value: str) -> str:
    """Double-quoted YAML scalar (JSON string syntax is valid YAML)."""
    return json.dumps(str(value), ensure_ascii=False)


def build_plan(caption: str, meta: dict, duration: float, language: str = "") -> str:
    """Build the small YAML mapping ACE Music Flash expects as its plan."""
    caption = (caption or "").strip()
    lines = []
    if caption:
        lines.append(f"caption: {_yaml_string(caption)}")
    if meta.get("bpm"):
        lines.append(f"bpm: {int(meta['bpm'])}")
    if meta.get("keyscale"):
        lines.append(f"keyscale: {meta['keyscale']}")
    if meta.get("timesignature"):
        lines.append(f"timesignature: {int(meta['timesignature'])}")
    lines.append(f"duration: {duration:.2f}")
    language = (language or "").strip()
    if language and language.lower() != "auto":
        lines.append(f"language: {_yaml_string(language)}")
    return "\n".join(lines) + "\n"
