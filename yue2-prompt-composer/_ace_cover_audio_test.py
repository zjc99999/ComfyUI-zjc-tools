from ace_cover_audio import (
    abc_structure_summary,
    build_plan,
    default_caption,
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

assert abc_structure_summary(ABC) == "intro 2小节 / verse 4小节 / chorus 4小节 / verse 4小节"
assert "原曲结构（由ABC提取）：intro 2小节 / verse 4小节" in structure_hint(ABC)

print("ACE cover audio helper test: PASS")
