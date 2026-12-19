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


def default_caption(meta: dict, duration: float, mode: str) -> str:
    """Fallback style caption when the user leaves the caption input empty."""
    key = meta.get("keyscale") or "the original key"
    bpm = meta.get("bpm") or "the original tempo"
    meter = meta.get("meter") or "the original meter"
    words = "melody and chords" if mode == "full" else "melody only"
    return (
        f"cover of a {key} song at {bpm} BPM in {meter} time, "
        f"following the transcribed {words}, {duration:.1f} seconds long"
    )


def abc_structure_summary(abc: str) -> str:
    """Summarise the section tags and bar counts emitted by SheetSage2.

    The ABC is written by ``sheetsage2_abc.score_to_abc``: every measure group
    starts with a ``% <structure label>`` comment, followed by a ``V: Vocal``
    line with that group's music and a ``V: Ins`` line.  Counting the ``|``
    barlines on the Vocal lines gives a compact "section -> bars" map that the
    LLM can use to keep the generated lyrics structurally identical to the
    reference song (same number of sections and lines per section).
    """
    sections: list[list] = []
    current = ""
    lines = (abc or "").splitlines()
    i = 0
    while i < len(lines):
        line = lines[i].strip()
        if line.startswith("%"):
            label = line[1:].strip()
            if label and label != current:
                sections.append([label, 0])
                current = label
            i += 1
            continue
        if line.startswith("V: Vocal"):
            bars = 0
            j = i + 1
            while j < len(lines):
                part = lines[j].strip()
                if not part or part.startswith(("V:", "%", "K:", "M:", "L:", "Q:")):
                    break
                bars += part.count("|")
                j += 1
            if sections:
                sections[-1][1] += bars
            i = j
            continue
        i += 1
    return " / ".join(f"{label} {bars}小节" for label, bars in sections)


def structure_hint(abc: str) -> str:
    """Chinese instruction appended to the caption/思路 for the cover template."""
    summary = abc_structure_summary(abc)
    if not summary:
        return ""
    return (
        f"原曲结构（由ABC提取）：{summary}；"
        "歌词必须严格按此结构，段落数、每段句数与小节数对齐，不要自由加段或改长度。"
    )


def _yaml_string(value: str) -> str:
    """Double-quoted YAML scalar (JSON string syntax is valid YAML)."""
    return json.dumps(str(value), ensure_ascii=False)


def build_plan(caption: str, meta: dict, duration: float) -> str:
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
    return "\n".join(lines) + "\n"
