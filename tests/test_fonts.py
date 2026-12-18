"""Word 公文字体补充的独立验收测试（T1 oracle）。

红线：本文件是实现方的验收标准，实现方不得修改、不得删减断言。
当前（实现前）应全红且失败原因明确；实现 T2–T5 后应全绿。

只使用标准库 + pytest；不联网、不启动容器、不依赖真实打印机。
"""

from __future__ import annotations

import hashlib
import os
import re
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
ASSETS = REPO_ROOT / "assets"
ASSETS_FONTS = ASSETS / "fonts"
FONTCONF = ASSETS / "fontconfig" / "99-zh-cn-office-fonts.conf"
BACKEND_DOCKERFILE = REPO_ROOT / "Dockerfile"
# 后端仓库已不再维护可独立启动的 docker-compose.yml；真实入口在工作区根聚合编排。
# 本文件是根聚合编排中 backend 服务的接入样例（只读），漂移检查见部署说明。
COMPOSE = REPO_ROOT / "docker-compose.yml.example"

# 前端仓库与本仓库同级；可用环境变量覆盖（绝对路径或相对当前目录）。
FRONTEND_ROOT = Path(
    os.environ.get(
        "PRINT_SERVER_FRONTEND_DIR",
        str(REPO_ROOT.parent / "print_server_vue"),
    )
)

# ---------------------------------------------------------------------------
# 契约数据：来自 docs/superpowers/specs/2026-12-10-打印字体补充-design.md 3.2
# 6 个 OTF + COPYING 的 SHA256（在 /tmp/fandol/fandol 计算，逐字节固定）。
# ---------------------------------------------------------------------------
EXPECTED_FONTS: dict[str, str] = {
    "COPYING": "853b586f0d520493390e571431afaf36a5fbb27dcfd239338a7ee9b0505cb004",
    "FandolFang-Regular.otf": "d838ad32ce2244d8144f408c37fe71065aba6fbbc80759a4d2aa2033948d5bc9",
    "FandolSong-Regular.otf": "a3820003227d4abe31fe28b493200d94a849ccfd078b50a019264f70353020b0",
    "FandolSong-Bold.otf": "ffa76a70e128947a4dd22151d5ee829b23e24ce3cb6fe8ad49891cd1c2d9e9b9",
    "FandolKai-Regular.otf": "ea7e7fb4f9b3ac694a68d43946e04d21deed6e8c29a7c2d3081e1a4138f2f827",
    "FandolHei-Regular.otf": "4afa97aa8751e0118617df88272b58d43691b5cffb7ea024c4580496e9f34d28",
    "FandolHei-Bold.otf": "42ca2de27b45e16a284768673b6205a5add9e17871ee0e7db9c0d03f061d96fd",
}

# 规格第 4 节完整映射表（29 个族名）；目标 family 必须精确匹配。
FAMILY_TARGETS: dict[str, str] = {
    # 仿宋系 → FandolFang
    "仿宋_GB2312": "FandolFang",
    "仿宋": "FandolFang",
    "方正仿宋_GBK": "FandolFang",
    "方正仿宋简体": "FandolFang",
    "华文仿宋": "FandolFang",
    "FangSong": "FandolFang",
    "FangSong_GB2312": "FandolFang",
    # 宋/小标宋系 → FandolSong
    "方正小标宋简体": "FandolSong",
    "小标宋": "FandolSong",
    "方正小标宋_GBK": "FandolSong",
    "宋体": "FandolSong",
    "SimSun": "FandolSong",
    "方正书宋_GBK": "FandolSong",
    "方正书宋简体": "FandolSong",
    "华文宋体": "FandolSong",
    # 楷体系 → FandolKai
    "楷体_GB2312": "FandolKai",
    "楷体": "FandolKai",
    "KaiTi": "FandolKai",
    "KaiTi_GB2312": "FandolKai",
    "方正楷体_GBK": "FandolKai",
    "华文楷体": "FandolKai",
    # 黑体系 → FandolHei
    "黑体": "FandolHei",
    "SimHei": "FandolHei",
    "华文黑体": "FandolHei",
    "方正黑体_GBK": "FandolHei",
    # 无衬线系 → Noto Sans CJK SC（镜像已装 fonts-noto-cjk）
    "微软雅黑": "Noto Sans CJK SC",
    "Microsoft YaHei": "Noto Sans CJK SC",
    "等线": "Noto Sans CJK SC",
    "DengXian": "Noto Sans CJK SC",
}


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# 1) Fandol 资产：6 个 OTF + COPYING + SHA256SUMS，逐文件哈希精确匹配
# ---------------------------------------------------------------------------
def test_fandol_asset_files_and_hashes() -> None:
    assert ASSETS_FONTS.is_dir(), (
        f"缺少字体目录 {ASSETS_FONTS}（T2 需内置 Fandol 0.4；"
        "见 spec 3.3 仓库落盘结构）"
    )

    actual_otfs = {p.name for p in ASSETS_FONTS.glob("*.otf")}
    expected_otfs = {name for name in EXPECTED_FONTS if name.endswith(".otf")}
    assert actual_otfs == expected_otfs, (
        f"{ASSETS_FONTS} 的 OTF 集合不符：期望 {sorted(expected_otfs)}，"
        f"实际 {sorted(actual_otfs)}（目录只允许这 6 个 OTF，授权字体另放）"
    )

    missing = sorted(name for name in EXPECTED_FONTS if not (ASSETS_FONTS / name).is_file())
    assert not missing, f"{ASSETS_FONTS} 缺少文件：{missing}"

    for name, expected in EXPECTED_FONTS.items():
        got = _sha256(ASSETS_FONTS / name)
        assert got == expected, (
            f"{name} SHA256 不符：期望 {expected}，实际 {got}。"
            "字体必须来自 Fandol 0.4 官方 zip 且逐字节一致（spec 3.2）"
        )

    sums = ASSETS_FONTS / "SHA256SUMS"
    assert sums.is_file(), f"缺少 {sums}（需记录 6 个 OTF 与 COPYING 的哈希）"

    entries: dict[str, str] = {}
    for raw in _read(sums).splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        match = re.match(r"^([0-9a-fA-F]{64})\s+\*?(.+)$", line)
        assert match, f"SHA256SUMS 行格式不合法（应为 '<sha256>  <文件名>'）：{raw!r}"
        digest, filename = match.group(1).lower(), Path(match.group(2).strip()).name
        entries[filename] = digest

    for name, expected in EXPECTED_FONTS.items():
        assert name in entries, f"SHA256SUMS 缺少 {name} 的记录"
        assert entries[name] == expected, (
            f"SHA256SUMS 中 {name} 的哈希错误：期望 {expected}，实际 {entries[name]}"
        )


# ---------------------------------------------------------------------------
# 2) fontconfig：XML 可解析；29 个族名每个都有真实映射且目标正确
# ---------------------------------------------------------------------------
def _collect_family_mappings(root: ET.Element) -> dict[str, set[str]]:
    """从 fontconfig XML 中提取 family → 目标 family 集合。

    支持两种官方写法：
    - <alias binding="strong"><family>A</family><prefer><family>B</family></prefer></alias>
    - <match target="pattern"><test name="family"><string>A</string></test>
        <edit name="family" ...><string>B</string></edit></match>
    只解析真实元素，XML 注释天然不参与，因此「只在注释里出现」必然失败。
    """
    mapping: dict[str, set[str]] = {}

    for alias in root.iter("alias"):
        source_el = alias.find("family")
        if source_el is None or not source_el.text or not source_el.text.strip():
            continue
        source = source_el.text.strip()
        for prefer in alias.findall("prefer"):
            for target_el in prefer.findall("family"):
                if target_el.text and target_el.text.strip():
                    mapping.setdefault(source, set()).add(target_el.text.strip())

    for match in root.iter("match"):
        # 只接受目标为 pattern 的规则；target="font" 不会修正字体匹配。
        if match.get("target") != "pattern":
            continue
        sources: list[str] = []
        for test in match.findall("test"):
            if test.get("name") != "family":
                continue
            for value in test.findall("string"):
                if value.text and value.text.strip():
                    sources.append(value.text.strip())
        targets: list[str] = []
        for edit in match.findall("edit"):
            if edit.get("name") != "family":
                continue
            for value in edit.findall("string"):
                if value.text and value.text.strip():
                    targets.append(value.text.strip())
        for source in sources:
            for target in targets:
                mapping.setdefault(source, set()).add(target)

    return mapping


def test_fontconfig_maps_all_office_families() -> None:
    assert FONTCONF.is_file(), (
        f"缺少 {FONTCONF}（T2 需安装 fontconfig 别名；"
        "文件名必须是 99-zh-cn-office-fonts.conf）"
    )
    try:
        tree = ET.parse(FONTCONF)
    except ET.ParseError as exc:  # noqa: PERF203 - 解析失败要给清晰信息
        pytest.fail(f"{FONTCONF} 不是合法 XML：{exc}")

    root = tree.getroot()
    assert root.tag == "fontconfig", f"{FONTCONF} 根元素应为 <fontconfig>，实际 <{root.tag}>"

    mapping = _collect_family_mappings(root)
    missing = sorted(family for family in FAMILY_TARGETS if family not in mapping)
    assert not missing, (
        "fontconfig 缺少以下族名的真实映射（不能只写在注释里）：\n  "
        + "\n  ".join(missing)
    )

    wrong: list[str] = []
    for family, expected_target in FAMILY_TARGETS.items():
        targets = mapping[family]
        if expected_target not in targets:
            wrong.append(f"{family}: 期望 {expected_target}，实际 {sorted(targets)}")
    assert not wrong, "fontconfig 映射目标错误：\n  " + "\n  ".join(wrong)

    dejavu = sorted(
        family
        for family in FAMILY_TARGETS
        if any(target.lower().startswith("dejavu") for target in mapping[family])
    )
    assert not dejavu, f"以下族名仍被映射到 DejaVu（必须换成 Fandol/Noto CJK）：{dejavu}"


# ---------------------------------------------------------------------------
# 3) backend Dockerfile：digest / fc-cache / 非 root / HEALTHCHECK / COPY 字体
# ---------------------------------------------------------------------------
def test_backend_dockerfile_fonts_and_hardening() -> None:
    assert BACKEND_DOCKERFILE.is_file(), f"缺少 {BACKEND_DOCKERFILE}"
    text = _read(BACKEND_DOCKERFILE)

    from_lines = [line for line in text.splitlines() if line.strip().upper().startswith("FROM")]
    assert from_lines, "Dockerfile 没有 FROM"
    assert any("@sha256:" in line for line in from_lines), (
        "backend Dockerfile 的 FROM 必须钉死 digest（python@sha256:...，spec 6.1）"
    )

    assert "fc-cache" in text, (
        "backend Dockerfile 缺少 fc-cache（安装字体后必须刷新 fontconfig 缓存）"
    )

    assert re.search(r"^\s*USER\s+app(?::app)?\s*$", text, re.MULTILINE), (
        "backend Dockerfile 缺少 `USER app`（非 root 运行，spec 6.1）"
    )
    assert re.search(r"(?:useradd|adduser)[^\n]*\b1000\b", text), (
        "backend Dockerfile 缺少 uid=1000 的建用户命令（useradd/adduser ... 1000）"
    )

    assert re.search(r"^\s*HEALTHCHECK\b", text, re.MULTILINE), (
        "backend Dockerfile 缺少 HEALTHCHECK（spec 6.1）"
    )
    assert "/api/health" in text, "HEALTHCHECK 必须检查 /api/health"

    assert re.search(r"COPY[^\n]*assets/fonts", text), (
        "backend Dockerfile 缺少 COPY assets/fonts ...（字体需进入镜像）"
    )
    assert re.search(r"COPY[^\n]*assets/fontconfig", text), (
        "backend Dockerfile 缺少 COPY assets/fontconfig ...（fontconfig 配置需进入镜像）"
    )
    assert "/usr/share/fonts/opentype/fandol" in text, (
        "字体必须安装到 /usr/share/fonts/opentype/fandol"
    )
    assert "/etc/fonts/conf.d" in text, "fontconfig 配置必须安装到 /etc/fonts/conf.d"


# ---------------------------------------------------------------------------
# 4) docker-compose：x-podman.in_pod:false / keep-id / 端口 / 保留现有约束
# ---------------------------------------------------------------------------
def _block(lines: list[str], key: str, indent: int) -> str | None:
    """按缩进截取 YAML 某个键下面的块（足够应付本仓库 compose 的简单结构）。"""
    pattern = re.compile(rf"^{' ' * indent}{re.escape(key)}:\s*(?:#.*)?$")
    start = None
    for index, line in enumerate(lines):
        if pattern.match(line):
            start = index
            break
    if start is None:
        return None
    body: list[str] = []
    for line in lines[start + 1 :]:
        if not line.strip() or line.lstrip().startswith("#"):
            body.append(line)
            continue
        current_indent = len(line) - len(line.lstrip())
        if current_indent <= indent:
            break
        body.append(line)
    return "\n".join(body)


def _strip_comments(text: str) -> str:
    return "\n".join(
        line for line in text.splitlines() if not line.lstrip().startswith("#")
    )


def test_compose_pod_topology_and_ports() -> None:
    assert COMPOSE.is_file(), f"缺少 {COMPOSE}"
    text = _read(COMPOSE)
    lines = text.splitlines()

    assert re.search(r"^name:\s*print_server\s*$", text, re.MULTILINE), (
        "compose 必须保留顶层 `name: print_server`（钉住项目名）"
    )

    xpod = _block(lines, "x-podman", 0)
    has_xpod = bool(xpod and re.search(r"in_pod:\s*false", _strip_comments(xpod)))
    has_inline = bool(
        re.search(r"^x-podman:\s*\{[^}]*in_pod:\s*false", text, re.MULTILINE)
    )
    assert has_xpod or has_inline, (
        "compose 缺少顶层 `x-podman: {in_pod: false}`（keep-id 与 pod 不能共存，spec 6.3）"
    )

    backend = _strip_comments(_block(lines, "backend", 2) or "")
    assert backend, "compose 缺少 services.backend 块"
    assert re.search(r"userns_mode:\s*keep-id", backend), (
        "backend 缺少 `userns_mode: keep-id`（非 root uid 1000 写 /data，spec 6.3）"
    )
    assert re.search(r'-\s*"?8089:8088"?', backend), (
        "backend 必须保留端口映射 8089:8088（frontend 经宿主机回连）"
    )

    frontend = _strip_comments(_block(lines, "frontend", 2) or "")
    assert frontend, "compose 缺少 services.frontend 块"
    assert re.search(r'-\s*"?8088:8080"?', frontend), (
        "frontend 端口必须是 8088:8080（nginx-unprivileged 听 8080，spec 6.2）"
    )
    assert re.search(r"network_mode:\s*pasta", frontend), (
        "frontend 必须保留 `network_mode: pasta`（保留客户端真实来源 IP）"
    )


# ---------------------------------------------------------------------------
# 5) frontend：nginx-unprivileged digest / USER 101 / HEALTHCHECK / 8080 / .dockerignore
# ---------------------------------------------------------------------------
def test_frontend_image_and_nginx_hardening() -> None:
    assert FRONTEND_ROOT.is_dir(), (
        f"找不到前端仓库 {FRONTEND_ROOT}（T4 需改 print_server_vue；"
        "可用 PRINT_SERVER_FRONTEND_DIR 指定路径）"
    )

    dockerfile = FRONTEND_ROOT / "Dockerfile"
    assert dockerfile.is_file(), f"缺少 {dockerfile}"
    text = _read(dockerfile)

    runtime_from = [
        line
        for line in text.splitlines()
        if line.strip().upper().startswith("FROM")
        and "nginx-unprivileged" in line
    ]
    assert runtime_from, (
        "frontend 运行阶段 FROM 必须换用 nginx-unprivileged（spec 6.2）"
    )
    assert all("@sha256:" in line for line in runtime_from), (
        "nginx-unprivileged 的 FROM 必须钉死 digest（@sha256:...）"
    )

    assert re.search(r"^\s*USER\s+101\s*$", text, re.MULTILINE), (
        "frontend Dockerfile 缺少 `USER 101`（nginx-unprivileged 的非 root uid）"
    )
    assert re.search(r"^\s*HEALTHCHECK\b", text, re.MULTILINE), (
        "frontend Dockerfile 缺少 HEALTHCHECK（spec 6.2）"
    )

    nginx_conf = FRONTEND_ROOT / "nginx.conf"
    assert nginx_conf.is_file(), f"缺少 {nginx_conf}"
    nginx_text = _read(nginx_conf)
    assert re.search(r"\blisten\s+8080\s*;", nginx_text), (
        "nginx.conf 必须 `listen 8080;`（非 root 不能监听 80）"
    )
    assert not re.search(r"\blisten\s+80\s*;", nginx_text), (
        "nginx.conf 仍保留 `listen 80;`（必须是 8080）"
    )

    dockerignore = FRONTEND_ROOT / ".dockerignore"
    assert dockerignore.is_file(), f"缺少 {dockerignore}"
    ignored = {line.strip() for line in _read(dockerignore).splitlines() if line.strip()}
    assert "node_modules" in ignored, ".dockerignore 必须包含 node_modules"
    assert ".env" in ignored or ".env*" in ignored, (
        ".dockerignore 必须包含 .env（防止配置/密钥进镜像）"
    )
    assert ".git" in ignored, ".dockerignore 必须包含 .git"
