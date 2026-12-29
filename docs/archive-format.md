# 归档格式 v1

根目录可以是本地文件夹或挂载目录。文件名按内容 ID 生成，标题、作者名均不参与路径拼接。每条回答可独立复制，无需同时拷走整个问题或上层数据库。

```text
questions/<问题ID>/
    question.json                 本地已有回答列表
    index.html                    问题导航
    detail/                       显式归档问题时创建
    answers/<回答ID>/
        manifest.json             当前版本与历史版本、校验清单
        versions/<版本哈希>/
            metadata.json         来源、署名、时间、覆盖程度
            content.html          未经清理的原始 HTML 片段
            body.txt              带分段、图片占位和公式的文本
            video-sources.json    可选，按正文出现顺序记录视频及注明的出处
        assets/                   按内容哈希命名的本地资源
        index.html                本地阅读入口
        article.md                Markdown
        article.txt               可选的纯文本阅读文件
        article.json              可选的结构化阅读文件
        discussion/               可选的独立讨论区
articles/<文章ID>/                与单条回答内部结构一致
```

使用 `index.html` 阅读。原始 `content.html` 用于保存证据和重新导出，应当作不受信任的输入，不要直接在有权限的网页或应用中执行。归档目录内的 `.zhivault.lock` 由写入程序管理，文件本身存在不代表锁被占用。

## 视频来源

每个含视频的正文版本都有独立清单。读取 `manifest.json` 的 `versions[version].video_sources` 获取相对于条目目录的 `path` 和校验值 `sha256`。归档和导出报告中的 `video_sources` 同时给出已记录的引用次数 `recorded`、无法定位的内嵌视频数 `unresolved` 和配对的出处数 `citations`。同一个视频多次出现会保留多处引用。资源统计 `resources.referenced` 按链接去重，包含出处链接。

以下为一条合成的 `references` 记录。

```json
{
  "position": 1,
  "type": "embed",
  "label": "知乎视频",
  "target": {"platform": "zhihu", "id": "123", "url": "https://www.zhihu.com/video/123"},
  "citation_label": "实验演示",
  "cited_source": {
    "platform": "youtube",
    "id": "Test_a-B123",
    "url": "https://www.youtube.com/watch?v=Test_a-B123&t=15s",
    "start_seconds": 15
  }
}
```

- 清单根对象含 `schema=1`、`mode=references_only`、条目标识 `key`、来源条目 `origin`、正文版本 `version` 和 `references` 数组。使用 `key`、`version` 和从 1 开始的 `position` 定位一处引用。可选的 `paragraph_pid` 和 `citation_pid` 是原站段落 ID。
- `type` 为 `embed` 或 `link`。保留可识别的播放起点 `start_seconds` 和 B 站分 P 编号 `part`。普通外部播放器或视频直链可能只有 `platform=external` 和 `url`。无法识别的内嵌视频保留 `target=null` 和 `error=missing_video_source`，该次归档标记为部分完成。
- 当视频紧邻的下一段或图注明确标了出处且只含一个可识别的视频链接时，才将其记为 `cited_source`。此关系不保证两处内容一致。其他已识别的视频链接各自记录。普通网页链接仍保留在阅读文件中。
- ZhiVault 只解析原始 HTML，不探测视频能否播放。上层系统负责独立管理视频，有需要时应先校验来源地址和平台，避免把不可信的链接或标题直接拼接为命令。不要在本清单里追加下载状态，`verify` 会校验历史清单，`export` 会按当前版本的原始 HTML 重建清单。

## 公式与文献

本地排版的公式资源在 `resources` 中带有 `generated_by=ziamath` 和原图的 `source_error`，例如 `http_403`。归档报告的 `generated_formulas` 是本次使用的本地生成公式图数量，包含复用的图片。生成图和原图都按内容哈希校验。生成图的字体、间距可能与原站不同，核对时请以 `tex` 和原始快照为准。

阅读版从知乎引用标记中提取文献，按第一次出现的顺序附在文尾。重新导出不会改写历史快照中的 `body.txt`。

仅在排版时忽略公式末尾的一个换行标记，保留 `cases` 内的分行。支持最多八行的简单双列分段函数。默认模式下，中文逻辑链可按 `inline` 保存，在 HTML 和 Markdown 中显示箭头，纯文本和资源清单保留原始 TeX。显式要求 `--math svg` 时，缺少 SVG 仍会报告缺项。

## 上层索引

1. 仅扫描回答、文章、问题详情各自的 `manifest.json`。校验 `schema == 1` 和内容身份 `key`，例如 `zhihu:answer:22`。跳过 `discussion` 清单和导出副本。
2. 使用 `target` 中的字符串 ID 和规范 URL 关联来源。通过 `body_path` 读取本条目录内的当前正文。对路径做边界检查，避免跟随符号链接。
3. 利用 `index_hash` 判断正文、标题、署名或原站更新时间是否变化。图片、阅读格式和讨论变更不产生重复正文记录。直接读取用户指定目录下的文件，不需要用户的知乎登录信息。
4. 正文快照先于资源保存。`stage=source` 表示正文已提交、阅读文件可能尚未生成或仍是前一版；此时只读取当前快照。`stage=ready` 表示已经执行过阅读文件生成步骤。资源和讨论是否齐全需分别查看。读取期间清单可能变化，必要时重读版本号。
5. `versions` 以版本 ID 为键。每个版本有原始文件 SHA-256、最近一次请求的 `resources` 和已缓存的 `downloaded` 映射。导出和重新抓取不会抹掉旧版原文。当前版本损坏时 `recover --offline` 会列出仍可核验的历史文本路径。
6. 需要索引评论时，另读 [讨论区清单和 JSONL](selection.md)。外部搜索服务不可用时，按 ID 查询本地目录仍可工作。磁盘未挂载、原站 404 或一次扫描中断都不能作为删除依据。

## 版本比对与图片缓存

从 0.2.1 起，新版本 ID 使用内容元数据和用于比对的富文本计算，排除抓取时间。比对只统一图片、缩略图、封面和海报属性里已知知乎图片 CDN 的主机名，保留路径、查询参数及其他正文内容。正文文字和普通超链接中的域名变化仍算编辑。`content.html` 始终保留第一次保存的原文，`verify` 按原始文件字节校验。

旧版清单在再次归档时按需补记 `versions[版本 ID].comparison_hash`。已有目录、版本 ID 和历史引用保持不变。如果旧记录中已有多个仅 CDN 域名不同的版本，优先沿用当前版本。相同图片在一篇正文中的各处引用可以共享已校验的本地文件，各自的原始网址仍会保留。

## 可信快照导入

`archive --from-file` 接受一个 UTF-8 JSON 对象，适合导入既有原型的成功快照。示例中的 ID 和内容均为虚构。

```json
{
  "type": "answer",
  "id": "22",
  "question_id": "11",
  "url": "https://www.zhihu.com/question/11/answer/22",
  "title": "如何辨认北极星？",
  "author": "示例作者",
  "coverage": "unknown",
  "content_html": "<p>先辨认北斗七星，再看斗口的两颗星。</p>"
}
```

```sh
zhivault archive --from-file snapshot.json --assets none --formats all -o ./archive
zhivault verify ./archive/questions/11/answers/22
```

`type` 可为 `answer`、`article`、`question`。只有回答需要 `question_id`。可选的 `created` 和 `updated` 表示原站时间，`fetched_utc` 表示抓取时间。仅在来源有充分证据时使用 `coverage=full`，默认 `unknown`。不会把明确标记的摘要或预览当作原文。导入路径只接收你确认可信的原始记录，不能凭 JSON 自述判定其真实性。阅读版 `article.json` 已清理并转换资源链接，不用于还原原始快照。
