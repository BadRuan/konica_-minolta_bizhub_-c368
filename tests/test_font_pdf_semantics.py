"""真实 DOCX→PDF 落字语义回归：17 个公文字族逐一断言 PDF 内嵌 BaseFont。

默认跳过（不开集成门控时不会碰 podman）；强制门控：
    podman build -t localhost/print_server_backend:fonttest .
    FONT_PDF_E2E=1 FONT_TEST_IMAGE=localhost/print_server_backend:fonttest \
      uv run pytest -q tests/test_font_pdf_semantics.py
兼容旧门控 RUN_FONT_INTEGRATION=1。门控开启后镜像/字体缺失会 pytest.fail，
绝不会静默跳过（skip 只用于“公开仓库没有授权字体”这一种情况）。

覆盖点：
- 合法 DOCX（rFonts 四属性 + w:hint="eastAsia"，正文用来源族名）逐字族真实转换；
- PDF 中必须出现期望的原版 PostScript 名，缺字（〇）允许登记过的 Fandol 兜底；
- 空字体目录时降级到 Fandol/Noto 且不丢文本（负例）；
- 镜像内字体对运行用户 app 可读（0400 回归）；
- 变异自检：篡改期望 BaseFont 后检测函数必须由绿转红。
"""

import os
import pwd
import shlex
import shutil
import subprocess
import zipfile
from dataclasses import replace
from pathlib import Path
from xml.etree import ElementTree
from xml.sax.saxutils import quoteattr

import pytest
from pypdf import PdfReader

from tests.test_licensed_fonts import LICENSED_FONT_ROWS, LicensedFontRow

REPO_ROOT = Path(__file__).resolve().parents[1]
W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"

IMAGE = os.environ.get("FONT_TEST_IMAGE", "").strip()
FORCED = (
    os.environ.get("FONT_PDF_E2E", "").strip() == "1"
    or os.environ.get("RUN_FONT_INTEGRATION", "").strip() == "1"
)

pytestmark = pytest.mark.skipif(
    not FORCED,
    reason=(
        "集成测试默认跳过：设置 FONT_PDF_E2E=1（或 RUN_FONT_INTEGRATION=1）"
        "与 FONT_TEST_IMAGE 后运行"
    ),
)

_CONTENT_TYPES = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
</Types>
"""

_RELS = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="{REL_NS}">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>
</Relationships>
"""


def _text(row: LicensedFontRow) -> str:
    return f"{row.marker} 公文测试〇 中华人民共和国 ABC123"


def _document_xml(row: LicensedFontRow) -> str:
    """生成合法 DOCX 正文：rFonts 四属性齐全并带 eastAsia 提示（t1 已排除该变量）。"""
    family = quoteattr(row.source_family)
    bold = "<w:b/><w:bCs/>" if row.bold else ""
    rpr = (
        f"<w:rFonts w:ascii={family} w:hAnsi={family} w:eastAsia={family} "
        f'w:cs={family} w:hint="eastAsia"/>{bold}<w:sz w:val="24"/>'
        '<w:lang w:val="en-US" w:eastAsia="zh-CN"/>'
    )
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        f'<w:document xmlns:w="{W_NS}"><w:body>'
        f'<w:p><w:pPr><w:jc w:val="left"/></w:pPr><w:r><w:rPr>{rpr}</w:rPr>'
        f'<w:t xml:space="preserve">{_text(row)}</w:t></w:r></w:p>'
        '<w:sectPr><w:pgSz w:w="11906" w:h="16838"/></w:sectPr>'
        "</w:body></w:document>"
    )


def _write_docx(path: Path, row: LicensedFontRow) -> None:
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", _CONTENT_TYPES)
        archive.writestr("_rels/.rels", _RELS)
        archive.writestr("word/document.xml", _document_xml(row))


def _run(args: list[str], timeout: int = 600) -> subprocess.CompletedProcess[str]:
    """podman 的镜像存储在真实用户 HOME 下；测试里的 HOME=/tmp/lo-home 只给 LibreOffice。

    用 pwd 取系统用户家目录，避免 ``HOME=/tmp/lo-home pytest`` 时 podman 换库。
    """
    env = os.environ.copy()
    env["HOME"] = pwd.getpwuid(os.getuid()).pw_dir
    return subprocess.run(
        args, capture_output=True, text=True, timeout=timeout, env=env
    )


def _ensure_image(image: str) -> None:
    if not image:
        pytest.fail(
            "集成门控已开启但未设置 FONT_TEST_IMAGE，拒绝静默跳过；"
            "例如 FONT_TEST_IMAGE=localhost/print_server_backend:fonttest"
        )
    if shutil.which("podman") is None:
        pytest.fail("集成门控已开启但本机没有 podman，无法运行 DOCX→PDF 集成测试")
    probe = _run(["podman", "image", "inspect", image], timeout=120)
    if probe.returncode != 0:
        pytest.fail(
            f"镜像 {image} 不存在或不可用（先 podman build -t {image} .）：\n"
            f"{probe.stderr.strip()[-500:]}"
        )


@pytest.fixture(scope="module")
def image() -> str:
    _ensure_image(IMAGE)
    return IMAGE


@pytest.fixture(scope="module")
def converted(image: str, tmp_path_factory: pytest.TempPathFactory):
    """用镜像内转换器跑 17 个 DOCX（镜像 USER app，keep-id 保持宿主可写）。"""
    work = tmp_path_factory.mktemp("font-pdf-normal")
    docx_dir, out_dir = work / "docx", work / "out"
    docx_dir.mkdir()
    out_dir.mkdir()
    rows = [row for row in LICENSED_FONT_ROWS if row.path.is_file()]
    for row in rows:
        _write_docx(docx_dir / f"{row.marker}.docx", row)
    if not rows:
        return work, out_dir, rows
    proc = _run([
        "podman", "run", "--rm", "--userns=keep-id",
        "-v", f"{work}:/work:z", "-w", "/work", "--entrypoint", "sh", image,
        "-c", "soffice --headless --convert-to pdf --outdir /work/out /work/docx/*.docx",
    ])
    assert proc.returncode == 0, (
        "DOCX→PDF 转换失败（镜像内 soffice 返回非 0）：\n"
        f"{proc.stdout.strip()[-800:]}\n{proc.stderr.strip()[-800:]}"
    )
    return work, out_dir, rows


@pytest.fixture(scope="module")
def fallback_converted(image: str, tmp_path_factory: pytest.TempPathFactory):
    """把空目录挂到字体安装点，验证缺字体时降级且不丢字（负例）。"""
    work = tmp_path_factory.mktemp("font-pdf-fallback")
    docx_dir, out_dir, empty_dir = work / "docx", work / "out", work / "empty"
    for directory in (docx_dir, out_dir, empty_dir):
        directory.mkdir()
    for row in LICENSED_FONT_ROWS:
        _write_docx(docx_dir / f"{row.marker}.docx", row)
    # root 容器里 chmod 放行 su app 写输出目录；fc-cache 必须在挂载空目录后重建。
    script = (
        "chmod 755 /work && chmod 777 /work/out && fc-cache -f >/dev/null 2>&1 && "
        "su -s /bin/sh app -c "
        "'soffice --headless --convert-to pdf --outdir /work/out /work/docx/*.docx'"
    )
    proc = _run([
        "podman", "run", "--rm", "--user", "0",
        "-v", f"{work}:/work:z",
        "-v", f"{empty_dir}:/usr/share/fonts/truetype/licensed:z",
        "-w", "/work", "--entrypoint", "sh", image, "-c", script,
    ])
    assert proc.returncode == 0, (
        "空字体目录降级转换失败：\n"
        f"{proc.stdout.strip()[-800:]}\n{proc.stderr.strip()[-800:]}"
    )
    return out_dir


def _read_pdf(pdf: Path) -> tuple[PdfReader, list[str], str]:
    reader = PdfReader(str(pdf))
    fonts = sorted({
        str(font.get_object().get("/BaseFont")).split("+")[-1]
        for page in reader.pages
        for font in (page.get("/Resources", {}).get("/Font") or {}).values()
    })
    text = "".join(page.extract_text() or "" for page in reader.pages)
    return reader, fonts, text


def _problems(row: LicensedFontRow, pdf: Path, *, fallback: bool = False) -> list[str]:
    """返回落字断言的问题清单；空清单 = 通过。供变异自检复用。"""
    if not pdf.is_file():
        return [f"{row.marker}: 未生成 {pdf.name}"]
    reader, fonts, text = _read_pdf(pdf)
    problems: list[str] = []
    if len(reader.pages) != 1:
        problems.append(f"页数 {len(reader.pages)} != 1")
    if not fonts:
        problems.append("PDF /Font 为空（字体不可读时 LibreOffice 会静默丢字）")
    if fallback:
        expected = set(row.fallback_basefonts)
        if not expected <= set(fonts):
            problems.append(f"期望降级 {sorted(expected)}，实际 {fonts}")
        if row.expected_basefont in fonts:
            problems.append(f"原版 {row.expected_basefont} 仍出现，兜底未生效")
        allowed = expected | set(row.allowed_extra)
    else:
        if row.expected_basefont not in fonts:
            problems.append(f"期望 {row.expected_basefont}，实际 {fonts}")
        allowed = {row.expected_basefont} | set(row.allowed_extra)
    extra = set(fonts) - allowed
    if extra:
        problems.append(f"混入未登记字体 {sorted(extra)}")
    for fragment in (row.marker, "公文测试", "中华人民共和国", "ABC123"):
        if fragment not in text:
            problems.append(f"文本缺少 {fragment!r}")
    return problems


def test_generated_docx_declares_full_rfonts() -> None:
    """生成器自检：DOCX 的 rFonts 必须四属性齐全且 eastAsia 提示，避免复现 t4 缺陷。"""
    row = LICENSED_FONT_ROWS[-1]
    root = ElementTree.fromstring(_document_xml(row))
    rfonts = root.find(f".//{{{W_NS}}}rFonts")
    assert rfonts is not None, "DOCX 缺少 w:rFonts"
    for attr in ("ascii", "hAnsi", "eastAsia", "cs"):
        assert rfonts.get(f"{{{W_NS}}}{attr}") == row.source_family, (
            f"w:rFonts/@w:{attr} 必须显式等于来源族名 {row.source_family}"
        )
    assert rfonts.get(f"{{{W_NS}}}hint") == "eastAsia"


@pytest.mark.parametrize(
    "row", LICENSED_FONT_ROWS, ids=[f"{r.marker}-{r.source_family}" for r in LICENSED_FONT_ROWS]
)
def test_family_lands_with_original_basefont(
    converted, row: LicensedFontRow
) -> None:
    _, out_dir, _ = converted
    if not row.path.is_file():
        pytest.skip(
            f"缺少 {row.filename}（公开仓库不含授权字体），跳过 {row.source_family} 的真实落字断言"
        )
    problems = _problems(row, out_dir / f"{row.marker}.pdf")
    assert not problems, (
        f"{row.source_family} → {row.expected_basefont} 落字失败："
        + "；".join(problems)
    )


@pytest.mark.parametrize(
    "row", LICENSED_FONT_ROWS, ids=[f"{r.marker}-{r.source_family}" for r in LICENSED_FONT_ROWS]
)
def test_empty_font_dir_falls_back_without_losing_text(
    fallback_converted: Path, row: LicensedFontRow
) -> None:
    problems = _problems(row, fallback_converted / f"{row.marker}.pdf", fallback=True)
    assert not problems, (
        f"{row.source_family} 缺字体时应降级到 {row.fallback_basefonts} 且保留文本："
        + "；".join(problems)
    )


def test_image_fonts_are_readable_by_app(image: str) -> None:
    """0400 回归：镜像内字体文件必须对运行用户 app(uid1000) 可读。"""
    rows = [row for row in LICENSED_FONT_ROWS if row.path.is_file()]
    if not rows:
        pytest.skip("assets/fonts-licensed 为空（公开仓库），无真实字体可检查镜像内可读性")
    checks = " ".join(
        f"test -r {shlex.quote(row.installed_path)} || echo UNREADABLE {shlex.quote(row.installed_path)};"
        for row in rows
    )
    proc = _run([
        "podman", "run", "--rm", "--userns=keep-id", "--entrypoint", "sh", image,
        "-c", f"id -u; {checks}",
    ])
    assert proc.returncode == 0, proc.stderr.strip()[-500:]
    lines = proc.stdout.splitlines()
    assert lines and lines[0].strip() == "1000", (
        f"镜像运行用户必须是 app uid1000，实际 {lines[:1]}"
    )
    assert "UNREADABLE" not in proc.stdout, (
        "镜像内以下字体对 app 不可读（宿主 0400 经 COPY 保留，Dockerfile 必须 chmod a+r）：\n"
        + proc.stdout
    )


def test_detector_flags_wrong_expected_basefont(converted) -> None:
    """变异自检：篡改期望 PostScript 名后，落字检测必须由绿转红。"""
    _, out_dir, rows = converted
    if not rows:
        pytest.skip("assets/fonts-licensed 为空（公开仓库），无法做 PDF 变异自检")
    row = rows[0]
    pdf = out_dir / f"{row.marker}.pdf"
    assert _problems(row, pdf) == [], f"基线应为绿：{_problems(row, pdf)}"
    tampered = replace(row, expected_basefont="DefinitelyNotInstalledFont")
    problems = _problems(tampered, pdf)
    assert problems and any("期望" in item for item in problems), (
        "篡改期望值后检测函数必须报错（否则断言是空转的）"
    )
