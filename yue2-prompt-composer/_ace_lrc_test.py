import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from ace_lrc import lrc_to_structured_lyrics, parse_lrc, parse_structure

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

print("LRC structure test: PASS")
