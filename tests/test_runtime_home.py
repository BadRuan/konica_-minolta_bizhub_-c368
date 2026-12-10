"""回归：app 用户的 HOME 必须可写，否则 LibreOffice 无头转换无法启动。

线上故障：/home/app 由 root 拥有，app 无法创建 ~/.cache/dconf 与
~/.config/libreoffice，soffice 报 "User installation could not be completed"。
"""

import re
from pathlib import Path

DOCKERFILE = Path(__file__).resolve().parents[1] / "Dockerfile"


def test_app_home_is_created_and_owned_by_app() -> None:
    text = DOCKERFILE.read_text(encoding="utf-8")

    assert "mkdir -p /home/app/.cache /home/app/.config" in text, (
        "Dockerfile 必须预创建 app 的缓存/配置目录，避免 LibreOffice 首次启动时无权限创建"
    )
    assert re.search(
        r"chown\s+-R\s+app:app\s+/app\s+/home/app", text
    ), "Dockerfile 必须显式把 /home/app 交给 app 用户；useradd --create-home 在部分基础镜像下不会 chown"


def test_runtime_uid_is_app() -> None:
    text = DOCKERFILE.read_text(encoding="utf-8")
    assert "USER app" in text
    assert "--uid 1000" in text
