#!/usr/bin/env bash
# 拉取 pdf.js（pdfjs-dist）到 static/vendor/pdfjs/；该目录已被 .gitignore 忽略。
# 用法：scripts/fetch_pdfjs.sh
set -euo pipefail

cd "$(dirname "$0")/.."
VERSION="3.11.174"
DEST="static/vendor/pdfjs"
BASE="https://cdn.jsdelivr.net/npm/pdfjs-dist@${VERSION}/build"

mkdir -p "$DEST"
curl -fsSL "$BASE/pdf.min.js" -o "$DEST/pdf.min.js"
curl -fsSL "$BASE/pdf.worker.min.js" -o "$DEST/pdf.worker.min.js"
echo "pdf.js ${VERSION} 已就绪 → ${DEST}"
