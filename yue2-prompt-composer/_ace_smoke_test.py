import importlib.util
import sys
import tempfile
import types
from pathlib import Path

PKG = Path(__file__).resolve().parent

# --- Stub the ComfyUI-only imports so the package can be imported standalone.
comfy = types.ModuleType("comfy")
comfy.model_management = types.SimpleNamespace(soft_empty_cache=lambda **kwargs: None)
comfy.utils = types.SimpleNamespace(load_torch_file=lambda *a, **k: {})

class FakeSheetSage2:
    def generate_abc(self, waveform, sample_rate, melody_only=True):
        assert waveform.shape == (1, 2, 16000)
        assert sample_rate == 16000
        assert melody_only is False
        return [
            "X:1\nT:\nM:4/4\nL:1/32\nQ:1/4=62\nK:Ab\n"
            "% intro\nV: Vocal\nZ|z4|\n"
            "% verse\nV: Vocal\nz4|z4|"
        ]

comfy.audio_encoders = types.ModuleType("comfy.audio_encoders")
comfy.audio_encoders.audio_encoders = types.SimpleNamespace(
    load_audio_encoder_from_sd=lambda sd: FakeSheetSage2()
)
sys.modules["comfy"] = comfy
sys.modules["comfy.model_management"] = comfy.model_management
sys.modules["comfy.utils"] = comfy.utils
sys.modules["comfy.audio_encoders"] = comfy.audio_encoders
sys.modules["comfy.audio_encoders.audio_encoders"] = comfy.audio_encoders.audio_encoders

INPUT_DIR = Path(tempfile.mkdtemp(prefix="ace-lyrics-"))
(INPUT_DIR / "original.txt").write_text("[Verse]\n旧歌词\n", encoding="utf-8")
(INPUT_DIR / "song.lrc").write_text("[00:00.00]旧歌词\n", encoding="utf-8")

folder_paths = types.ModuleType("folder_paths")
folder_paths.models_dir = tempfile.gettempdir()
folder_paths.folder_names_and_paths = {}
folder_paths.get_input_directory = lambda: str(INPUT_DIR)
folder_paths.get_output_directory = lambda: str(INPUT_DIR)
folder_paths.get_filename_list = lambda category: ["sheetsage2_bf16.safetensors"]
folder_paths.get_full_path = lambda category, name: None
folder_paths.get_full_path_or_raise = lambda category, name: "fake-sheetsage2.safetensors"
sys.modules["folder_paths"] = folder_paths

spec = importlib.util.spec_from_file_location(
    "yue2_prompt_composer", PKG / "__init__.py", submodule_search_locations=[str(PKG)]
)
assert spec and spec.loader
mod = importlib.util.module_from_spec(spec)
sys.modules["yue2_prompt_composer"] = mod
spec.loader.exec_module(mod)

nodes = sys.modules["yue2_prompt_composer.nodes"]
composer = sys.modules["yue2_prompt_composer.composer"]
runtime = sys.modules["yue2_prompt_composer.llama_runtime"]

# 1. Node registration: prompt composers, params, text join, and ACE cover adapter.
expected = {
    "YuE2PromptComposer", "YuE2LlamaParams",
    "AceMusicPromptComposer", "AceLlamaParams",
    "TextJoinWithSource", "AceCoverAudioToScorePlan", "AceCoverLoadLyricsTxt",
    "AceCoverLoadCaptionLyricsTxt", "AceCoverLrcToStructuredLyrics",
}
assert set(nodes.NODE_CLASS_MAPPINGS) == expected, nodes.NODE_CLASS_MAPPINGS
assert nodes.YuE2PromptComposer.RETURN_NAMES == ("音乐描述", "歌词", "时长")
assert nodes.AceMusicPromptComposer.RETURN_NAMES == ("Caption", "Lyrics", "时长")
assert nodes.YuE2PromptComposer.CATEGORY == "yue2 tools"
assert nodes.YuE2LlamaParams.CATEGORY == "yue2 tools"
assert nodes.AceMusicPromptComposer.CATEGORY == "ace tools"
assert nodes.AceLlamaParams.CATEGORY == "ace tools"
schema = nodes.AceMusicPromptComposer.INPUT_TYPES()
assert schema["required"]["制作类型"][0] == ["歌曲创作", "纯音乐", "翻唱"]
assert schema["required"]["目标时长秒"][1]["max"] == 600
assert len(schema["required"]["歌词语言"][0]) == 31
assert "参考歌词" in schema["optional"]
assert schema["optional"]["参考歌词"][1]["multiline"] is True
assert schema["optional"]["严格约束原歌词"][1]["default"] is True

# 1a. Reference-lyrics structure: confirmed structure gives a template;
# section/line layout and per-line char ranges are hard-checked. Plain
# lyrics keep line count and char ranges without any section tags.
reference = "[Verse]\n月光落在旧窗台上\n风把往事吹得很轻\n[Chorus]\n一句晚安没说出口\n再见"
assert composer.lyrics_has_confirmed_structure(reference) is True
assert composer.lyrics_has_confirmed_structure("月光落在旧窗台上\n风把往事吹得很轻") is False
plain_hint = composer.lyrics_metric_hint("月光落在旧窗台上\n风把往事吹得很轻")
assert "未确认段落结构" in plain_hint, plain_hint
assert "第1句8字（允许6–10字）" in plain_hint, plain_hint
assert "第2句8字（允许6–10字）" in plain_hint, plain_hint
assert "禁止用斜杠或竖线" in plain_hint, plain_hint
hint = composer.lyrics_metric_hint(reference)
assert "[Verse] 第1句8字（允许6–10字）；第2句8字（允许6–10字）" in hint, hint
assert "[Chorus] 第1句8字（允许6–10字）；第2句2字（允许1–3字）" in hint, hint
assert " / " not in hint and "禁止用斜杠或竖线" in hint, hint
good = "[Verse]\n春风拂过旧窗台前\n落叶飘进小小庭院\n[Chorus]\n一句珍重藏心头呀\n再见"
char_diff = "[Verse]\n春风拂过长窗台前\n落叶飘进小小庭院\n[Chorus]\n一句珍重藏在心间\n再见"
bad = "[Verse]\n春风拂过旧窗台前\n落叶飘进小小庭院\n[Chorus]\n一句珍重藏心头呀\n再见\n多余一句"
char_bad = "[Verse]\n春风拂过旧窗台前\n落叶飘进小小庭院\n[Chorus]\n这一句写得实在是太长啦\n再见"
assert composer.lyrics_metric_mismatch(reference, good) is False
assert composer.lyrics_metric_mismatch(reference, char_diff) is False
assert composer.lyrics_metric_mismatch(reference, bad) is True
assert composer.lyrics_metric_mismatch(reference, char_bad) is True
assert composer.lyrics_metric_mismatches(reference, char_bad)[0].startswith("[Chorus] 第1句字数超出范围")
plain_ref = "月光落在旧窗台上\n风把往事吹得很轻"
assert composer.lyrics_metric_mismatches(plain_ref, "春风拂过旧窗台前\n落叶飘进小小庭院", require_structure=False) == []
assert composer.lyrics_metric_mismatches(plain_ref, "春风拂过旧窗台前\n落叶飘进小小庭院\n多一句", require_structure=False)
assert composer.lyrics_metric_mismatches(plain_ref, "春风拂过旧窗台前长了很多字\n落叶飘进小小庭院", require_structure=False)
assert composer.lyrics_strip_structure("[Verse]\n第一句\n[Chorus]\n第二句") == "第一句\n第二句"
assert composer.ace_validate_lyrics("第一句\n第二句", "翻唱", require_structure=False) == "第一句\n第二句"
try:
    composer.ace_validate_lyrics("第一句\n第二句", "翻唱")
except ValueError:
    pass
else:
    raise AssertionError("default cover lyrics validation must still require structure tags")

# 1b. Generic text join node: count-controlled, source labels, newline blocks.
join = nodes.TextJoinWithSource()
join_schema = join.INPUT_TYPES()
assert join_schema["required"]["拼接数量"][1]["max"] == 16
assert "文本16" in join_schema["required"]
assert nodes.TextJoinWithSource.RETURN_NAMES == ("拼接文本",)
out = join.join(
    2, "歌曲风格\n歌词",
    文本1="J-pop, 172 BPM",
    文本2="[Verse]\n花が咲く\n\n[Chorus]\n走り出せ",
)
assert out == (
    "【歌曲风格】\nJ-pop, 172 BPM\n\n"
    "【歌词】\n[Verse]\n花が咲く\n\n[Chorus]\n走り出せ",
), repr(out)
out2 = join.join(
    3, "A\n\nC", 段落间空行=False, 包含序号=True,
    文本1="x", 文本2="y", 文本3="z",
)
assert out2 == ("【1. A】\nx\n【2. 来源 2】\ny\n【3. C】\nz",), repr(out2)

# 1b-2. Caption/lyrics txt loader: split saved ACE-cover-lrc files back apart.
loader = nodes.AceCoverLoadCaptionLyricsTxt()
assert loader.RETURN_NAMES == ("caption", "lyrics", "已有文件", "文本")
cap, lyr = loader.parse(
    "【1. 歌曲风格】\nJ-pop, 172 BPM\n\n【2. 歌词】\n[Verse]\n花が咲く\n\n[Chorus]\n走り出せ\n"
)
assert (cap, lyr) == (
    "J-pop, 172 BPM",
    "[Verse]\n花が咲く\n\n[Chorus]\n走り出せ",
), (cap, lyr)
assert loader.parse("【歌曲风格】\nJ-pop\n\n【歌词】\n[Verse]\n花が咲く\n") == (
    "J-pop",
    "[Verse]\n花が咲く",
)
cap_schema = loader.INPUT_TYPES()
assert cap_schema["optional"]["文本"][1]["forceInput"] is True
(INPUT_DIR / "caption_lyrics.txt").write_text(
    "【1. 歌曲风格】\nJ-pop, 172 BPM\n\n【2. 歌词】\n[Verse]\n花が咲く\n", encoding="utf-8"
)
_saved_text = "【1. 歌曲风格】\nJ-pop, 172 BPM\n\n【2. 歌词】\n[Verse]\n花が咲く\n"
assert loader.load("caption_lyrics.txt") == (
    "J-pop, 172 BPM", "[Verse]\n花が咲く", True, _saved_text
), loader.load("caption_lyrics.txt")
assert loader.load("caption_lyrics.txt", 文本="【1. 歌曲风格】\n连入风格\n\n【2. 歌词】\n连入歌词") == (
    "连入风格", "连入歌词", True, "【1. 歌曲风格】\n连入风格\n\n【2. 歌词】\n连入歌词"
)
assert loader.load("caption_lyrics.txt", 文本="caption_lyrics.txt") == (
    "J-pop, 172 BPM", "[Verse]\n花が咲く", True, _saved_text
)
assert loader.load("caption_lyrics.txt", 文本="[Verse]\n纯歌词\n") == (
    "", "[Verse]\n纯歌词", True, "[Verse]\n纯歌词"
)
assert loader.load("<把『风格+歌词』txt放进ComfyUI/output目录>") == ("", "", False, "")
assert loader.load(loader._NO_FILE) == ("", "", False, "")
assert loader.INPUT_TYPES()["required"]["文件"][0][0] == loader._NO_FILE

# 1c. ACE cover adapter: audio -> ABC + YAML plan contract.
cover = nodes.AceCoverAudioToScorePlan()
cover_schema = cover.INPUT_TYPES()
assert cover_schema["required"]["audio"][0] == "AUDIO"
assert cover_schema["optional"]["mode"][1]["default"] == "full"
assert nodes.AceCoverAudioToScorePlan.RETURN_NAMES == (
    "abc", "plan", "duration", "bpm", "keyscale", "timesignature", "caption", "structure_hint",
)
abc_meta = sys.modules["yue2_prompt_composer.ace_cover_audio"].parse_abc_header(
    "X:1\nM:4/4\nQ:1/4=62\nK:Ab\n"
)
assert abc_meta["bpm"] == 62 and abc_meta["keyscale"] == "A♭ major"

fake_audio = {"waveform": types.SimpleNamespace(shape=(1, 2, 16000)), "sample_rate": 16000}
out_cover = cover.convert(
    fake_audio, "sheetsage2_bf16.safetensors", caption="", mode="full"
)
assert out_cover[0].startswith("X:1\n"), repr(out_cover[0])
assert out_cover[1].endswith("duration: 1.00\n"), repr(out_cover[1])
assert out_cover[2] == 1.0 and out_cover[3] == 62
assert out_cover[4] == "A♭ major" and out_cover[5] == 4
assert "A♭ major" in out_cover[6]
assert "原曲结构" not in out_cover[6], repr(out_cover[6])
assert out_cover[6] == (
    "cover of a A♭ major song at 62 BPM in 4/4 time, following the transcribed "
    "melody and chords, 1.0 seconds long"
)
assert "原曲结构（由ABC提取）：intro 2小节 / verse 2小节" in out_cover[7]
# The ACE conditioning plan must stay free of Chinese structure hints; the hint
# has its own output for the LLM composer / LRC node.
assert "原曲结构" not in out_cover[1], repr(out_cover[1])
assert out_cover[1].startswith("caption: \"cover of a "), repr(out_cover[1])

out_cover_zh = cover.convert(
    fake_audio, "sheetsage2_bf16.safetensors", caption="", mode="full", language="zh"
)
assert "Chinese-language vocals" in out_cover_zh[6], repr(out_cover_zh[6])
assert 'language: "zh"' in out_cover_zh[1], repr(out_cover_zh[1])
assert "原曲结构" not in out_cover_zh[6] and "原曲结构" not in out_cover_zh[1]

out_cover_custom = cover.convert(
    fake_audio, "sheetsage2_bf16.safetensors",
    caption="温柔女声，钢琴抒情，华语流行", mode="full", language="zh",
)
expected_custom = (
    "温柔女声，钢琴抒情，华语流行, A♭ major song at 62 BPM in 4/4 time, "
    "following the transcribed melody and chords, Chinese-language vocals, 1.0 seconds long"
)
assert out_cover_custom[6] == expected_custom, repr(out_cover_custom[6])
assert f'caption: "{expected_custom}"' in out_cover_custom[1], repr(out_cover_custom[1])
assert 'language: "zh"' in out_cover_custom[1], repr(out_cover_custom[1])
assert "原曲结构" not in out_cover_custom[6] and "原曲结构" not in out_cover_custom[1]

# 1d. Reference-lyrics txt loader node.
loader = nodes.AceCoverLoadLyricsTxt()
loader_schema = loader.INPUT_TYPES()
assert "original.txt" in loader_schema["required"]["歌词文件"][0]
assert "song.lrc" in loader_schema["required"]["歌词文件"][0]
assert "保留时间戳" in loader_schema["optional"]
assert nodes.AceCoverLoadLyricsTxt.RETURN_NAMES == ("参考歌词",)
assert loader.load("song.lrc", 保留时间戳=False)[0] == "旧歌词"
assert "[00:00.00]" in loader.load("song.lrc", 保留时间戳=True)[0]

# 1e. LRC -> structured lyrics node.
lrc_node = nodes.AceCoverLrcToStructuredLyrics()
lrc_schema = lrc_node.INPUT_TYPES()
assert lrc_schema["optional"]["拍号"][1]["default"] == 4
assert lrc_schema["optional"]["严格约束原歌词"][1]["default"] is True
assert nodes.AceCoverLrcToStructuredLyrics.RETURN_NAMES == ("结构歌词", "分段明细", "严格约束")
lrc_out, lrc_debug, lrc_strict = lrc_node.convert(
    "[00:00.00]月光落在旧窗台上\n[00:04.00]风把往事吹得很轻\n[00:08.00]一句晚安没说出口",
    原曲结构="verse 2小节 / chorus 1小节",
    bpm=60,
    拍号=4,
    音频时长秒=12,
)
assert "[Verse]" in lrc_out and "[Chorus]" in lrc_out, lrc_out
assert "Verse:" in lrc_debug and "Chorus:" in lrc_debug, lrc_debug
assert lrc_strict is True
assert lrc_node.convert("[00:00.00]一句话", 严格约束原歌词=False)[2] is False

# 2. Grammar separation.
assert "\\\"style\\\"" in runtime.JSON_GRAMMAR_YUE2
assert "\\\"Caption\\\"" in runtime.JSON_GRAMMAR_ACE
assert "style" not in runtime.JSON_GRAMMAR_ACE
assert runtime.grammar_for_alias(runtime.ACE_MODEL_ALIAS) == runtime.JSON_GRAMMAR_ACE
assert runtime.grammar_for_alias(runtime.MODEL_ALIAS) == runtime.JSON_GRAMMAR_YUE2

# 3. ACE prompt building.
sys_prompt = composer.ace_build_system_prompt("歌曲创作", "中文")
assert "Chinese-language vocals" in sys_prompt
assert "4096" in sys_prompt
assert "不要输出 plan" in sys_prompt
assert "每一句唱词必须独占一行" in sys_prompt
cover_prompt = composer.ace_build_system_prompt("翻唱", "中文")
assert "禁止输出空 Lyrics" in cover_prompt
pure_prompt = composer.ace_build_system_prompt("纯音乐", "中文")
assert "只输出结构标签行" in pure_prompt

# 4. ACE validation: normal song.
caption, lyrics = composer.ace_parse_and_validate(
    '{"Caption":"A bright Japanese anime opening theme, J-pop meets J-rock, '
    '172 BPM, 4/4, A major, Japanese-language vocals, powerful female vocal.", '
    '"Lyrics":"[Verse]\\n花が咲く朝\\n風が歌う\\n\\n[Chorus]\\n走り出せ\\n空へ"}',
    "歌曲创作",
)
assert caption.startswith("A bright Japanese")
assert lyrics.startswith("[Verse]") and "[Chorus]" in lyrics

# 5. Pure mode keeps only bracket tags, even when the model leaks words.
cap, lyr = composer.ace_parse_and_validate(
    '{"Caption":"Melancholic cinematic instrumental, no vocals, 72 BPM.", '
    '"Lyrics":"[Intro]\\n[Theme A]\\n[Outro]\\n不该出现的唱词"}',
    "纯音乐",
)
assert "不该出现的唱词" not in lyr
assert "[Intro]" in lyr and "[Outro]" in lyr

# 6. Empty lyrics = instrumental; missing tag and over-length are rejected.
assert composer.ace_parse_and_validate('{"Caption":"Warm piano.", "Lyrics":""}', "歌曲创作")[1] == ""
for bad, fragment in [
    ('{"Caption":"Warm piano.", "Lyrics":"no tags here"}', "结构标签"),
    ('{"Caption":"' + "a" * 4100 + '", "Lyrics":""}', "4096"),
    (
        '{"Caption":"Warm piano.", "Lyrics":"[Verse]\\n夜色微凉 / 我把心事写满整页的信纸"}',
        "一行只能写一句",
    ),
    (
        '{"Caption":"Warm piano.", "Lyrics":"[Verse]\\n第1句8字"}',
        "一行只能写一句",
    ),
]:
    try:
        composer.ace_parse_and_validate(bad, "歌曲创作")
    except ValueError as exc:
        assert fragment in str(exc), (fragment, str(exc))
    else:
        raise AssertionError("expected ValueError for: " + fragment)

# 7. Field fallback accepts legacy keys and maps them to ACE fields.
cap, lyr = composer.ace_parse_and_validate(
    '{"style":"Soft acoustic ballad.", "lyrics":"[Verse]\\nhello\\n\\n[Chorus]\\nworld"}',
    "歌曲创作",
)
assert cap == "Soft acoustic ballad." and "[Chorus]" in lyr

# 8. Original YuE2 contract still works.
style, lyrics = composer.parse_and_validate(
    '{"style":"English, warm piano pop, expressive female voice, acoustic piano, '
    'rounded bass and light drums, lyrical memorable melody, unhurried phrasing, 88 BPM", '
    '"lyrics":"[Verse]\\nhello\\n\\n[Chorus]\\nworld"}',
    "文生音乐",
)
assert style.startswith("English") and "[Verse]" in lyrics

print("ACE adapter smoke test: PASS")
