# ZhiVault

ZhiVault 是一个非官方的知乎阅读与本地归档 CLI。按链接或 ID 保存回答、专栏和问题，保留原始富文本、历史版本及可下载的图片。归档目录可以直接复制，断网后打开 `index.html` 即可阅读。

## 本地使用

使用 Python 3.11 或更新版本。以下示例使用 uv 创建虚拟环境。只需要环境变量或手动登录时可去掉 `--extra browser`。

```sh
git clone https://github.com/HatanoKawa/zhivault.git
cd zhivault
uv sync --frozen --extra browser
source .venv/bin/activate
zhivault --help
```

也可在已有 Python 虚拟环境中执行 `python -m pip install '.[browser]'`。无需安装第三方知乎 CLI、启动 MCP 服务或部署数据库。

将下例的 URL 换成希望保存的链接。授权仅用于本机当前用户有权访问的内容。

```sh
# macOS 首次导入，日常使用无需重复执行
zhivault auth refresh
URL='https://www.zhihu.com/question/11/answer/22'
zhivault read "$URL" --format md
zhivault archive "$URL" --output ./archive --report json
zhivault verify ./archive/questions/11/answers/22 --report json
```

`read` 不创建归档。默认的 `archive` 写入原文、HTML 和 Markdown，尝试本地保存图片和公式，不下载评论。重复执行相同命令会复用已校验的图片并重试缺项。没有明确全文标记时，`coverage` 为 `unknown`。

如果只有知乎图片的 CDN 域名发生轮换，重复归档会沿用当前版本和原始快照。图片缺失或校验失败时，会用本次获取的地址重试。图片路径、查询参数、正文或标题等发生变化时仍会产生新版本。已有历史版本不会被合并或删除。

## 身份与登录

- 支持完整知乎链接、`question:11`、`answer:22`、`article:33`。纯数字按回答 ID 处理。所有 ID 均以字符串写入 JSON。

### 保存和更新网页登录态

在 macOS 上，先在 Chrome 登录知乎，再运行 `zhivault auth refresh`。首次导入和以后主动更新时，系统可能请求授权。日常使用省略 `--auth` 即可。过去命令中的 `--auth browser` 会强制重新读取 Chrome，请将它移除。

| 命令 | 行为 |
|---|---|
| `zhivault auth refresh` | 从 Chrome 导入当前登录态，首次保存或原位更新 |
| `zhivault auth status` | 离线查看保存时间及已知过期时间，不显示令牌，不向知乎验证 |
| `zhivault auth clear` | 仅删除 ZhiVault 的本地副本，保留 Chrome 登录及开放平台密钥 |

三个命令都支持 `--format json`。状态字段 `session` 为 `saved`、`missing` 或 `expired`。导入只同步已有登录态，不延长有效期。知乎可提前使登录态失效。若确认已失效，在 Chrome 重新登录后再次执行 `auth refresh`。取消导入或发现输入格式无效时保留原记录。

登录态单独保存在本机钥匙串的 `zhivault.zhihu.com` 服务、`web-session` 账号下。仅存储知乎的 `z_c0`、可选的 `_xsrf`、保存时间与已知过期时间。不要在命令参数、聊天、仓库或归档中放入实际值。Chrome 退出登录或更换账号不会同步清理本地副本，按需执行 `auth clear` 或 `auth refresh`。

- `--auth auto` 是 CLI 默认值。网页请求优先读取已保存的登录态，未保存时匿名访问。已知过期、记录损坏或钥匙串拒绝访问时，CLI 会提示处理。没有自动读取 Chrome 或切换身份重试。
- `--auth saved` 要求使用已保存的登录态，缺失时直接报错，适合 Hermes。无人值守进程需要能访问同一用户的登录钥匙串。
- `--auth anonymous` 跳过本地登录态。显式选择 `--auth browser`、`--auth prompt`、`--auth env` 可单次从 Chrome、隐藏输入或环境变量读取，不会覆盖已保存的记录。
- 手动保存可用 `zhivault auth refresh --source prompt`，也可用 `--source env` 导入进程中的 `ZHIVAULT_Z_C0` 和可选的 `ZHIVAULT_XSRF`。其他操作系统支持单次授权，暂不支持本地持久化。

### 开放平台与网络

- 关键词搜索、问题回答列表和找回摘要可使用知乎开放平台。在 macOS 上 `--keychain` 读取已有的服务名 `zhihu-mcp`、账号名 `codex` 的钥匙串条目，也支持调用方提供 `ZHIVAULT_ACCESS_SECRET`。工具不会创建或修改该条目。
- 在 `auto` 和 `anonymous` 模式下，搜索和问题回答列表优先使用显式配置的开放平台密钥。回答和专栏全文通过网页接口读取，开放平台返回的列表摘要不会作为全文保存。
- 网页和开放平台请求默认直连。`--proxy` 允许使用当前进程的代理环境变量。媒体下载只向允许的 HTTPS 主机直连，不携带登录信息。站点可能返回 403、限流或登录验证。

## 检索与即时阅读

```sh
zhivault search '机器学习' --keychain --limit 5 --format json
zhivault read question:11 --keychain --limit 5 --offset 0 --format json
zhivault read article:33 --format text
zhivault comments answer:22 --scope roots --max-pages 2
zhivault list question:11 --offline --output ./archive --format json
```

`search` 查询知乎在线内容，可用 `--type answer|article|question` 筛选。官方搜索单次最多取 10 条候选，再按类型筛选。网页搜索和问题详情可能受到访问限制。问题列表支持分页，只有摘要时使用 JSON 读取 `answers` 和 `paging`，返回码为 2。归档问题只尝试保存问题详情，不批量采集全部回答。离线 `list` 只列出本地已有回答。跨来源全文搜索交给上层归档系统。

## 归档、导出与增补

| 选项 | 行为 |
| --- | --- |
| `-o` / `--output` | 指定归档根目录，缺省读取 `ZHIVAULT_ROOT` 或使用当前目录下的 `archive/` |
| `--formats html,md` | 可选 `html`、`md`、`txt`、`json` 的逗号组合或 `all`。原始快照和规范文本独立保留，已有阅读格式会在重新归档时同步更新 |
| `--assets local` | 保存可用的知乎图片和公式图。可改用 `link` 保留可点击的链接，或 `none` 省略二进制资源 |
| `--math both` | 保存公式图和 TeX，另有 `latex`、`svg`、`none`。当原图请求失败或没有图片地址时，尝试用原文 TeX 在本地生成静态 SVG |
| `--comments none` | `roots` 只取一级评论，`all` 遍历可见回复，`selected` 导入选择清单。在线采集默认最多 50 页，达到预算时标记部分完成 |

```sh
zhivault archive "$URL" --formats all --comments roots --max-pages 3
ITEM=./archive/questions/11/answers/22
zhivault update "$ITEM" --selection chosen.json
zhivault export "$ITEM" --formats html,md --local-assets
zhivault verify "$ITEM"
```

- `export` 在原目录离线生成或替换所选阅读文件。`--local-assets` 优先使用历史已下载资源。把个人注释保存在其他文件中，以免重新导出时被覆盖。
- `update` 只处理讨论区，支持 `--comments roots|all` 或离线 [选择文件](docs/selection.md)。即使原链接失效，已有正文仍可增补讨论。
- `archive --from-file snapshot.json` 可导入可信的旧原型快照。见[文件格式](docs/archive-format.md)。离线导入时显式指定 `--assets none`，不选择在线评论。
- `--assets local` 会保存可用的链接卡片封面。阅读文件末尾会列出知乎引用标记中的参考文献。旧归档用 `export` 可补出文献，重新执行 `archive` 才会补下载封面或生成缺少的公式图。
- 默认 HTML 和 Markdown 共用公式图。支持简单分段函数、分式和逻辑符号，中文推导链可直接显示为文字和箭头。原始 TeX 保存在快照及资源清单中。若偏好 Markdown 里的 `$…$`，可单独执行 `zhivault export "$ITEM" --formats md --math latex`。本地排版不执行自定义宏。遇到无法排版的公式会保留可用源码并报告缺图。
- `verify` 比对历史正文、阅读文件、视频来源、已下载资源和独立评论清单。校验通过只说明文件与本地清单一致。它不能证明上游是否截断，也不能抵御清单和内容一起丢失，请保留独立备份。

## 视频来源

遇到知乎视频、YouTube、哔哩哔哩等可识别的视频，ZhiVault 在正文保留可点击的链接，并按正文版本写入 [视频来源清单](docs/archive-format.md#视频来源)。三个 `--assets` 模式都会记录来源。记录成功就满足视频归档要求，其他资源缺失仍会单独报告。

运行 `archive --report json` 后，从归档根目录依次拼接 `directory` 和 `video_sources.path` 即可定位清单。没有识别到视频时省略该字段。旧归档可用 `export` 离线补建当前版本的视频来源清单，补取图片或重试公式排版仍需执行 `archive`。

工具不请求视频页面或媒体流，也不管理视频文件和下载状态。上层系统可根据清单选择要进一步归档的来源。音频、一般附件、外部图床和评论图片仍不保证下载。浏览器插件和常驻 Hermes 服务尚未实现。

## Hermes 调用约定

直接以参数数组调用可执行文件，使用既定的归档根目录和 `--report json`。请勿把网页文本拼进 shell 指令。标准输出承载结果，诊断写入标准错误。

| 退出码 | 处理建议 |
| --- | --- |
| 0 | 请求已完成。读取 `coverage`、资源统计和讨论范围，再报告保存内容 |
| 2 | 仅取得摘要、部分资源或部分讨论，或仍需排查。保留已有结果，提示缺项 |
| 1 | 目标无效、请求或校验失败等。查看错误，避免覆盖既有副本 |

将归档报告里的 `directory` 与传入的根目录拼接可得到本地位置。检查 `new_version` 可区分新增版本和重复保存。正文和讨论状态分开，`integrity=ok` 与 `discussion_status=partial` 可以同时成立。

## 辅助找回

```sh
zhivault recover "$URL" --offline --output ./archive
zhivault recover "$URL" --keychain --pages 1
```

优先核对已存版本。无可用本地版本时尝试原站，必要时凭带有问题 ID 的回答链接查询官方摘要。此命令只输出线索，不写归档，也不自动进行跨站查找、视频转录或推断补写。需要深入排查时参考 [AI 排查指南](docs/zhihu-recovery-guide.md)。

## 开发

```sh
uv sync --frozen
uv run --frozen pytest -q
uv run --frozen ruff check
uv run --frozen ruff format --check
```

测试使用合成数据和模拟响应，无需真实账号或密钥。
