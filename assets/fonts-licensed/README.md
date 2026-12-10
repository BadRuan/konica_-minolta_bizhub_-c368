# 原版公文字体（本地私有，不入 git）

本目录用于放置单位提供的授权公文字体，例如：

- `仿宋_GB2312.ttf`
- `方正小标宋简体.ttf`
- `方正小标宋_GBK.TTF`
- `方正仿宋_GBK.TTF`
- `方正楷体_GBK.TTF`
- `方正黑体_GBK.TTF`
- `楷体_GB2312.ttf`
- `simsun.ttc` / `simhei.ttf` / `simkai.ttf`
- `msyh.ttc` / `msyhbd.ttc` / `msyhl.ttc`

字体二进制被 `.gitignore` 排除，不进入 Git 仓库、也不推送到公网。
Docker 构建时 `Dockerfile` 会把本目录 COPY 到
`/usr/share/fonts/truetype/licensed` 并 `fc-cache -f`；fontconfig
`99-zh-cn-office-fonts.conf` 优先匹配这些原版 family，缺失时回落到 Fandol/Noto。

公开仓库克隆只有本 README 与 `.gitkeep`，构建仍可成功，但使用 Fandol 等价字体。
