import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from ace_lrc import lrc_to_structured_lyrics, parse_lrc, parse_structure, parse_structure_timeline

LRC = """[ti:测试歌曲]
[ar:某人]
[00:00.00]前奏
[00:08.00]月光落在旧窗台上
[00:12.00]风把往事吹得很轻
[00:16.00]我数着那些年的温柔
[00:20.00]一句晚安没说出口
[00:28.00]街灯把影子拉得很长
[00:32.00]回忆在胸口慢慢烫
"""

entries = parse_lrc(LRC)
assert len(entries) == 6, entries
assert entries[0] == (8.0, "月光落在旧窗台上"), entries[0]

structure = "intro 2小节 / verse 4小节 / chorus 4小节"
assert parse_structure(structure) == [("Intro", 2), ("Verse", 4), ("Chorus", 4)]
assert parse_structure("原曲结构（由ABC提取）：intro 2小节 / verse 4小节；歌词必须对齐") == [
    ("Intro", 2),
    ("Verse", 4),
]

# bpm=60, 4/4 -> 4s per bar. intro 0-8s, verse 8-24s, chorus 24-40s.
out = lrc_to_structured_lyrics(LRC, structure, bpm=60, meter=4, duration=40)
assert "[Verse]" in out and "[Chorus]" in out and "[Intro]" not in out, out
assert "月光落在旧窗台上" in out
verse_block = out.split("[Verse]")[1].split("[Chorus]")[0]
assert len([line for line in verse_block.splitlines() if line.strip()]) == 4, verse_block

# Fallback without structure: cannot confirm structure -> plain lyrics, no guessed tags.
out2 = lrc_to_structured_lyrics(LRC, "", bpm=0, meter=4, duration=40)
assert "[Verse" not in out2 and "[Chorus" not in out2, out2
assert out2.splitlines() == [
    "月光落在旧窗台上",
    "风把往事吹得很轻",
    "我数着那些年的温柔",
    "一句晚安没说出口",
    "街灯把影子拉得很长",
    "回忆在胸口慢慢烫",
], out2

# Repeated section labels must stay separate (previously label-keyed buckets duplicated lines).
out3 = lrc_to_structured_lyrics(LRC, structure, bpm=60, meter=4, duration=40)
assert out3.count("月光落在旧窗台上") == 1, out3
assert out3.count("[Verse]") == 1 and out3.count("[Chorus]") == 1, out3

# Real ABC timestamps take precedence over bar-count/BPM estimation and repeated
# labels still get independent buckets.
TIMELINE_LRC = """[00:04.00]V1A
[00:06.00]V1B
[00:08.00]V1C
[00:10.00]V1D
[00:12.00]C1A
[00:14.00]C1B
[00:16.00]C1C
[00:18.00]C1D
[00:20.00]V2A
[00:22.00]V2B
[00:24.00]V2C
[00:26.00]V2D
"""
timeline_structure = (
    "原曲结构（由ABC提取）：intro 1小节 / verse 2小节 / chorus 2小节 / verse 2小节；"
    "原曲时间轴：[intro 0.000-4.000s / verse 4.000-12.000s / chorus 12.000-20.000s / verse 20.000-28.000s]；"
    "歌词必须严格对齐"
)
assert parse_structure_timeline(timeline_structure) == [
    ("Intro", 0.0, 4.0),
    ("Verse", 4.0, 12.0),
    ("Chorus", 12.0, 20.0),
    ("Verse", 20.0, 28.0),
], parse_structure_timeline(timeline_structure)

out4 = lrc_to_structured_lyrics(TIMELINE_LRC, timeline_structure, bpm=999, meter=3, duration=999)
assert out4.count("[Verse]") == 2 and out4.count("[Chorus]") == 1, out4
assert out4.index("V1A") < out4.index("C1A") < out4.index("V2A"), out4
assert "V1A" in out4.split("[Verse]")[1].split("[Chorus]")[0], out4
assert "C1A" in out4.split("[Chorus]")[1].split("[Verse]")[0], out4
assert "V2A" in out4.split("[Verse]")[-1], out4

# Canonical labels and non-vocal sections used by SheetSage2's structure head.
assert parse_structure("preshot 1小节 / interlude 2小节 / chorus 2小节") == [
    ("Intro", 1),
    ("Interlude", 2),
    ("Chorus", 2),
]
assert parse_structure("instrumental 2小节 / fade-out 2小节") == [
    ("Instrumental", 2),
    ("Outro", 2),
]

# A vocal phrase can start a beat or two before SheetSage2's measure-aligned
# section boundary.  It must be bucketed into the section it introduces, not
# the previous one (first lyric was wrongly tagged [Intro] before this fix).
PICKUP_LRC = """[00:19.00]有没有一扇窗
[00:23.00]能让你不绝望
[01:10.00]朋友别哭
[01:13.00]我依然是你心灵的归宿
[02:05.00]有没有一种爱
[02:08.00]能让你不受伤
[02:31.00]朋友别哭
[02:33.00]我依然是你心灵的归宿
"""
pickup_structure = (
    "原曲结构（由ABC提取）：intro 8小节 / verse 16小节 / chorus 8小节 / interlude 9小节 / verse 8小节 / chorus 19小节 / outro 11小节；"
    "原曲时间轴：[intro 0.010-20.460s / verse 20.460-71.640s / chorus 71.640-97.220s / interlude 97.220-126.010s / verse 126.010-151.600s / chorus 151.600-212.970s / outro 212.970-250.790s]；"
    "歌词必须严格对齐"
)
out5 = lrc_to_structured_lyrics(PICKUP_LRC, pickup_structure, bpm=75, meter=4, duration=250)
assert out5.splitlines()[0] == "[Verse]", out5
assert "[Intro]" not in out5 and "[Interlude]" not in out5, out5
verse1, rest = out5.split("[Verse]", 1)[0], out5.split("[Verse]", 1)[1]
blocks = out5.split("\n\n")
assert blocks[0].startswith("[Verse]\n有没有一扇窗\n能让你不绝望"), blocks[0]
assert blocks[1].startswith("[Chorus]\n朋友别哭\n我依然是你心灵的归宿"), blocks[1]
assert blocks[2].startswith("[Verse]\n有没有一种爱\n能让你不受伤"), blocks[2]
assert blocks[3].startswith("[Chorus]\n朋友别哭\n我依然是你心灵的归宿"), blocks[3]
assert out5.count("[Verse]") == 2 and out5.count("[Chorus]") == 2, out5

print("LRC structure test: PASS")
