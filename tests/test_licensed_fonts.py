"""回归：原版公文字体（本地私有）必须进入镜像、优先于 Fandol 匹配。

字体二进制不入 git；公开仓库只有 README/.gitkeep，构建时目录为空也能成功。
本测试只做静态契约检查，真实字体与 PDF 由容器级验收覆盖。
"""

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
DOCKERFILE = REPO_ROOT / "Dockerfile"
FONTCONF = REPO_ROOT / "assets" / "fontconfig" / "99-zh-cn-office-fonts.conf"
GITIGNORE = REPO_ROOT / ".gitignore"
DOCKERIGNORE = REPO_ROOT / ".dockerignore"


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
