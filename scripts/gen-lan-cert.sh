#!/usr/bin/env bash
# 生成局域网打印服务 HTTPS 证书：本地自建 CA + 服务器叶证书（纯 OpenSSL，无外网依赖）。
#
# 产物（默认工作区根目录，与根 docker-compose.yml 的 ./certs 挂载对应）：
#   certs/server.crt  服务器证书（含服务器 IP/主机名 SAN）
#   certs/server.key  服务器私钥（0644：供容器内非 root nginx uid 101 只读）
#   certs/ca.crt      根 CA 证书的副本（供客户端下载/安装，公开信息）
#   certs-ca/ca.key   CA 私钥（0600，只留在宿主机；绝不挂载进容器）
#   certs-ca/ca.crt   根 CA 证书原件
#
# 用法（在工作区根目录执行）：
#   bash KONICA_MINOLTA_bizhub_C368/scripts/gen-lan-cert.sh
#   bash KONICA_MINOLTA_bizhub_C368/scripts/gen-lan-cert.sh --ip 192.168.10.11 --dns print.local
#   bash KONICA_MINOLTA_bizhub_C368/scripts/gen-lan-cert.sh --out-dir /path/to/certs
#
# 幂等性：默认复用已有 CA（客户端只需安装一次根证书）；每次运行重新签发叶证书。
# 只有显式传 --force-ca 才会重建 CA（所有客户端必须重新安装根证书）。
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
WORKSPACE_DIR="$(cd -- "$SCRIPT_DIR/../.." && pwd)"

OUT_DIR="$WORKSPACE_DIR/certs"
CA_DIR="$WORKSPACE_DIR/certs-ca"
LEAF_DAYS=825
CA_DAYS=3650
FORCE_CA=0
EXTRA_IPS=()
EXTRA_DNS=()

usage() {
    cat <<'EOF'
生成局域网打印服务 HTTPS 证书（本地 CA + 服务器证书）

选项：
  --ip <IP>            追加服务器证书 SAN IP（可重复；默认自动包含本机非回环 IPv4 与 127.0.0.1）
  --dns <NAME>         追加服务器证书 SAN 域名（可重复；默认包含 localhost 与本机主机名）
  --out-dir <DIR>      服务器证书输出目录（默认 <工作区根>/certs）
  --ca-dir <DIR>       CA 存放目录（默认 <工作区根>/certs-ca，仅宿主机保留）
  --leaf-days <N>      服务器证书有效期天数（默认 825）
  --ca-days <N>        根 CA 有效期天数（默认 3650）
  --force-ca           重建根 CA（已有客户端需重新安装根证书）
  -h, --help           显示本帮助
EOF
}

die() {
    echo "错误：$*" >&2
    exit 1
}

is_ipv4() {
    [[ "$1" =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}$ ]] || return 1
    local IFS=.
    local -a octets=($1)
    local octet
    for octet in "${octets[@]}"; do
        # 拒绝前导零（如 010）：避免八进制歧义，openssl/客户端也不会这样规范化
        [[ "$octet" == "0" || ! "$octet" =~ ^0 ]] || return 1
        ((10#$octet <= 255)) || return 1
    done
}

is_ipv6() {
    # 基础格式检查：必须含冒号且只含十六进制/冒号/点；更细的合法性由 openssl 报错兜底
    [[ "$1" == *:* && "$1" =~ ^[0-9A-Fa-f:.]+$ ]]
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --ip)
            [[ $# -ge 2 ]] || die "--ip 需要参数"
            EXTRA_IPS+=("$2")
            shift 2
            ;;
        --dns)
            [[ $# -ge 2 ]] || die "--dns 需要参数"
            EXTRA_DNS+=("$2")
            shift 2
            ;;
        --out-dir)
            [[ $# -ge 2 ]] || die "--out-dir 需要参数"
            OUT_DIR="$2"
            shift 2
            ;;
        --ca-dir)
            [[ $# -ge 2 ]] || die "--ca-dir 需要参数"
            CA_DIR="$2"
            shift 2
            ;;
        --leaf-days)
            [[ $# -ge 2 ]] || die "--leaf-days 需要参数"
            LEAF_DAYS="$2"
            shift 2
            ;;
        --ca-days)
            [[ $# -ge 2 ]] || die "--ca-days 需要参数"
            CA_DAYS="$2"
            shift 2
            ;;
        --force-ca)
            FORCE_CA=1
            shift
            ;;
        -h|--help)
            usage
            exit 0
            ;;
        *)
            die "未知参数：$1（--help 查看用法）"
            ;;
    esac
done

[[ "$LEAF_DAYS" =~ ^[0-9]+$ && "$LEAF_DAYS" -gt 0 ]] || die "--leaf-days 必须是正整数"
[[ "$CA_DAYS" =~ ^[0-9]+$ && "$CA_DAYS" -gt 0 ]] || die "--ca-days 必须是正整数"
command -v openssl >/dev/null 2>&1 || die "未找到 openssl，请先安装 OpenSSL 1.1.1+"

# ---- 组装 SAN：回环 + 主机名 + 本机 LAN IP + 额外参数 ----
declare -a ip_list=("127.0.0.1")
declare -a dns_list=("localhost")

add_ip() {
    local ip="$1"
    [[ -n "$ip" ]] || return 0
    if ! is_ipv4 "$ip" && ! is_ipv6 "$ip"; then
        die "不是合法 IP：$ip"
    fi
    local existing
    for existing in "${ip_list[@]}"; do
        [[ "$existing" == "$ip" ]] && return 0
    done
    ip_list+=("$ip")
}

_append_dns() {
    local name="$1"
    local existing
    for existing in "${dns_list[@]}"; do
        [[ "$existing" == "$name" ]] && return 0
    done
    dns_list+=("$name")
}

add_dns() {
    local name="$1"
    [[ -n "$name" ]] || return 0
    [[ "$name" =~ ^[A-Za-z0-9._-]+$ ]] || die "不是合法域名：$name"
    _append_dns "$name"
}

# 自动采集的主机名异常时只警告跳过，不应让整次证书生成失败
add_dns_auto() {
    local name="$1"
    [[ -n "$name" ]] || return 0
    if [[ ! "$name" =~ ^[A-Za-z0-9._-]+$ ]]; then
        echo "警告：忽略不合法的主机名 SAN：$name" >&2
        return 0
    fi
    _append_dns "$name"
}

# 自动收集本机非回环 IPv4（hostname -I 可能为空/不存在，失败不致命）
if command -v hostname >/dev/null 2>&1; then
    for ip in $(hostname -I 2>/dev/null || true); do
        [[ "$ip" == *.* ]] || continue  # 这里只自动收集 IPv4；IPv6 请用 --ip 显式传入
        [[ "$ip" == 127.* ]] && continue
        is_ipv4 "$ip" && add_ip "$ip"
    done
fi
# 优先路由源地址（若与 hostname -I 重复会自动去重）
if command -v ip >/dev/null 2>&1; then
    route_ip="$(ip -4 route get 1.1.1.1 2>/dev/null | awk '{for (i = 1; i <= NF; i++) if ($i == "src") { print $(i + 1); exit }}' || true)"
    [[ -n "$route_ip" ]] && is_ipv4 "$route_ip" && add_ip "$route_ip"
fi
for name in "${EXTRA_IPS[@]}"; do
    add_ip "$name"
done

if command -v hostname >/dev/null 2>&1; then
    add_dns_auto "$(hostname -s 2>/dev/null || true)"
    add_dns_auto "$(hostname -f 2>/dev/null || true)"
fi
for name in "${EXTRA_DNS[@]}"; do
    add_dns "$name"
done

san_entries=()
for ip in "${ip_list[@]}"; do
    san_entries+=("IP:$ip")
done
for name in "${dns_list[@]}"; do
    san_entries+=("DNS:$name")
done
SAN_LIST="$(
    IFS=,
    printf '%s' "${san_entries[*]}"
)"

# ---- 目录、安全边界与临时文件 ----
out_existed=0
[[ -d "$OUT_DIR" ]] && out_existed=1
ca_existed=0
[[ -d "$CA_DIR" ]] && ca_existed=1
mkdir -p "$OUT_DIR" "$CA_DIR"
OUT_DIR="$(cd -- "$OUT_DIR" && pwd -P)"
CA_DIR="$(cd -- "$CA_DIR" && pwd -P)"

# CA 私钥目录绝不能与挂载进容器的证书目录相同或互相包含
[[ "$OUT_DIR" != "$CA_DIR" ]] \
    || die "--out-dir 与 --ca-dir 不能是同一目录（CA 私钥不能进入挂载目录）"
[[ "$OUT_DIR" != "$CA_DIR"/* ]] \
    || die "--out-dir 不能位于 --ca-dir 内（CA 私钥目录不可被容器挂载）"
[[ "$CA_DIR" != "$OUT_DIR"/* ]] \
    || die "--ca-dir 不能位于 --out-dir 内（CA 私钥不能进入挂载目录）"

# 仅对自己新建的目录设权限；已有目录不放宽/不收紧，异常时给出提示
if [[ "$out_existed" == "0" ]]; then
    chmod 755 "$OUT_DIR"
else
    mode="$(stat -c '%a' "$OUT_DIR" 2>/dev/null || echo 755)"
    if (( (8#$mode & 0005) != 0005 )); then
        echo "警告：$OUT_DIR 对其他用户缺少读/进入权限，容器内 nginx(uid 101) 可能无法读取证书" >&2
    fi
fi
if [[ "$ca_existed" == "0" ]]; then
    chmod 700 "$CA_DIR"
else
    mode="$(stat -c '%a' "$CA_DIR" 2>/dev/null || echo 700)"
    if (( (8#$mode & 0077) != 0 )); then
        echo "警告：$CA_DIR 权限为 $mode，建议 chmod 700（仅宿主机用户可读）" >&2
    fi
fi

TMP_FILES=()
LOG_FILE="$OUT_DIR/openssl.log.tmp"
cleanup() {
    local f
    for f in "${TMP_FILES[@]:-}"; do
        [[ -n "$f" ]] && rm -f -- "$f"
    done
    rm -f -- "$OUT_DIR/openssl-san.cnf.tmp" "$OUT_DIR/server.csr.tmp" "$LOG_FILE"
}
trap cleanup EXIT

# 任何 openssl 失败都保留 stderr 并明确报错，避免 set -e 静默退出
run_openssl() {
    if ! openssl "$@" >"$LOG_FILE" 2>&1; then
        cat "$LOG_FILE" >&2
        die "openssl 执行失败：$*"
    fi
}

# CA 文件成对存在检查：缺一个就报错，避免悄悄重建已信任的 CA
if [[ -e "$CA_DIR/ca.key" && ! -e "$CA_DIR/ca.crt" ]] || [[ ! -e "$CA_DIR/ca.key" && -e "$CA_DIR/ca.crt" ]]; then
    die "$CA_DIR 下 ca.key 与 ca.crt 不成对；确认后可用 --force-ca 重建"
fi
# 已有 CA 的 key/cert 匹配检查：错配时在覆盖任何文件前拒绝
if [[ -e "$CA_DIR/ca.key" && -e "$CA_DIR/ca.crt" ]]; then
    ca_cert_pub="$(openssl x509 -in "$CA_DIR/ca.crt" -noout -pubkey 2>/dev/null || true)"
    ca_key_pub="$(openssl pkey -in "$CA_DIR/ca.key" -pubout 2>/dev/null || true)"
    [[ -n "$ca_cert_pub" && "$ca_cert_pub" == "$ca_key_pub" ]] \
        || die "$CA_DIR 下 ca.key 与 ca.crt 不匹配；确认后可用 --force-ca 重建"
fi

# ---- 根 CA ----
if [[ "$FORCE_CA" == "1" || ! -e "$CA_DIR/ca.key" ]]; then
    echo "生成新的根 CA ..."
    TMP_FILES+=("$CA_DIR/ca.key.tmp" "$CA_DIR/ca.crt.tmp")
    run_openssl genrsa -out "$CA_DIR/ca.key.tmp" 3072
    chmod 600 "$CA_DIR/ca.key.tmp"
    run_openssl req -x509 -new -key "$CA_DIR/ca.key.tmp" -sha256 -days "$CA_DAYS" \
        -out "$CA_DIR/ca.crt.tmp" \
        -subj "/CN=Print Server LAN CA/O=Print Server" \
        -addext "basicConstraints=critical,CA:TRUE,pathlen:0" \
        -addext "keyUsage=critical,keyCertSign,cRLSign" \
        -addext "subjectKeyIdentifier=hash"
    mv "$CA_DIR/ca.key.tmp" "$CA_DIR/ca.key"
    mv "$CA_DIR/ca.crt.tmp" "$CA_DIR/ca.crt"
    chmod 644 "$CA_DIR/ca.crt"
    # 新 CA 下旧叶证书已失效，清掉旧序列号避免混淆
    rm -f -- "$CA_DIR/ca.srl"
else
    echo "复用已有根 CA：$CA_DIR/ca.crt（客户端无需重新安装）"
fi

# ---- 服务器叶证书 ----
TMP_FILES+=(
    "$OUT_DIR/server.key.tmp"
    "$OUT_DIR/server.csr.tmp"
    "$OUT_DIR/server.crt.tmp"
    "$OUT_DIR/ca.crt.tmp"
    "$OUT_DIR/openssl-san.cnf.tmp"
)
run_openssl genrsa -out "$OUT_DIR/server.key.tmp" 2048
run_openssl req -new -key "$OUT_DIR/server.key.tmp" -sha256 \
    -out "$OUT_DIR/server.csr.tmp" -subj "/CN=print-server"
cat >"$OUT_DIR/openssl-san.cnf.tmp" <<EOF
basicConstraints=critical,CA:FALSE
keyUsage=critical,digitalSignature,keyEncipherment
extendedKeyUsage=serverAuth
subjectAltName=$SAN_LIST
subjectKeyIdentifier=hash
authorityKeyIdentifier=keyid,issuer
EOF
run_openssl x509 -req -in "$OUT_DIR/server.csr.tmp" -sha256 \
    -CA "$CA_DIR/ca.crt" -CAkey "$CA_DIR/ca.key" \
    -CAserial "$CA_DIR/ca.srl" -CAcreateserial \
    -out "$OUT_DIR/server.crt.tmp" -days "$LEAF_DAYS" \
    -extfile "$OUT_DIR/openssl-san.cnf.tmp"

# 自检（对临时文件，失败时旧证书保持原样不被覆盖）
run_openssl verify -CAfile "$CA_DIR/ca.crt" "$OUT_DIR/server.crt.tmp"
leaf_pub="$(openssl x509 -in "$OUT_DIR/server.crt.tmp" -noout -pubkey 2>/dev/null || true)"
leaf_key_pub="$(openssl pkey -in "$OUT_DIR/server.key.tmp" -pubout 2>/dev/null || true)"
[[ -n "$leaf_pub" && "$leaf_pub" == "$leaf_key_pub" ]] \
    || die "服务器证书与私钥不匹配，未覆盖旧证书"

chmod 644 "$OUT_DIR/server.key.tmp" "$OUT_DIR/server.crt.tmp"
cp -- "$CA_DIR/ca.crt" "$OUT_DIR/ca.crt.tmp"
chmod 644 "$OUT_DIR/ca.crt.tmp"

mv "$OUT_DIR/server.key.tmp" "$OUT_DIR/server.key"
mv "$OUT_DIR/server.crt.tmp" "$OUT_DIR/server.crt"
mv "$OUT_DIR/ca.crt.tmp" "$OUT_DIR/ca.crt"

fingerprint="$(openssl x509 -in "$CA_DIR/ca.crt" -noout -fingerprint -sha256 2>/dev/null | cut -d= -f2 || true)"
[[ -n "$fingerprint" ]] || die "读取根 CA SHA-256 指纹失败"

cat <<EOF
证书已生成：
  服务器证书：$OUT_DIR/server.crt（有效期 ${LEAF_DAYS} 天）
  服务器私钥：$OUT_DIR/server.key（0644，供容器内 nginx uid 101 读取）
  根 CA 证书：$OUT_DIR/ca.crt（部署后也可经 http://<服务器IP>:8088/ca.crt 下载）
  CA 私钥：   $CA_DIR/ca.key（0600，仅留宿主机；请单独备份，切勿挂载或外传）
  SAN：        $SAN_LIST
  根 CA SHA-256 指纹：$fingerprint

后续：把 ca.crt 安装到各客户端的「受信任的根证书颁发机构」；证书目录已由
docker-compose.yml 只读挂载到 frontend 容器 /etc/nginx/certs。
部署与客户端信任步骤见 KONICA_MINOLTA_bizhub_C368/docs/superpowers/部署说明.md
EOF
