# Paper Store

一个极简的 Markdown 阅读站：**上传 Markdown 论文**、**在线阅读**，并内置一份 **CUDA 编程指南（中文版）**。

- 阅读地址：<https://eagle-ye.github.io/paper-store/>
- 阅读站公开，不需要登录。
- 上传权限由 GitHub 账号控制：只有仓库拥有者/协作者能提交。
- 没有服务器、没有数据库、没有独立密码；内容以 Markdown + 图片 zip 的形式保存在 `inbox/`。

![论文阅读页](docs/screenshots/paper.png)

## 上传论文（日常用法）

1. 打开仓库的 [`inbox/`](inbox/) 文件夹。
2. 点 **Add file → Upload files**。
3. 上传一个 `.zip`（一篇论文 + 它的图片），或者一个没有图片的 `.md` 文件。
4. 提交（Commit changes）。
5. 等 GitHub Actions 自动完成构建（约 1–3 分钟），刷新 <https://eagle-ye.github.io/paper-store/> 即可阅读。

**zip 怎么打包**

- 一个 zip 放一篇论文。
- 推荐结构：`论文.md` + `assets/`（图片放在 `assets/`，Markdown 里用 `./assets/xxx.png` 引用）。
- 也可以把 `论文.md` 改名为 `index.md`；脚本会自动把主 Markdown 发布到 `/papers/<slug>/`。
- 也可以把 `.md` 和图片直接放在 zip 根目录；脚本会取包含主 Markdown 的那个目录。
- 样张：[`inbox/AFew_Minutes_Location_Words_全文详解.zip`](inbox/AFew_Minutes_Location_Words_全文详解.zip)。

**删除 / 替换**

- 删除：在 `inbox/` 里删除对应的 zip，Actions 重新构建后论文消失。
- 替换：上传同名 zip 覆盖，或删除旧 zip 后上传新 zip。
- 每次修改都会留下 GitHub 提交历史。

**支持的写法**

- 标题：取 frontmatter 的 `title`，否则取第一个 `# 一级标题`，否则用文件名。
- 公式：支持 `$...$` / `$$...$$`；同时自动把 `\(...\)` / `\[...\]` 转成 Quartz 的写法，并跳过代码块。
- 图片：相对路径，例如 `./assets/fig1.png`。
- 表格、引用块、代码块、脚注、Mermaid、BibTeX 引用（需配置）。
- 原始 HTML 可渲染；请只上传自己信任的文件。

**限制**

- 一个 zip 建议只放一篇论文；过大的压缩包/单文件会被拒绝。
- 免费 GitHub Pages 要求仓库公开；页面公开可读。
- GitHub 在中国大陆的访问/加载速度不保证；如体验不好，内容可原样迁移到 VPS。

## CUDA 编程指南（中文版）

网站新增了独立于论文库的板块：**<https://eagle-ye.github.io/paper-store/cuda-programming-guide/>**

- 内容来自《NVIDIA CUDA Programming Guide》中文翻译项目，共 46 个章节页面（5 个部分）。
- 页面开头的“本文档为……官方文档中文翻译版 / 原文地址 / 本页面是否有帮助？”等模板已删除；阅读页直接从正文章节开始。
- 左侧 Explorer 按 5 个部分分组：`1.` 可收起/展开 `1.1`、`1.2`…；没有子项的文章不再显示箭头。
- 章节地址现在是 `/cuda-programming-guide/<部分>/<章节>/`；旧的 `/cuda-programming-guide/<章节>/` 地址会自动跳转。
- 章节源文件在 [`cuda-guide/chapters/`](cuda-guide/chapters/)；图片在 [`cuda-guide/images/`](cuda-guide/images/)。
- `scripts/prepare_content.py` 会自动生成 `content/cuda-programming-guide/`、每章目录和完整目录页；它不经过 `inbox/`，与论文库完全独立。
- `cuda-guide/README.md` 作为“项目说明”页面保留。

修改指南章节时，直接改 `cuda-guide/chapters/` 下的 Markdown 或替换 `cuda-guide/images/` 中的图片，提交后 Actions 会自动重建。

## 仓库结构

```text
inbox/                      你上传的论文 zip
cuda-guide/                 CUDA 中文指南源文件（chapters/、images/、index.md、README.md）
content/                    由 Actions 生成（不提交）：papers/ 与 cuda-programming-guide/
scripts/prepare_content.py  解压、转换公式、生成 frontmatter 与索引
quartz.config.yaml          Quartz 5 配置（站点标题、baseUrl、语言等）
quartz/styles/custom.scss   阅读排版 + 自托管 KaTeX 样式
quartz/static/katex-fonts/  自托管 KaTeX 字体
.github/workflows/deploy.yml 构建并部署到 GitHub Pages
```

## 第一次启用（只需一次）

1. 在 GitHub 新建 **public** 仓库 `Eagle-Ye/paper-store`（空仓库即可）。
2. 把本目录内容推送到 `main` 分支。
3. 打开仓库 **Settings → Pages**，把 **Build and deployment → Source** 设为 **GitHub Actions**（只需设置一次）。
4. 打开 **Actions** 页，等待 `Build and deploy Paper Store` 完成；如果第一次运行发生在启用 Pages 之前，点 **Re-run jobs** 即可。
5. 访问 <https://eagle-ye.github.io/paper-store/>。

## 本地构建（可选）

需要 Node.js ≥ 22.22 和 Python 3。

```bash
python3 scripts/prepare_content.py
# 在 Quartz 5.5.0 源码目录中：
npx quartz build --directory /path/to/paper-store/content \
  --config /path/to/paper-store/quartz.config.yaml \
  --output /path/to/paper-store/public
```

本项目在 GitHub Actions 中使用 [`quartz-community/action@v1`](https://github.com/quartz-community/action) 构建，不需要把 Quartz 源码提交进仓库。

## 说明

- 这是“极简论文站”：没有登录、评论、阅读进度、高亮、AI、PDF 上传。
- 站点固定使用白底黑字的浅色主题，不跟随系统深色模式，也没有暗色模式切换按钮。
- 公式使用 Quartz 默认的 KaTeX 预渲染；KaTeX CSS/字体已自托管，不依赖 jsDelivr。
- 原论文图片仅作阅读笔记使用；如对外分发，请遵守原论文版权/许可。

## 设计与调研

- [极简版方案](docs/极简版方案.md)
- [完整技术调研](docs/技术方案调研.md)
