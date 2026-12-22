import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from ace_cover_audio import (
    abc_structure_summary,
    abc_structure_timeline,
    build_plan,
    compose_caption,
    default_caption,
    estimated_abc_structure_timeline,
    parse_abc_header,
    structure_hint,
)

ABC = """X:1
T:
M:4/4
L:1/32
Q:1/4=62
V: Vocal clef=treble name="Vocal Melody" snm="Vocal"
V: Ins clef=treble name="Ins Melody" snm="Inst."
K:Ab
% intro
V: Vocal
Z|"Ab"z8|
V: Ins
"Ab"z4|z4|
% verse
V: Vocal
"Ab"c2d2|e2f2|g2a2|b2c'2|
V: Ins
"Ab"z4|z4|z4|z4|
% chorus
V: Vocal
"Eb"g2f2|e2d2|c2B,2|A,2G,2|
V: Ins
"Eb"z4|z4|z4|z4|
% verse
V: Vocal
"Ab"c2d2|e2f2|g2a2|b2c'2|
V: Ins
"Ab"z4|z4|z4|z4|
"""

meta = parse_abc_header(ABC)
assert meta == {"bpm": 62, "keyscale": "A♭ major", "timesignature": 4, "meter": "4/4"}, meta
caption = default_caption(meta, 205.42, "full")
plan = build_plan(caption, meta, 205.42)
expected = (
    'caption: "cover of a A♭ major song at 62 BPM in 4/4 time, following the transcribed '
    'melody and chords, 205.4 seconds long"\n'
    'bpm: 62\n'
    'keyscale: A♭ major\n'
    'timesignature: 4\n'
    'duration: 205.42\n'
)
assert plan == expected, (plan, expected)

plan2 = build_plan('Cinematic: "rock", 72 BPM', meta, 61.0)
assert plan2.startswith('caption: "Cinematic: \\"rock\\", 72 BPM"\n'), plan2
plan3 = build_plan(caption, meta, 205.42, language="zh")
assert plan3.endswith('duration: 205.42\nlanguage: "zh"\n'), plan3

assert abc_structure_summary(ABC) == "intro 2小节 / verse 4小节 / chorus 4小节 / verse 4小节"
assert "原曲结构（由ABC提取）：intro 2小节 / verse 4小节" in structure_hint(ABC)
assert "Chinese-language vocals" in default_caption(meta, 205.42, "full", "zh")
# A user caption is prefixed, never substituted: transcription elements stay.
mixed = compose_caption("温柔女声，钢琴抒情，华语流行", meta, 205.42, "full", "zh")
assert mixed == (
    "温柔女声，钢琴抒情，华语流行, A♭ major song at 62 BPM in 4/4 time, "
    "following the transcribed melody and chords, Chinese-language vocals, 205.4 seconds long"
), mixed
assert compose_caption("warm piano ballad,", meta, 61.0, "melody") == (
    "warm piano ballad, A♭ major song at 62 BPM in 4/4 time, "
    "following the transcribed melody only, 61.0 seconds long"
)
assert compose_caption("", meta, 61.0, "melody") == default_caption(meta, 61.0, "melody")
# Multi-measure rests count as their full length, and field lines between
# V: Vocal and its music line do not hide the following bars.
ABC_Z = """X:1
M:4/4
L:1/16
Q:1/4=68
V: Vocal
K:G
% intro
V: Vocal
Z4|
M:2/4
"D"f2gee2e2-|
% outro
V: Vocal
Z2|
"""
assert abc_structure_summary(ABC_Z) == "intro 5小节 / outro 2小节", abc_structure_summary(ABC_Z)

# Some locally patched SheetSage2 builds emit real section start/end timestamps
# as `% @time` comments; they must not be mistaken for labels and must reach
# the composer hint verbatim.
TIMED_ABC = """X:1
M:4/4
L:1/16
Q:1/4=60
V: Vocal
K:C
% intro
% @time: 0.000-8.000
V: Vocal
Z2|
% verse
% @time: 8.000-24.000
V: Vocal
Z4|
% chorus
% @time: 24.000-32.000
V: Vocal
Z2|
% verse
% @time: 32.000-40.000
V: Vocal
Z2|
"""
assert abc_structure_summary(TIMED_ABC) == "intro 2小节 / verse 4小节 / chorus 2小节 / verse 2小节", abc_structure_summary(TIMED_ABC)
assert abc_structure_timeline(TIMED_ABC) == [
    ("intro", 0.0, 8.0),
    ("verse", 8.0, 24.0),
    ("chorus", 24.0, 32.0),
    ("verse", 32.0, 40.0),
], abc_structure_timeline(TIMED_ABC)
assert "原曲时间轴：[intro 0.000-8.000s / verse 8.000-24.000s / chorus 24.000-32.000s / verse 32.000-40.000s]" in structure_hint(TIMED_ABC), structure_hint(TIMED_ABC)

# Upstream SheetSage2 ABC (e.g. ComfyUI 0.49.x) omits @time comments; some
# locally patched builds emit them. structure_hint must provide a time axis
# estimated from bars/BPM/meter when @time is absent.
assert abc_structure_timeline(ABC) == []
estimated = estimated_abc_structure_timeline(ABC)
assert estimated == [
    ("intro", 0.0, 2 * 4 * 60 / 62),
    ("verse", 2 * 4 * 60 / 62, 6 * 4 * 60 / 62),
    ("chorus", 6 * 4 * 60 / 62, 10 * 4 * 60 / 62),
    ("verse", 10 * 4 * 60 / 62, 14 * 4 * 60 / 62),
], estimated
assert "原曲时间轴：[intro 0.000-7.742s / verse 7.742-23.226s / chorus 23.226-38.710s / verse 38.710-54.194s]" in structure_hint(ABC), structure_hint(ABC)
ABC_68 = """X:1
M:6/8
L:1/16
Q:1/4=120
V: Vocal
K:C
% intro
V: Vocal
Z2|
"""
assert estimated_abc_structure_timeline(ABC_68) == [("intro", 0.0, 3.0)], estimated_abc_structure_timeline(ABC_68)

print("ACE cover audio helper test: PASS")
