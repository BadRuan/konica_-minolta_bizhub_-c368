"""HTTPS 部署契约（v1.16）：本地 CA 脚本、nginx TLS、compose 挂载与跳转。

只使用标准库 + pytest；证书脚本测试仅依赖本机 openssl/bash，不联网、不启动容器。
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
FRONTEND_ROOT = Path(
    os.environ.get(
        "PRINT_SERVER_FRONTEND_DIR",
        str(REPO_ROOT.parent / "print_server_vue"),
    )
)
CERT_SCRIPT = REPO_ROOT / "scripts" / "gen-lan-cert.sh"
COMPOSE_EXAMPLE = REPO_ROOT / "docker-compose.yml.example"
DEPLOY_DOC = REPO_ROOT / "docs" / "superpowers" / "部署说明.md"


def _read(path: Path) -> str:
    assert path.is_file(), f"缺少 {path}"
    return path.read_text(encoding="utf-8")


def _strip_comments(text: str) -> str:
    return "\n".join(
        line for line in text.splitlines() if not line.lstrip().startswith("#")
    )


def _server_blocks(nginx_conf: str) -> list[str]:
    """按顶层（可有缩进）server { 块切分 nginx.conf；返回 [HTTP块, HTTPS块]。"""
    parts = re.split(r"(?m)^\s*server\s*\{", _strip_comments(nginx_conf))
    return parts[1:]


def test_nginx_terminates_tls_and_redirects_http() -> None:
    nginx = _read(FRONTEND_ROOT / "nginx.conf")
    code = _strip_comments(nginx)
    blocks = _server_blocks(nginx)
    assert len(blocks) == 2, "nginx.conf 应只有 HTTP/HTTPS 两个 server 块"
    http_block, https_block = blocks

    # HTTP 入口必须保留 8080（非 root），并提供健康检查、根证书下载、307 跳转
    assert re.search(r"\blisten\s+8080\s*;", http_block), "HTTP 入口必须 listen 8080;"
    assert not re.search(r"\blisten\s+80\s*;", code), "非 root 不能监听 80"
    assert re.search(
        r"return\s+307\s+https://\$host:8443\$request_uri\s*;", http_block
    ), "HTTP 入口必须 307 跳转到 https://$host:8443（保留 POST 方法与请求体，且不永久缓存）"
    assert "proxy_pass" not in http_block, "HTTP 入口不得直接反代业务接口（应由 307 跳 HTTPS）"
    assert "location /api/" not in http_block

    # meta snippet：/healthz 与 /ca.crt（两个 server 都必须 include，避免 HTTPS 回落 SPA 假 200）
    assert re.search(
        r"include\s+/etc/nginx/snippets/print-server-meta\.inc\s*;", http_block
    ), "HTTP 入口必须 include print-server-meta.inc"
    assert re.search(
        r"include\s+/etc/nginx/snippets/print-server-meta\.inc\s*;", https_block
    ), "HTTPS 入口必须 include print-server-meta.inc"
    meta = _strip_comments(_read(FRONTEND_ROOT / "nginx-meta.inc"))
    assert re.search(r"location\s*=\s*/healthz", meta), "meta snippet 缺少 /healthz"
    assert re.search(r"location\s*=\s*/ca\.crt", meta), "meta snippet 缺少 /ca.crt"
    assert re.search(r"root\s+/etc/nginx/certs\s*;", meta), "ca.crt 应来自只读证书目录"
    assert "server.key" not in meta, "meta snippet 只应暴露 ca.crt，不能引用 server.key"

    # HTTPS 入口：8443 + TLS 1.2/1.3 + 证书路径挂载 + HTTP/2 + 上传/超时约束
    assert re.search(r"\blisten\s+8443\s+ssl\s*;", https_block), "HTTPS 入口必须 listen 8443 ssl"
    assert re.search(r"^\s*http2\s+on\s*;", https_block, re.MULTILINE), "HTTPS 应启用 HTTP/2"
    assert re.search(
        r"ssl_certificate\s+/etc/nginx/certs/server\.crt\s*;", https_block
    ), "ssl_certificate 必须指向挂载目录"
    assert re.search(
        r"ssl_certificate_key\s+/etc/nginx/certs/server\.key\s*;", https_block
    ), "ssl_certificate_key 必须指向挂载目录"
    assert re.search(r"ssl_protocols\s+TLSv1\.2\s+TLSv1\.3\s*;", https_block), (
        "仅允许 TLS 1.2/1.3"
    )
    assert "strict-transport-security" not in code.lower(), (
        "局域网自签证书不应启用 HSTS（证书更换时避免浏览器无法继续访问）"
    )
    assert re.search(r"client_max_body_size\s+110m\s*;", https_block), (
        "HTTPS 入口必须保留 110m 上传上限"
    )
    assert re.search(r"proxy_read_timeout\s+300s\s*;", https_block), (
        "HTTPS 入口必须保留 300s 反代读超时（大文件转换）"
    )

    # 代理头保留来源 IP 与协议；上游尾斜杠重定向改写为相对 Location
    assert re.search(r"proxy_set_header\s+X-Real-IP\s+\$remote_addr\s*;", https_block)
    assert re.search(r"proxy_set_header\s+X-Forwarded-Proto\s+\$scheme\s*;", https_block)
    assert re.search(
        r"proxy_redirect\s+http://host\.containers\.internal:8089/\s+/;", https_block
    ), "必须改写上游尾斜杠重定向，避免泄漏内部主机与 http 协议"

    # 协议无关的业务 location 抽到 snippet，HTTPS server 必须 include 它
    assert re.search(
        r"include\s+/etc/nginx/snippets/print-server-locations\.inc\s*;", https_block
    ), "HTTPS server 必须 include 公共 locations snippet"
    snippet = _strip_comments(_read(FRONTEND_ROOT / "nginx-locations.inc"))
    assert re.search(r"location\s+/assets/", snippet), "snippet 缺少静态资源缓存"
    assert re.search(r"location\s*~\*\s*\\\.mjs\$", snippet), "snippet 缺少 .mjs MIME 补丁"
    assert re.search(
        r"location\s+/api/\s*\{[^}]*proxy_pass\s+http://host\.containers\.internal:8089\s*;",
        snippet,
        re.DOTALL,
    ), "snippet 的 /api/ 必须反代 host.containers.internal:8089"
    for expected in ("/docs", "/redoc", "/openapi.json"):
        assert expected in snippet, f"nginx-locations.inc 缺少 {expected}"


def test_frontend_dockerfile_healthcheck_and_snippets() -> None:
    dockerfile = _read(FRONTEND_ROOT / "Dockerfile")
    assert "nginx-locations.inc /etc/nginx/snippets/print-server-locations.inc" in dockerfile, (
        "Dockerfile 必须把 locations snippet 装入镜像"
    )
    assert "nginx-meta.inc /etc/nginx/snippets/print-server-meta.inc" in dockerfile, (
        "Dockerfile 必须把 meta snippet 装入镜像"
    )
    assert re.search(
        r"wget\s+-q\s+-O\s+/dev/null\s+http://127\.0\.0\.1:8080/healthz", dockerfile
    ), "HEALTHCHECK 必须请求 /healthz（不要跟随 307 或校验证书）"
    assert re.search(r"^\s*USER\s+101\s*$", dockerfile, re.MULTILINE)


def test_compose_example_mounts_certs_and_exposes_https() -> None:
    text = _read(COMPOSE_EXAMPLE)
    frontend = text.split("  frontend:", 1)[1]
    frontend_code = _strip_comments(frontend)
    assert re.search(r'-\s*"?8088:8080"?', frontend_code), "保留 8088:8080（跳转入口）"
    assert re.search(r'-\s*"?8443:8443"?', frontend_code), "必须发布 8443:8443（HTTPS 主入口）"
    assert re.search(
        r"\$\{PRINT_SERVER_CERTS:-\./certs\}:/etc/nginx/certs:ro", frontend_code
    ), "frontend 必须只读挂载证书目录到 /etc/nginx/certs"
    assert "certs-ca" not in frontend_code, "CA 私钥目录绝不能挂载进容器"
    assert re.search(r"^\s*healthcheck:", frontend_code, re.MULTILINE), (
        "frontend 需要 compose 层 healthcheck（OCI 构建会丢弃镜像 HEALTHCHECK）"
    )
    assert "/healthz" in frontend_code, "frontend healthcheck 必须请求 /healthz"


def test_cert_script_contract() -> None:
    script = _read(CERT_SCRIPT)
    assert os.access(CERT_SCRIPT, os.X_OK), "gen-lan-cert.sh 必须可执行"
    assert "openssl" in script
    assert "--force-ca" in script
    assert "certs-ca" in script, "CA 私钥应与服务器证书分目录保存"
    assert "chmod 600" in script, "CA 私钥必须 0600"
    if shutil.which("bash"):
        sync = subprocess.run(
            ["bash", "-n", str(CERT_SCRIPT)], capture_output=True, text=True
        )
        assert sync.returncode == 0, f"脚本语法错误：{sync.stderr}"


@pytest.mark.skipif(not shutil.which("openssl"), reason="本机无 openssl")
def test_cert_script_generates_verifiable_cert_and_reuses_ca(tmp_path: Path) -> None:
    out_dir = tmp_path / "certs"
    ca_dir = tmp_path / "certs-ca"
    cmd = [
        "bash",
        str(CERT_SCRIPT),
        "--out-dir",
        str(out_dir),
        "--ca-dir",
        str(ca_dir),
        "--ip",
        "192.168.10.11",
        "--dns",
        "print.local",
    ]
    run = subprocess.run(cmd, capture_output=True, text=True)
    assert run.returncode == 0, run.stderr

    for name in ("server.crt", "server.key", "ca.crt"):
        assert (out_dir / name).is_file(), f"缺少 {name}"
    assert (ca_dir / "ca.key").is_file()
    # 容器内 nginx 以 uid 101 运行：服务器证书/私钥须 world-readable；CA 私钥仅宿主可读
    assert (out_dir / "server.key").stat().st_mode & 0o777 == 0o644
    assert (ca_dir / "ca.key").stat().st_mode & 0o777 == 0o600
    assert not (out_dir / "ca.key").exists(), "CA 私钥不得出现在挂载目录"

    # 证书链自检与 SAN 断言
    verify = subprocess.run(
        ["openssl", "verify", "-CAfile", str(out_dir / "ca.crt"), str(out_dir / "server.crt")],
        capture_output=True,
        text=True,
    )
    assert verify.returncode == 0, verify.stderr
    san = subprocess.run(
        ["openssl", "x509", "-in", str(out_dir / "server.crt"), "-noout", "-ext", "subjectAltName"],
        capture_output=True,
        text=True,
    ).stdout
    assert "IP Address:127.0.0.1" in san
    assert "IP Address:192.168.10.11" in san
    assert "DNS:localhost" in san
    assert "DNS:print.local" in san
    assert "DNS:debian" in san or "DNS:" in san  # 至少含自动主机名/显式域名

    def fingerprint(ca: Path) -> str:
        return subprocess.run(
            ["openssl", "x509", "-in", str(ca), "-noout", "-fingerprint", "-sha256"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout

    def serial(cert: Path) -> str:
        return subprocess.run(
            ["openssl", "x509", "-in", str(cert), "-noout", "-serial"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout

    ca_fp_before = fingerprint(out_dir / "ca.crt")
    serial_before = serial(out_dir / "server.crt")

    # 再次运行：复用 CA（客户端无需重装），叶证书重新签发（序列号变化）
    run2 = subprocess.run(cmd, capture_output=True, text=True)
    assert run2.returncode == 0, run2.stderr
    assert fingerprint(out_dir / "ca.crt") == ca_fp_before, "默认必须复用已有根 CA"
    assert serial(out_dir / "server.crt") != serial_before, "应重新签发叶证书"

    # --force-ca：重建根 CA（指纹变化）
    run3 = subprocess.run([*cmd, "--force-ca"], capture_output=True, text=True)
    assert run3.returncode == 0, run3.stderr
    assert fingerprint(out_dir / "ca.crt") != ca_fp_before, "--force-ca 应重建 CA"


@pytest.mark.skipif(not shutil.which("openssl"), reason="本机无 openssl")
def test_cert_script_rejects_overlapping_dirs_and_keeps_old_cert_on_bad_ca(
    tmp_path: Path,
) -> None:
    # 1) out-dir 与 ca-dir 相同：拒绝（CA 私钥不能进入容器挂载目录）
    same = tmp_path / "same"
    run = subprocess.run(
        ["bash", str(CERT_SCRIPT), "--out-dir", str(same), "--ca-dir", str(same)],
        capture_output=True,
        text=True,
    )
    assert run.returncode != 0
    assert "不能是同一目录" in run.stderr

    # 2) out-dir 嵌套在 ca-dir 内：拒绝
    nest_root = tmp_path / "nest"
    run = subprocess.run(
        [
            "bash",
            str(CERT_SCRIPT),
            "--out-dir",
            str(nest_root / "ca" / "certs"),
            "--ca-dir",
            str(nest_root / "ca"),
        ],
        capture_output=True,
        text=True,
    )
    assert run.returncode != 0
    assert "不能位于" in run.stderr

    # 3) 已有 CA 的 key/cert 错配：在覆盖旧证书前失败，旧 server.crt 保持不变
    out_dir = tmp_path / "certs"
    ca_dir = tmp_path / "certs-ca"
    ok = subprocess.run(
        ["bash", str(CERT_SCRIPT), "--out-dir", str(out_dir), "--ca-dir", str(ca_dir)],
        capture_output=True,
        text=True,
    )
    assert ok.returncode == 0, ok.stderr
    old_cert = (out_dir / "server.crt").read_bytes()
    # 破坏 ca.key 使其与 ca.crt 不匹配（用另一把新密钥覆盖）
    bad_key = subprocess.run(
        ["openssl", "genrsa", "2048"], capture_output=True, text=True, check=True
    ).stdout
    (ca_dir / "ca.key").write_text(bad_key)
    bad = subprocess.run(
        ["bash", str(CERT_SCRIPT), "--out-dir", str(out_dir), "--ca-dir", str(ca_dir)],
        capture_output=True,
        text=True,
    )
    assert bad.returncode != 0
    assert "不匹配" in bad.stderr
    assert (out_dir / "server.crt").read_bytes() == old_cert, "校验失败时不得覆盖旧证书"


def test_deploy_doc_documents_https() -> None:
    doc = _read(DEPLOY_DOC)
    for expected in (
        "gen-lan-cert.sh",
        "8443",
        "ca.crt",
        "/healthz",
        "PRINT_SERVER_CERTS",
        "307",
        "8089",
    ):
        assert expected in doc, f"部署说明缺少 HTTPS 关键内容：{expected}"
    assert "对外入口只有 8088" not in doc
