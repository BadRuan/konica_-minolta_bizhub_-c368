"""回归：原版公文字体（本地私有）必须进入镜像、优先于 Fandol 匹配。

字体二进制不入 git；公开仓库只有 README/.gitkeep，构建时目录为空也能成功。
本文件做静态契约检查：17 个公文字族的 prefer 映射、字体文件 SHA256、镜像内
app 可读性；真实 DOCX→PDF 落字语义见 tests/test_font_pdf_semantics.py。
"""

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
DOCKERFILE = REPO_ROOT / "Dockerfile"
FONTCONF = REPO_ROOT / "assets" / "fontconfig" / "99-zh-cn-office-fonts.conf"
GITIGNORE = REPO_ROOT / ".gitignore"
DOCKERIGNORE = REPO_ROOT / ".dockerignore"
LICENSED_FONTS = REPO_ROOT / "assets" / "fonts-licensed"


@dataclass(frozen=True)
class LicensedFontRow:
    """一个公文字族：DOCX 来源族名 → fontconfig 原版 family → PDF PostScript 名。

    source_family 是 DOCX 中实际书写的族名；alias_source 是 fontconfig 需要声明
    的来源族名（None 表示字体自带 family，例如 微软雅黑 Light 无 alias）。
    allowed_extra 是同一段落允许一并出现（缺字时 Fandol 兜底）的 BaseFont。
    fallback_basefonts 是 assets/fonts-licensed 缺失时的预期降级字体。
    """

    marker: str
    source_family: str
    filename: str
    sha256: str
    original_family: str
    expected_basefont: str
    fallback_basefonts: tuple[str, ...]
    allowed_extra: tuple[str, ...] = ()
    bold: bool = False
    alias_source: str | None = None

    @property
    def path(self) -> Path:
        return LICENSED_FONTS / self.filename

    @property
    def installed_path(self) -> str:
        return f"/usr/share/fonts/truetype/licensed/{self.filename}"


# 矩阵来源：docs/superpowers/plans/2026-12-10-font-test-hardening.md §2；
# SHA256 与 公文字体/ 目录逐字节一致（t1 已核对 17/17）。
LICENSED_FONT_ROWS: tuple[LicensedFontRow, ...] = (
    LicensedFontRow(
        "M01", "方正大标宋简体", "方正大标宋简体.TTF",
        "c7e50c2b574ab3632185873b526460e790bb512609d04bb8b731306637c97ad6",
        "FZDaBiaoSong-B06S", "FZDBSJW--GB1-0",
        ("FandolSong-Regular",), ("FandolSong-Regular",), alias_source="方正大标宋简体",
    ),
    LicensedFontRow(
        "M02", "方正仿宋_GBK", "方正仿宋_GBK.TTF",
        "0210c1d490ddf37e8f58412ffbe34e08597acf7f9aa1aead61a54b336f5e477b",
        "FZFangSong-Z02", "FZFSK--GBK1-0",
        ("FandolFang-Regular",), alias_source="方正仿宋_GBK",
    ),
    LicensedFontRow(
        "M03", "方正黑体_GBK", "方正黑体_GBK.TTF",
        "3bfa92b9e30aca6b9bb691d9a742ab14e77b324b6dfd4c1373f7640de0ffae7b",
        "FZHei-B01", "FZHTK--GBK1-0",
        ("FandolHei-Regular",), alias_source="方正黑体_GBK",
    ),
    LicensedFontRow(
        "M04", "方正楷体_GBK", "方正楷体_GBK.TTF",
        "3cfc4617e79091713003996035dc9f73708ed90ab57df765a9b7f4d5ac0d0223",
        "FZKai-Z03", "FZKTK--GBK1-0",
        ("FandolKai-Regular",), alias_source="方正楷体_GBK",
    ),
    LicensedFontRow(
        "M05", "方正隶二简体", "方正隶二简体.ttf",
        "b166f100717bb66bc15f3796d33c46e784f34e5cb350f12de5d0efc66a343b2f",
        "FZLiShu II-S06S", "FZL2JW--GB1-0",
        ("FandolSong-Regular",), ("FandolSong-Regular",), alias_source="方正隶二简体",
    ),
    LicensedFontRow(
        "M06", "方正启体简体", "方正启体简体.ttf",
        "2ea685171d352183049d70d8cca8419990e8c347071ebdc30b7e7997ceb9ec4e",
        "FZQiTi-S14S", "FZQTJW--GB1-0",
        ("FandolKai-Regular",), ("FandolKai-Regular",), alias_source="方正启体简体",
    ),
    LicensedFontRow(
        "M07", "方正小标宋简体", "方正小标宋简体.ttf",
        "5b1d10a2543c436df12aa292b05bff59ce6dae1b5351a90892599a7b3fed5904",
        "FZXiaoBiaoSong-B05S", "FZXBSJW--GB1-0",
        ("FandolSong-Regular",), ("FandolSong-Regular",), alias_source="方正小标宋简体",
    ),
    LicensedFontRow(
        "M08", "方正小标宋_GBK", "方正小标宋_GBK.TTF",
        "ca81f055765cdfff6dd44e01c35c18c426b77ab1807620e4a74aac9f8006e9b9",
        "FZXiaoBiaoSong-B05", "FZXBSK--GBK1-0",
        ("FandolSong-Regular",), alias_source="方正小标宋_GBK",
    ),
    LicensedFontRow(
        "M09", "仿宋_GB2312", "仿宋_GB2312.ttf",
        "fef7cf991b458cabd184b73378918d9d15429010e1d6c804f08d394395c3c3b4",
        "FangSong_GB2312", "FangSong_GB2312",
        ("FandolFang-Regular",), ("FandolFang-Regular",), alias_source="仿宋_GB2312",
    ),
    LicensedFontRow(
        "M10", "华文中宋", "华文中宋.ttf",
        "0d0e8ba436f803236fa10c27903327284c39186a6e7d859e0fae423d11c44583",
        "STZhongsong", "STZhongsong",
        ("FandolSong-Regular",), alias_source="华文中宋",
    ),
    LicensedFontRow(
        "M11", "楷体_GB2312", "楷体_GB2312.ttf",
        "99092cbb0df301625f46509e85854db8685556551742097ab3fbbc2e2ca0778b",
        "KaiTi_GB2312", "KaiTi_GB2312",
        ("FandolKai-Regular",), ("FandolKai-Regular",), alias_source="楷体_GB2312",
    ),
    LicensedFontRow(
        "M12", "微软雅黑", "msyh.ttc",
        "d79c55e68b1131eea0cc1c47be4f572d964f28c682e143db2ad09c1e4cb07a3f",
        "Microsoft YaHei", "MicrosoftYaHei",
        ("NotoSansCJKsc-Regular",), alias_source="微软雅黑",
    ),
    LicensedFontRow(
        "M13", "微软雅黑", "msyhbd.ttc",
        "4508821b3dffe01f0ef5e5326a3e60df705a44633858811f67b6982dce3f6ee6",
        "Microsoft YaHei", "MicrosoftYaHei-Bold",
        ("NotoSansCJKsc-Bold",), bold=True, alias_source="微软雅黑",
    ),
    LicensedFontRow(
        "M14", "微软雅黑 Light", "msyhl.ttc",
        "7e9bdf90bb5d3fe1b5975fc8ae31944b8fa674122261f92c28d4ec0b9c482fa1",
        "Microsoft YaHei Light", "MicrosoftYaHeiLight",
        ("FandolSong-Regular", "NotoSansCJKsc-Regular"),
    ),
    LicensedFontRow(
        "M15", "黑体", "simhei.ttf",
        "9b1959db3b3abeb7efdaec26edf7dfe871a6039de8d614af7248575207be629e",
        "SimHei", "SimHei",
        ("FandolHei-Regular",), alias_source="黑体",
    ),
    LicensedFontRow(
        "M16", "楷体", "simkai.ttf",
        "95b3e69321f4e55f6ecf36b29d1e31a0c1205acfde0117df6472a17494c3cbd2",
        "KaiTi", "KaiTi",
        ("FandolKai-Regular",), alias_source="楷体",
    ),
    LicensedFontRow(
        "M17", "宋体", "simsun.ttc",
        "1526ac24375f51f6eb73bc2d3f8072dbe4a80a3a65217677c9d9a84f67dab2ab",
        "SimSun", "SimSun",
        ("FandolSong-Regular",), alias_source="宋体",
    ),
)


def test_dockerfile_copies_licensed_fonts() -> None:
    text = DOCKERFILE.read_text(encoding="utf-8")
    assert re.search(r"COPY[^\n]*assets/fonts-licensed", text), (
        "Dockerfile 必须 COPY assets/fonts-licensed（原版字体本地注入，不提交 git）"
    )
    assert "/usr/share/fonts/truetype/licensed" in text


def test_fontconfig_prefers_original_family_names() -> None:
    text = FONTCONF.read_text(encoding="utf-8")
    for source, original in {
        "仿宋_GB2312": "FangSong_GB2312",
        "方正小标宋简体": "FZXiaoBiaoSong-B05S",
        "宋体": "SimSun",
        "黑体": "SimHei",
        "楷体": "KaiTi",
        "微软雅黑": "Microsoft YaHei",
    }.items():
        block = re.search(
            rf"<family>{re.escape(source)}</family>.*?</alias>", text, re.DOTALL
        )
        assert block, f"fontconfig 缺少族名 {source}"
        assert original in block.group(0), (
            f"{source} 的 prefer 必须包含原版 family {original}"
        )


def test_licensed_fonts_are_not_committed_but_can_build() -> None:
    gitignore = GITIGNORE.read_text(encoding="utf-8")
    assert "assets/fonts-licensed/*" in gitignore
    assert "!assets/fonts-licensed/.gitkeep" in gitignore

    dockerignore = DOCKERIGNORE.read_text(encoding="utf-8")
    active_lines = [
        line for line in dockerignore.splitlines() if not line.strip().startswith("#")
    ]
    assert not any("assets/fonts-licensed" in line for line in active_lines), (
        ".dockerignore 不能排除 assets/fonts-licensed，否则本机构建无法把原版字体 COPY 进镜像"
    )


def _alias_block(text: str, source: str) -> str | None:
    match = re.search(
        rf"<alias[^>]*>\s*<family>{re.escape(source)}</family>.*?</alias>",
        text,
        re.DOTALL,
    )
    return match.group(0) if match else None


def _prefers(text: str, source: str, original: str) -> bool:
    block = _alias_block(text, source)
    return bool(block and f"<family>{original}</family>" in block)


def _font_declares(data: bytes, name: str) -> bool:
    """字体 name 表里是否声明了某个名字（UTF-16BE / latin-1 两种常见编码）。"""
    for encoding in ("utf-16-be", "latin-1"):
        try:
            if name.encode(encoding) in data:
                return True
        except UnicodeEncodeError:
            continue
    return False


def _world_readable_copy_mode(dockerfile_line: str) -> bool:
    match = re.search(r"COPY[^\n]*--chmod=([0-7]+)", dockerfile_line)
    return bool(match and int(match.group(1), 8) & 0o004)


@pytest.mark.parametrize(
    "row", LICENSED_FONT_ROWS, ids=[f"{r.marker}-{r.source_family}" for r in LICENSED_FONT_ROWS]
)
def test_fontconfig_maps_source_family_to_original(row: LicensedFontRow) -> None:
    """17 个来源族名逐一映射到原版 family（Light 由字体自带 family，无 alias）。"""
    text = FONTCONF.read_text(encoding="utf-8")
    if row.alias_source is None:
        assert _alias_block(text, row.source_family) is None, (
            f"{row.source_family} 无需 fontconfig alias（family 由字体 name 表提供）"
        )
        return
    assert _prefers(text, row.alias_source, row.original_family), (
        f"{row.alias_source} 的 prefer 必须包含原版 family {row.original_family}"
    )


@pytest.mark.parametrize(
    "row", LICENSED_FONT_ROWS, ids=[f"{r.marker}-{r.filename}" for r in LICENSED_FONT_ROWS]
)
def test_licensed_font_file_matches_source_sha256(row: LicensedFontRow) -> None:
    """字体文件存在时校验 SHA256 与字体声明的族名/PostScript 名；缺失时显式 skip。"""
    if not row.path.is_file():
        pytest.skip(
            f"缺少 {row.path}（公开仓库不含授权字体；t1 记录 sha256={row.sha256}），"
            f"{row.source_family} 的文件级校验跳过"
        )
    data = row.path.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    assert digest == row.sha256, (
        f"{row.filename} 与 t1 记录的源文件不一致：{digest} != {row.sha256}"
    )
    assert _font_declares(data, row.original_family), (
        f"{row.filename} 未声明原版 family {row.original_family}"
    )
    assert _font_declares(data, row.expected_basefont), (
        f"{row.filename} 未声明期望 PostScript 名 {row.expected_basefont}"
    )


def test_dockerfile_makes_licensed_fonts_app_readable() -> None:
    """宿主 0400 字体经 root COPY 保留模式，必须显式放宽为 app 可读。"""
    lines = DOCKERFILE.read_text(encoding="utf-8").splitlines()
    copy_index = next(
        i for i, line in enumerate(lines)
        if re.search(r"COPY[^\n]*assets/fonts-licensed", line)
    )
    copy_line = lines[copy_index]
    later = "\n".join(lines[copy_index + 1:])
    assert _world_readable_copy_mode(copy_line) or re.search(
        r"RUN[^\n]*chmod[^\n]*(a\+rX?|o\+r)[^\n]*/usr/share/fonts/truetype/licensed", later
    ), (
        "Dockerfile 必须在 COPY assets/fonts-licensed 后让 app 可读（chmod a+r 或 --chmod=0644），"
        "否则宿主 0400 字体进镜像后仍不可读，LibreOffice 会静默丢字"
    )
    assert re.search(r"USER\s+app", later), (
        "授权字体放宽权限后镜像仍必须以 app 运行，否则“app 可读”断言没有意义"
    )


def test_alias_check_detects_removed_and_rewritten_mapping() -> None:
    """变异自检：删掉 alias、改掉原版 family，检测函数都必须由绿转红。"""
    text = FONTCONF.read_text(encoding="utf-8")
    source, original = "方正仿宋_GBK", "FZFangSong-Z02"
    assert _prefers(text, source, original)

    block = _alias_block(text, source)
    assert block, f"fontconfig 缺少 {source} 的 alias"
    mutated = text.replace(block, "", 1)
    assert not _prefers(mutated, source, original), "删除 alias 后检测函数必须报错"

    rewritten = text.replace(
        f"<family>{source}</family><prefer><family>{original}</family>",
        f"<family>{source}</family><prefer><family>FandolFang</family>",
        1,
    )
    assert rewritten != text
    assert not _prefers(rewritten, source, original), "改写原版 family 后检测函数必须报错"
