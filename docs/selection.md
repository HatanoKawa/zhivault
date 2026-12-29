# 选择并增补讨论

已经归档正文后，可以单独追加一条回复。将以下示例保存为 `chosen.json`，把链接、评论 ID 等替换为实际值。为避免长数字在浏览器中丢失精度，请始终用**字符串**传递 ID。

```json
{
  "target": "https://www.zhihu.com/question/11/answer/22",
  "captured_at": "2026-01-19T09:20:00+08:00",
  "content_format": "text",
  "comments": [
    {
      "id": "101",
      "root_id": "101",
      "parent_id": null,
      "author": "示例读者",
      "content": "这个结论针对哪一年的数据？"
    },
    {
      "id": "103",
      "root_id": "101",
      "parent_id": "102",
      "content": "附录表二列出了 2024 年的数据。"
    }
  ]
}
```

```sh
zhivault update ./archive/questions/11/answers/22 --selection chosen.json
zhivault verify ./archive/questions/11/answers/22
```

这两条命令均可离线运行。第一条命令读取已有正文清单，核对目标后合并讨论。即使原始链接已失效，也可以增补。示例中未收录的评论 102 会显示为“回复 102（未收录）”。以后补上 102 后，HTML 会自动链接至它。

## 如何准备选择文件

- 可以用 `zhivault comments answer:22 --scope all --format json > chosen.json` 获取候选记录，再删去不需要的条目，或将这些条目的 `selected` 设为 `false`。手工整理或浏览器导出也使用同一格式。勿写入 Cookie、请求头或密钥。
- 使用 UTF-8 编码的 JSON 对象，最大 16 MiB。必需字段为 `target` 和 `comments`。目标可用完整链接、`answer:22`、`article:33`、`question:11` 或命令返回的目标对象。每个文件只对应一个目标。
- 每条记录需要 `id` 和 `content`。纯文本使用顶层 `content_format: "text"`，或把评论字段写成 `text`。默认按 HTML 解析 `content`，只保存可读文字、换行、图片替代文字或公式源码。评论中的图片和附件不会单独下载。
- 一级评论的 `root_id` 等于自身 ID，`parent_id` 为空。回复的 `root_id` 指向一级评论，`parent_id` 指向直接回复对象。省略两者时按一级评论处理。要同时保存上文，请将相应记录放入数组，导入时不会自动联网补齐上下文。
- 可选字段包括作者显示名 `author`、评论发表时间 `created_at`、点赞数 `like_count`，以及文件顶层的采集时间 `captured_at`。采集时间使用带时区的 ISO 8601 时间，缺省时取导入时间。较早采集的文本如与当前记录不同，会保留在历史中。

## 阅读与覆盖范围

在正文目录下打开 `discussion/index.html` 或 `discussion/comments.md`。每条评论在 `discussion/comments.jsonl` 中占一行，`history` 保存文字、作者或回复关系的旧版本。按 ID 合并时保留本次未出现的旧评论。若已有文件损坏，合并会停止，正文仍能独立阅读。

`discussion/manifest.json` 中的 `count` 为累计条数，`received` 为本次去重后的条数。最近一次操作的 `status` 只描述当次范围。`selected` 只导入入选记录，`roots` 只读取一级评论，`all` 尝试遍历当前可见的一级评论和回复。在线请求共用 `--max-pages` 预算，一级评论中的预览不会计为完整回复。遇到页数上限、访问受限、不可见记录或分页异常时，请查看 `partial` 状态和 `errors`。即使状态为 `complete`，也无法证明曾经存在的全部评论均已收录。
