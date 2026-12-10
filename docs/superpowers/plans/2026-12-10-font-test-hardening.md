# 公文原版字体测试加固计划

- 日期：2026-12-10
- 状态：设计完成，未改动任何测试 / 配置 / 镜像 / 字体文件
- 范围：`KONICA_MINOLTA_bizhub_C368`（下文简称「仓库」）
- 目标：把「原版公文字体优先」从**静态字符串契约**升级为**逐字族真实 DOCX→PDF 落字验证 + 独立变异验证**，并修掉已被证实的 6 个字体文件在镜像内不可读的真实缺陷。

---

## 0. 结论摘要（先看这一节）

1. `公文字体/` 下 17 个字体与 `assets/fonts-licensed/` 对应文件**逐字节一致**（17/17 SHA256 相同，见 §1 表）。
2. 但 `assets/fonts-licensed/` 内 `msyh.ttc`、`msyhbd.ttc`、`msyhl.ttc`、`simhei.ttf`、`simkai.ttf`、`simsun.ttc` 这 6 个文件权限为 **0400**；`Dockerfile` 第 26 行以 root 执行 `COPY`，镜像内这 6 个文件变成 **root:root 0400**，而运行用户是 `app(uid=1000)`，**打不开字形文件**。
3. `t4-synthetic.docx` 的 `w:rFonts` 属性完整（ascii/hAnsi/eastAsia/cs 四项齐全），**DOCX 不是根因**；`99-zh-cn-office-fonts.conf` 的别名链也正确，**配置不是根因**。根因是**字体文件在镜像内不可读**，LibreOffice 静默丢弃这些 run。注意：`t4-synthetic.docx` 的产物 PDF 实为 1 页、4 字体、64 字符（FZXBSJW/FangSong_GB2312/KaiTi_GB2312/FandolSong），并非全空；「6795 字节、`/Font` 为空、文本为空」是单字族宋体探针的产物，用来隔离 0400 缺陷，不要把两者混为一谈。
4. 现有测试全部是静态检查（读文本、正则、SHA256），**从不转换文档**，因此完全没有发现该缺陷（见 §2）。
5. 本计划给出 17 行矩阵（source family → 原版 family → 期望 PDF BaseFont）、兜底/跳过策略、精确测试文件与命令、TDD 红绿步骤、变异验证与风险（见 §4–§7）。

---

## 1. 字体来源盘点（SHA256 对照）

对比对象：`公文字体/`（源，17 个文件） vs `assets/fonts-licensed/`（镜像源，19 个条目 = 17 字体 + `.gitkeep` + `README.md`，后两者非字体、不参与对比）。

对比命令（只读）：

```bash
cd /home/ruanfumin/dev_project/print_server
for f in $(find 公文字体 -maxdepth 1 -type f -printf '%f\n' | sort); do
  printf '%-22s %s %s\n' "$f" "$(sha256sum "公文字体/$f" | cut -d' ' -f1)" \
    "$(sha256sum "KONICA_MINOLTA_bizhub_C368/assets/fonts-licensed/$f" | cut -d' ' -f1)"
done
```

结果（`SAME` = 两侧 SHA256 完全一致；「assets 权限」是宿主机上 `assets/fonts-licensed/` 的文件模式，镜像内统一变为 root:root 后多为 0400）：

| # | 文件 | 字节数 | SHA256 | 一致 | assets 权限 |
|---|------|--------|--------|------|-------------|
| 1 | 方正大标宋简体.TTF | 3561824 | `c7e50c2b574ab3632185873b526460e790bb512609d04bb8b731306637c97ad6` | SAME | 0644 |
| 2 | 方正仿宋_GBK.TTF | 12256238 | `0210c1d490ddf37e8f58412ffbe34e08597acf7f9aa1aead61a54b336f5e477b` | SAME | 0664 |
| 3 | 方正黑体_GBK.TTF | 9961614 | `3bfa92b9e30aca6b9bb691d9a742ab14e77b324b6dfd4c1373f7640de0ffae7b` | SAME | 0644 |
| 4 | 方正楷体_GBK.TTF | 14119658 | `3cfc4617e79091713003996035dc9f73708ed90ab57df765a9b7f4d5ac0d0223` | SAME | 0644 |
| 5 | 方正隶二简体.ttf | 4746104 | `b166f100717bb66bc15f3796d33c46e784f34e5cb350f12de5d0efc66a343b2f` | SAME | 0644 |
| 6 | 方正启体简体.ttf | 6570960 | `2ea685171d352183049d70d8cca8419990e8c347071ebdc30b7e7997ceb9ec4e` | SAME | 0664 |
| 7 | 方正小标宋简体.ttf | 3806520 | `5b1d10a2543c436df12aa292b05bff59ce6dae1b5351a90892599a7b3fed5904` | SAME | 0644 |
| 8 | 方正小标宋_GBK.TTF | 13904802 | `ca81f055765cdfff6dd44e01c35c18c426b77ab1807620e4a74aac9f8006e9b9` | SAME | 0644 |
| 9 | 仿宋_GB2312.ttf | 3996872 | `fef7cf991b458cabd184b73378918d9d15429010e1d6c804f08d394395c3c3b4` | SAME | 0664 |
| 10 | 华文中宋.ttf | 12128500 | `0d0e8ba436f803236fa10c27903327284c39186a6e7d859e0fae423d11c44583` | SAME | 0664 |
| 11 | 楷体_GB2312.ttf | 4135804 | `99092cbb0df301625f46509e85854db8685556551742097ab3fbbc2e2ca0778b` | SAME | 0644 |
| 12 | msyhbd.ttc | 16883552 | `4508821b3dffe01f0ef5e5326a3e60df705a44633858811f67b6982dce3f6ee6` | SAME | **0400** |
| 13 | msyhl.ttc | 12189612 | `7e9bdf90bb5d3fe1b5975fc8ae31944b8fa674122261f92c28d4ec0b9c482fa1` | SAME | **0400** |
| 14 | msyh.ttc | 19704352 | `d79c55e68b1131eea0cc1c47be4f572d964f28c682e143db2ad09c1e4cb07a3f` | SAME | **0400** |
| 15 | simhei.ttf | 9745792 | `9b1959db3b3abeb7efdaec26edf7dfe871a6039de8d614af7248575207be629e` | SAME | **0400** |
| 16 | simkai.ttf | 11779732 | `95b3e69321f4e55f6ecf36b29d1e31a0c1205acfde0117df6472a17494c3cbd2` | SAME | **0400** |
| 17 | simsun.ttc | 18316748 | `1526ac24375f51f6eb73bc2d3f8072dbe4a80a3a65217677c9d9a84f67dab2ab` | SAME | **0400** |

结论：

- **17/17 字节一致**，字体来源可信、无需重新部署；
- **6/17 权限为 0400**，这是唯一需要修复的物理差异（源 `公文字体/` 全为 0664，未受影响）。

---

## 2. 现有测试缺口

| 文件 | 现状 | 缺口 |
|------|------|------|
| `tests/test_fonts.py`（384 行） | 校验 Fandol 6 个 OTF 的 SHA256、fontconfig 29 个族名映射、Dockerfile 的 digest/fc-cache/USER app/HEALTHCHECK/COPY | 全部静态；只查文本与哈希，**不转换任何文档**；不查 `assets/fonts-licensed` 的文件模式；不覆盖 17 个原版字族的具体期望 |
| `tests/test_licensed_fonts.py`（55 行） | 3 个测试：Dockerfile 含 `COPY assets/fonts-licensed`；fontconfig 仅 6 个族名（仿宋_GB2312 / 方正小标宋简体 / 宋体 / 黑体 / 楷体 / 微软雅黑）prefer 含原版 family；gitignore/dockerignore 契约 | **只有 6/17 族**；只查字符串包含，不查「原版字体在镜像内是否真的可读」；不转换、不断言 PDF；无变异验证 |
| `tests/test_converter.py` | 有真实 soffice→PDF 分支，但宿主机无 LibreOffice 时 `skipif` 跳过；其余为 mock | 宿主机本就无 soffice（已核实 `which soffice` 为空），真实转换分支**永远跳过**；且不检查 PDF 里的字体 |
| 其它 18 个测试文件 | 业务 API / IPP / 上传 / 健康检查等 | 与字体落字无关 |

一句话：**当前整套测试无法发现「字体文件不可读 → 文本静默丢失」这一类缺陷**。t4-synthetic.docx 的生产产物仍有 4 个字体，但 6 个 0400 字族在缺少对应文档内容时不会暴露；单字族宋体探针直接得到空 PDF，才是该缺陷的清晰证据。

---

## 3. t4-synthetic.docx 落字失败根因判定（对照实验与证据）

### 3.1 DOCX 侧：`w:rFonts` 完整，排除 DOCX 缺陷

`/tmp/t4-synthetic.docx` 的 `word/document.xml` 中 12 个 run 全部带四属性（已实测）：

```xml
<w:rFonts w:ascii="宋体" w:hAnsi="宋体" w:eastAsia="宋体" w:cs="宋体"/>
<w:rFonts w:ascii="黑体" w:hAnsi="黑体" w:eastAsia="黑体" w:cs="黑体"/>
<w:rFonts w:ascii="微软雅黑" w:hAnsi="微软雅黑" w:eastAsia="微软雅黑" w:cs="微软雅黑"/>
<w:rFonts w:ascii="方正小标宋简体" .../> <w:rFonts w:ascii="仿宋_GB2312" .../> <w:rFonts w:ascii="楷体_GB2312" .../>
```

`w:eastAsia` 与 `w:ascii` 均显式给出，不存在「只写 ascii、东亚字符走主题字体」的常见坑 → **DOCX 不是根因**。

### 3.2 fontconfig 侧：别名链正确，排除配置缺陷

`assets/fontconfig/99-zh-cn-office-fonts.conf` 中 17 个原版族均有 `binding="strong"` 的 prefer 链：`宋体→SimSun→FandolSong`、`黑体→SimHei→FandolHei`、`微软雅黑→Microsoft YaHei→Noto Sans CJK SC`、`方正小标宋简体→FZXiaoBiaoSong-B05S→FandolSong` 等（共 27 条 alias，覆盖 17 个原版字体）→ **配置不是根因**。

### 3.3 关键对照：fc-match 看不出「文件打不开」

在生产镜像里以运行用户 `app` 执行 fc-match（`/usr/share/fonts/truetype/licensed/*` 中 6 个为 root:root 0400）：

```
宋体         SimSun,宋体|/usr/share/fonts/truetype/licensed/simsun.ttc
黑体         SimHei,黑体|/usr/share/fonts/truetype/licensed/simhei.ttf
微软雅黑     Microsoft YaHei,微软雅黑|/usr/share/fonts/truetype/licensed/msyh.ttc
楷体         KaiTi,楷体|/usr/share/fonts/truetype/licensed/simkai.ttf
微软雅黑 Light Microsoft YaHei,...,Microsoft YaHei Light,...|/usr/share/fonts/truetype/licensed/msyhl.ttc
```

把同样 6 个文件 `chmod 644` 并 `fc-cache -f` 后，fc-match 输出**逐字节相同**。结论：**fontconfig 的家族元数据来自缓存，与字形文件能否打开无关；fc-match 不能作为可读性/落字断言，只能作为诊断**。这是本计划最重要的测试设计约束。

### 3.4 转换对照：同一 DOCX、同一命令，只改字体权限

逐字族构造 17 个真实 DOCX（每个 1 段，`w:rFonts` 四属性指向 source family），在**同一镜像**中跑 `soffice --headless --convert-to pdf`，`app` 用户（现状）对比 `root chmod 644 + fc-cache -f + su app` 后：

| # | source family | 现状（app）字体 / 文本 | 对照（chmod 644）字体 / 文本 |
|---|---------------|----------------------|------------------------------|
| 1 | 方正大标宋简体 | FZDBSJW--GB1-0 + FandolSong-Regular / 26 | 同左 |
| 2 | 方正仿宋_GBK | FZFSK--GBK1-0 / 24 | 同左 |
| 3 | 方正黑体_GBK | FZHTK--GBK1-0 / 24 | 同左 |
| 4 | 方正楷体_GBK | FZKTK--GBK1-0 / 24 | 同左 |
| 5 | 方正隶二简体 | FZL2JW--GB1-0 + FandolSong-Regular / 26 | 同左 |
| 6 | 方正启体简体 | FZQTJW--GB1-0 + FandolKai-Regular / 26 | 同左 |
| 7 | 方正小标宋简体 | FZXBSJW--GB1-0 + FandolSong-Regular / 26 | 同左 |
| 8 | 方正小标宋_GBK | FZXBSK--GBK1-0 / 24 | 同左 |
| 9 | 仿宋_GB2312 | FangSong_GB2312 + FandolFang-Regular / 26 | 同左 |
| 10 | 华文中宋 | STZhongsong / 24 | 同左 |
| 11 | 楷体_GB2312 | KaiTi_GB2312 + FandolKai-Regular / 26 | 同左 |
| **12** | **微软雅黑** | **`[]` / 0（空 PDF）** | **MicrosoftYaHei / 24** |
| **13** | **微软雅黑 + 粗体** | **`[]` / 0** | **MicrosoftYaHei-Bold / 24** |
| **14** | **微软雅黑 Light** | **`[]` / 0** | **MicrosoftYaHeiLight / 24** |
| **15** | **黑体** | **`[]` / 0** | **SimHei / 24** |
| **16** | **楷体** | **`[]` / 0** | **KaiTi / 24** |
| **17** | **宋体** | **`[]` / 0（6795 字节空壳 PDF）** | **SimSun / 24** |

即：**只有 6 个 0400 的文件对应字族被静默丢弃，其余 11 个 0644/0664 字族正常**。缺陷与文件模式一一对应，与 DOCX、fontconfig 无关。

### 3.5 兜底对照：字体目录为空时行为符合设计

把空目录 bind-mount 覆盖 `/usr/share/fonts/truetype/licensed` 并刷新缓存后：

| source family | 期望兜底 BaseFont（实测） | 文本 |
|---------------|--------------------------|------|
| 宋体 | FandolSong-Regular | 24 字符（无丢失）|
| 黑体 | FandolHei-Regular | 24 |
| 微软雅黑 | NotoSansCJKsc-Regular | 24 |
| 方正小标宋简体 | FandolSong-Regular | 24 |

说明「公开仓库未注入原版字体」时的降级路径本身是健康的；**真正的事故形态是「字体存在但打不开」→ 不降级、直接丢字**，测试必须专门捕捉这一形态。

### 3.6 复现命令（只读，可随时重跑）

```bash
IMG=localhost/print_server_backend:latest

# 现状（app 用户，字体 root:root）
podman run --rm -v /tmp/matrix:/work:z -w /work "$IMG" \
  sh -c 'soffice --headless --convert-to pdf --outdir /work/out /work/m*.docx'

# 对照（仅在容器内 chmod 644，不动仓库与镜像）
podman run --rm -v /tmp/matrix:/work:z -w /work --user 0 "$IMG" sh -c \
  'chmod 644 /usr/share/fonts/truetype/licensed/*; fc-cache -f >/dev/null 2>&1; \
   su -s /bin/sh app -c "soffice --headless --convert-to pdf --outdir /work/outfix /work/m*.docx"'

# PDF 字体解析（宿主机 venv 已带 pypdf 7.1.1，无需安装 poppler）
konia/….venv/bin/python - <<'PY'
from pypdf import PdfReader
r = PdfReader("out/m17.pdf")
print({str(f.get_object().get("/BaseFont")) for p in r.pages
       for f in (p.get("/Resources", {}).get("/Font") or {}).values()})
PY
```

---

## 4. 字体测试矩阵（17 行，权威断言表）

约定：

- `source family`：DOCX 里 `w:rFonts` 写的族名（也是用户/公文模板里选的名字）；
- `原版 family`：字体文件自身 family（`fc-scan`/`fc-match` 结果，config 的 prefer 目标）；
- `期望 PDF BaseFont`：去掉子集前缀后的 PostScript 名（实测自 `chmod 644` 对照镜像）；
- `允许额外`：只允许这些**兜底字体**因缺字（如 `〇` U+3007）出现，且**不得出现其它任何字体**；
- 任何一行都**不得**出现「PDF 无 /Font / 提取文本为空」——这是缺陷形态，不是兜底。

| # | source family（DOCX） | 字体文件 | 原版 family | 期望 PDF BaseFont | 允许额外（仅限缺字） |
|---|----------------------|----------|-------------|-------------------|----------------------|
| 1 | 方正大标宋简体 | 方正大标宋简体.TTF | FZDaBiaoSong-B06S | `FZDBSJW--GB1-0` | FandolSong-Regular |
| 2 | 方正仿宋_GBK | 方正仿宋_GBK.TTF | FZFangSong-Z02 | `FZFSK--GBK1-0` | — |
| 3 | 方正黑体_GBK | 方正黑体_GBK.TTF | FZHei-B01 | `FZHTK--GBK1-0` | — |
| 4 | 方正楷体_GBK | 方正楷体_GBK.TTF | FZKai-Z03 | `FZKTK--GBK1-0` | — |
| 5 | 方正隶二简体 | 方正隶二简体.ttf | FZLiShu II-S06S | `FZL2JW--GB1-0` | FandolSong-Regular |
| 6 | 方正启体简体 | 方正启体简体.ttf | FZQiTi-S14S | `FZQTJW--GB1-0` | FandolKai-Regular |
| 7 | 方正小标宋简体 | 方正小标宋简体.ttf | FZXiaoBiaoSong-B05S | `FZXBSJW--GB1-0` | FandolSong-Regular |
| 8 | 方正小标宋_GBK | 方正小标宋_GBK.TTF | FZXiaoBiaoSong-B05 | `FZXBSK--GBK1-0` | — |
| 9 | 仿宋_GB2312 | 仿宋_GB2312.ttf | FangSong_GB2312 | `FangSong_GB2312` | FandolFang-Regular |
| 10 | 华文中宋 | 华文中宋.ttf | STZhongsong | `STZhongsong` | — |
| 11 | 楷体_GB2312 | 楷体_GB2312.ttf | KaiTi_GB2312 | `KaiTi_GB2312` | FandolKai-Regular |
| 12 | 微软雅黑 | msyh.ttc（index 0） | Microsoft YaHei / 微软雅黑 | `MicrosoftYaHei` | — |
| 13 | 微软雅黑 + `<w:b/>` | msyhbd.ttc | Microsoft YaHei Bold | `MicrosoftYaHei-Bold` | — |
| 14 | 微软雅黑 Light | msyhl.ttc | Microsoft YaHei Light | `MicrosoftYaHeiLight` | — |
| 15 | 黑体 | simhei.ttf | SimHei / 黑体 | `SimHei` | — |
| 16 | 楷体 | simkai.ttf | KaiTi / 楷体 | `KaiTi` | — |
| 17 | 宋体 | simsun.ttc（index 0） | SimSun / 宋体 | `SimSun` | — |

补充事实（测试断言要用）：

- **PDF 名字转义**：LibreOffice 在 `/BaseFont` 原始字节里把 `_` 写成 `#5F`（`FangSong#5FGB2312`、`KaiTi#5FGB2312`）。用 pypdf 读会解码回 `FangSong_GB2312`；用 `pdffonts`/原始 grep 会看到 `#5F`。测试统一在 pypdf 解码值上断言，并在断言消息里注明原始形式。
- **子集前缀**：`/BAAAAA+`、`/CAAAAA+` 之类前缀随文档变化，断言前 `basefont.split("+", 1)[-1]`。
- **〇 覆盖率**：msyh/msyhbd/msyhl、simhei、simkai、simsun、方正小标宋_GBK、方正楷体_GBK、方正黑体_GBK、华文中宋 自带 U+3007；仿宋_GB2312、楷体_GB2312、方正小标宋简体、方正大标宋简体、方正隶二简体、方正启体简体 缺 U+3007 → 必须由「允许额外」中的 Fandol 兜一次，**其余字符仍由原版字体落字**。
- 文本提取实测：`M01 公文测试  中华人民共和国 〇 ABC123`（缺字时 `〇` 位置会变成空格/顺序不稳）。因此**不要断言整串**，断言三个稳定片段：`M0x`、`中华人民共和国`、`ABC123`。

---

## 5. 正例 / 兜底 / 缺字体跳过 策略

### 5.1 正例（字体可用且可读）——强断言

对每一行：

1. PDF 页数 = 1，提取文本包含 `Mxx`、`中华人民共和国`、`ABC123`（**文本不许为空**）；
2. `/Font` 集合非空；
3. 去前缀后的 BaseFont 集合**包含** `期望 BaseFont`；
4. 集合中除 `期望 BaseFont` 与「允许额外」外**不得有第三个**（防止悄悄退化为别的字体）；
5. 若出现「允许额外」，`期望 BaseFont` 仍必须存在（不允许整体替换）。

### 5.2 兜底（整目录为空 → 公开仓库场景）——只断言降级，不要求原版

当 `assets/fonts-licensed/` 只有 `.gitkeep`/`README.md`、镜像内该目录为空时：

- 每行允许的 BaseFont = 配置里的兜底链（正文 §4 表外的兜底表）：
  仿宋系 → `FandolFang-Regular`；宋/小标宋/大标宋/隶二/华文中宋 → `FandolSong-Regular`；楷体/启体系 → `FandolKai-Regular`；黑体 → `FandolHei-Regular`；微软雅黑/Light → `NotoSansCJKsc-Regular`；
- **仍必须断言文本非空、页数 1**——兜底可以换字形，不能丢字；
- 此模式是「缺字体跳过原版断言」的合法形态，不能用来掩盖 §3.4 的缺陷。

### 5.3 缺字体跳过（单文件缺失 / 环境不具备）——skip，不 fail

| 条件 | 行为 |
|------|------|
| `assets/fonts-licensed/` 为空（公开克隆） | 静态 17 行原版断言 skip，改跑兜底断言 |
| 某一行字体文件缺失 | 该行 `pytest.skip("assets/fonts-licensed/<file> 缺失（公开仓库未注入原版字体）")`，其它行照跑 |
| 宿主机无 `podman` / 无镜像 | 整个 e2e 模块 skip（附中文 reason） |
| 镜像内该字体目录为空（用空 assets 构建） | 跑 §5.2 兜底断言 |
| **文件存在但不可读**（0400/root 或 0000） | **FAIL，绝不 skip** —— 这正是缺陷形态 |

### 5.4 独立的变异验证（证明测试真的会红）

两向变异，均不改仓库文件，只在临时目录/一次性容器里做：

1. **权限变异**：复制 `assets/fonts-licensed` 到临时目录，`chmod 000 simsun.ttc`，bind-mount 覆盖镜像目录（镜像构建期缓存仍有 SimSun 元数据），以 `app` 转换：断言检测函数报告「宋体行 BaseFont 缺失 + 文本为空」→ 证明测试捕捉「存在但打不开」；
2. **缺失变异**：空目录挂载（§3.5）→ 断言兜底检测函数通过（文本非空、BaseFont 为 Fandol/Noto）→ 证明兜底检测不误报。

变异断言针对**检测函数**（`assert_family_via_pdf()`），而不是让整套 pytest 变红，保证可重复、不依赖环境。

---

## 6. 测试文件、命令与实现步骤

### 6.1 静态层：扩展 `tests/test_licensed_fonts.py`

保留现有 3 个测试，新增：

1. `test_licensed_font_files_are_app_readable()`
   - 遍历 `assets/fonts-licensed` 中 17 个字体文件；目录为空则 `pytest.skip`；
   - 断言每个文件 `st_mode & 0o004` 为真（**other 可读**）。理由：镜像内这些文件归 root 所有、运行用户是 `app(uid=1000)`，只有 `o+r` 才可用；当前 6 个 0400 文件会**红**。
2. `test_licensed_font_families_matrix_covers_17()`
   - 模块级常量 `LICENSED_FONT_ROWS = (...)`，严格按 §4 表 17 行：`(source_family, filename, original_family, expected_basefont, allowed_extra)`；
   - 断言：`len == 17`；文件名无重复；每个 `original_family` 出现在 `99-zh-cn-office-fonts.conf` 中 `source_family` 对应 alias 的 `prefer` 里（`微软雅黑 Light` 例外：靠字体自身 family，不走 alias；`微软雅黑 + bold` 与 `微软雅黑` 共用一行 alias）；
   - 仍用「解析 XML 找 alias」而非裸字符串包含，避免注释误命中。
3. `test_fontconfig_does_not_map_to_dejavu()`（把 `test_fonts.py` 里的 DejaVu 负断言合并到本文件的 17 行口径，避免两处维护）。

> 现有 `test_fontconfig_prefers_original_family_names()` 只列 6 族的字典，**由 17 行常量替换**（保持向后兼容的 3 个旧测试仍可保留，不删除原有断言）。

### 6.2 e2e 层：新增 `tests/test_font_pdf_semantics.py`

结构（约 250 行，纯标准库 + 已装依赖 `pypdf`，不新增依赖）：

```python
ROWS = LICENSED_FONT_ROWS                    # 与静态层共用同一常量
IMAGE_ENV = "FONT_TEST_IMAGE"                # 默认 localhost/print_server_backend:latest
E2E_ENV = "FONT_PDF_E2E"                     # 默认不跑（"1" 才跑）

pytestmark = pytest.mark.skipif(
    os.getenv(E2E_ENV) != "1" or shutil.which("podman") is None,
    reason="需 FONT_PDF_E2E=1 且有 podman + 已构建镜像（真实 DOCX→PDF 落字验证）",
)
```

关键函数与测试：

| 函数 / 测试 | 作用 |
|-------------|------|
| `build_docx(tmp_path, row) -> Path` | 生成 3 部件最简 DOCX（`[Content_Types].xml`、`_rels/.rels`、`word/document.xml`），`document.xml` 为单段 `<w:rFonts w:ascii/hAnsi/eastAsia/cs=source family>`（第 13 行加 `<w:b/>`）；文本 `"M{idx} 公文测试〇 中华人民共和国 ABC123"`。**不需要 template.docx/styles.xml；t2 实测 3 部件最简包可被 LO 正常转换。** |
| `convert(image, workdir, mutate=None)` | `podman run --rm --userns=keep-id -v workdir:/work:z -w /work IMAGE sh -c "soffice --headless --convert-to pdf --outdir /work/out /work/*.docx"`；`mutate` 仅变异测试用（bind-mount 被改权限的字体副本） |
| `pdf_basefonts(path) -> set[str]` | `pypdf.PdfReader`；去 `+` 前缀；返回解码后的名字 |
| `pdf_text(path) -> str` | `page.extract_text()` 拼接 |
| `assert_family_via_pdf(pdf, row, allow_original=True)` | 实现 §5.1 的 5 条断言；返回 `(ok, 诊断串)` 以便变异测试直接复用 |
| `test_all_17_families()` | `@pytest.mark.parametrize` 17 行；目录为空/文件缺失 → 该行 skip；一次容器调用转换全部 17 个（快） |
| `test_fallback_when_licensed_absent()` | 空目录挂载 → §5.2 断言（每行至少一个兜底 BaseFont + 文本非空） |
| `test_mutation_unreadable_font_is_detected()` | §5.4 权限变异 → `assert_family_via_pdf()` 返回 False 且诊断含「缺少 BaseFont / 文本为空」；空目录 → 返回 True |

### 6.3 精确命令

```bash
cd /home/ruanfumin/dev_project/print_server/KONICA_MINOLTA_bizhub_C368

# 1) 静态层（快，无需镜像）
.venv/bin/python -m pytest tests/test_licensed_fonts.py -q

# 2) 构建镜像（修复后）
podman build -t localhost/print_server_backend:latest .

# 3) e2e 落字验证（17 行 + 兜底 + 变异）
FONT_PDF_E2E=1 FONT_TEST_IMAGE=localhost/print_server_backend:latest \
  .venv/bin/python -m pytest tests/test_font_pdf_semantics.py -q

# 4) 全量回归（原有 21 个测试文件不受影响）
.venv/bin/python -m pytest -q
```

> 环境事实：宿主机 `python3` 无 pytest，仓库自带 `.venv/bin/python`（pytest 9.2.0、pypdf 7.1.1）；宿主机无 poppler（`pdffonts`/`pdftotext` 均不存在）、无 soffice，转换一律经 `podman` 用生产镜像完成，所以字体解析必须用 pypdf 而不是命令行工具。

### 6.4 TDD 红绿步骤（下一步实现任务按此执行）

| 步骤 | 动作 | 期望结果 |
|------|------|----------|
| R1 | 先写静态新测试（§6.1 的 1、2） | **红**：`test_licensed_font_files_are_app_readable` 在 6 个 0400 文件上失败；矩阵测试全过（17 行 + config 覆盖） |
| R2 | 写 e2e 测试并跑（`FONT_PDF_E2E=1`） | **红**：第 12–17 行（微软雅黑×3、黑体、楷体、宋体）缺 BaseFont、文本为空；其余 11 行绿 |
| G1 | 修镜像可读性：`Dockerfile` 在 `COPY assets/fonts-licensed` 之后加 `RUN chmod 0644 /usr/share/fonts/truetype/licensed/*`（并对本地 `assets/fonts-licensed` 归一化 0644，使静态测试与镜像一致）；**不复制、不改动字体二进制** | 静态 R1 转绿 |
| G2 | `podman build -t localhost/print_server_backend:latest .` | 新镜像 |
| G3 | 重跑 e2e（17 行） | **全绿**：17 行主 BaseFont 命中，13/14 行多出允许的 Fandol 兜底（〇），无空 PDF |
| M1 | 变异验证（§5.4） | 权限变异：红（检测函数返回 False）；空目录变异：绿（兜底断言通过） |
| R3 | 顺带把 `tests/test_fonts.py` 中 29 族列表与 `LICENSED_FONT_ROWS` 的族名对齐（只补 17 族，不删 29 族断言） | 全量回归绿 |

修复的根因归属（重要）：**修的是「文件在镜像内对 app 不可读」**（Dockerfile chmod 或源文件模式归一），而不是改 fontconfig、改 DOCX 或换字体；因此不需要重新部署字体、不需要改 `公文字体/`。

---

## 7. 风险与对策

| 风险 | 后果 | 对策 |
|------|------|------|
| 测试挂载 `assets/fonts-licensed` 进容器（典型"省事"写法） | 宿主文件归 uid 1000 = 容器 app，0400 也**可读**，缺陷被完全掩盖，测试假绿 | **禁止**挂载字体目录；e2e 必须用镜像内字体（仅变异测试挂载临时副本，且明确标注用途） |
| 用 `--user 0` / root 跑转换 | root 能读 0400，缺陷消失 | 转换必须用镜像默认 `USER app`；`chmod` 对照只放在独立 `--user 0` 一次性容器里，且不用于绿断言 |
| 用 `fc-match` 断言字体可读 | fc-match 只看缓存元数据，两种情况输出相同（§3.3 实测） | 断言只能落在 PDF 的 `/BaseFont` + 提取文本 |
| 刷新 fc-cache 改变行为 | 变异测试若 `fc-cache -f` 会让不可读字体从缓存消失，变成「正常兜底」，测不出静默丢字 | 变异测试**不要**刷新缓存（利用镜像构建期缓存）；只有空目录对照才刷新 |
| 子集前缀随机（`ABCDE+`） | 断言不稳定 | `split("+", 1)[-1]` 归一 |
| `_` 被写成 `#5F` | 原始 grep/`pdffonts` 与 pypdf 名字不同 | 统一在 pypdf 解码值上断言，注释记录原始形式；若将来改用 raw 解析，先 `#5F`→`_` 归一 |
| 〇 文本提取顺序不稳 / 缺字位置变空格 | 整串断言必炸 | 只断言 `Mxx`、`中华人民共和国`、`ABC123` 三个片段 + 字体集合 |
| 字体缺字导致出现第三种字体 | 无法区分「合法兜底」与「悄悄替换」 | 每行白名单 `allowed_extra`，集合大小 ≤ 2 |
| 17 次容器转换慢（约 10–20s） | 日常开发不想跑 | `FONT_PDF_E2E=1` 门控，默认 skip；静态层仍每次跑 |
| 手写最简 DOCX 被 LO 拒收（`Error: source file could not be loaded`） | e2e 全挂 | 真实原因是 `w` 命名空间写成 `.../wordprocessingml.document/2006/main`；必须写 `http://schemas.openxmlformats.org/wordprocessingml/2006/main`。3 部件最简 DOCX 本身可被 LO 正常转换，无需 template.docx |
| LibreOffice / 基础镜像漂移 | 期望 BaseFont 变化 | 镜像 `FROM` 已钉 digest；矩阵期望值随镜像 digest 更新时同步改表 |
| 公开仓库无字体 | 17 行全 skip，看起来"没测试" | 兜底断言仍强制跑（§5.2），保证空字体路径不丢字 |
| `FONT_TEST_IMAGE` 指向旧镜像 | 假绿 | 命令固定 `podman build` 后立刻 e2e；诊断串打印镜像 id |

---

## 8. 边界（本任务严格不越界）

- 本任务只新增本文档 `docs/superpowers/plans/2026-12-10-font-test-hardening.md`；
- **不修改** `tests/`、`assets/`（含 `assets/fontconfig/`）、`Dockerfile`、`docker-compose.yml`；
- **不复制/移动/改名任何字体二进制**；`公文字体/` 只读统计；
- **不提交 git**；
- 不放宽验收标准：修复必须让 17 行**全部**命中期望 BaseFont 且文本非空；不允许用 skip 掩盖不可读缺陷；
- 实现（改测试/改 Dockerfile/重建镜像/变异验证）拆到后续任务，由实现者按 §6.4 红绿步骤执行。

---

## 9. 附录：证据文件与可复现路径

- 逐字族 DOCX：`/tmp/fontmatrix/m01.docx … m17.docx`（由 `t4-synthetic.docx` 模板替换 `document.xml` 生成，每个 1 段）
- 现状 PDF：`/tmp/fontmatrix/out/`（6 个空壳，其余正常）
- 对照 PDF：`/tmp/fontmatrix/outfix/`（chmod 644 后，17 个全部落字）
- 空目录对照 PDF：`/tmp/fontmatrix/outempty/`
- 字体来源：`公文字体/`（17 个，0664/0644）↔ `assets/fonts-licensed/`（17 个 + `.gitkeep`/`README.md`，6 个 0400）
- 关键事实复核命令（只读）：`sha256sum`（§1）、`stat -c '%a %U:%G'`、`podman run --rm IMAGE fc-match -f '%{family}|%{file}\n' 宋体`、`pypdf` 解析（§3.4）

> 备注：`/tmp` 下的实验产物是诊断用的临时材料，不属于仓库交付物；复现后可删除。测试落地时相关能力全部内聚在 `tests/test_font_pdf_semantics.py`，不依赖 `/tmp` 文件。
