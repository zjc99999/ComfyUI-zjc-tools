import importlib.util
import sys
import tempfile
import types
from pathlib import Path

PKG = Path(__file__).resolve().parent

# --- Stub the ComfyUI-only imports so the package can be imported standalone.
comfy = types.ModuleType("comfy")
comfy.model_management = types.SimpleNamespace(soft_empty_cache=lambda **kwargs: None)
sys.modules["comfy"] = comfy
sys.modules["comfy.model_management"] = comfy.model_management

folder_paths = types.ModuleType("folder_paths")
folder_paths.models_dir = tempfile.gettempdir()
folder_paths.folder_names_and_paths = {}
folder_paths.get_filename_list = lambda category: []
folder_paths.get_full_path = lambda category, name: None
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

# 1. Node registration: original two plus new two.
expected = {
    "YuE2PromptComposer", "YuE2LlamaParams",
    "AceMusicPromptComposer", "AceLlamaParams",
    "TextJoinWithSource",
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
