# 链接、截图、筛选与批次

本阶段只产生候选、筛选结果与待确认清单，不下载整批视频，也不直接写 Vault。完整图文笔记继续执行主 `SKILL.md` 的原有流程。

以下命令从主 `SKILL.md` 所在目录运行；Python 环境需要包含 `requirements.txt` 中的依赖。

## 1. B 站链接与合集

```bash
SCRATCH="项目 scratch/intake"
python3 "scripts/bilibili_intake.py" \
  "BV1dPnM6NE7G" "https://www.bilibili.com/video/av123456" \
  --output-dir "$SCRATCH/current"
```

支持 BV、av、`bilibili.com/video/...`、`b23.tv` 短链和多个输入。短链只跟随到 B 站域名；其他列表、收藏夹和无法确认的页面进入待处理，不以 URL 中的 `p`、`season` 等参数自行判断类型。

默认 `--scope current`，只返回当前视频。公开 `view` 元数据分别决定：

- `single`：一个视频页且没有 UP 合集；
- `multi_p`：当前 BV 有多个 `pages`；
- `ugc_season`：存在真实 `ugc_season`；
- `multi_p_with_ugc_season`：两者同时存在。

输出包含当前视频、合集名称、可识别条目数、唯一 BV 数、重复 BV、分 P 数和访问错误。相同链接先在候选层合并并保留 `duplicate_count`，不能靠后面的选择字典覆盖重复项。

用户确认范围后才展开：

```bash
# 当前 UP 合集的全部可访问成员；重复 BV 只保留一次并记录
python3 "scripts/bilibili_intake.py" "BV 号" \
  --scope all --expand season --confirm \
  --output-dir "$SCRATCH/season-all"

# 只选合集第 1、3 个成员，也可把序号换成 BV
python3 "scripts/bilibili_intake.py" "BV 号" \
  --scope selected --expand season --items "1,3" --confirm \
  --output-dir "$SCRATCH/season-selected"

# 展开当前 BV 的多 P，而不是 UP 合集
python3 "scripts/bilibili_intake.py" "BV 号" \
  --scope all --expand pages --confirm \
  --output-dir "$SCRATCH/pages-all"
```

`all` 或 `selected` 没有 `--confirm` 会失败。合集成员逐个取公开元数据，访问失败进入错误清单，不写成“合集为空”。私密、登录、失效或地区限制均不绕过。

## 2. 视频与收藏夹截图

先实际读取每张图片，判断 `video_detail`、`video_list`、`favorites`、`other_bilibili` 或 `unknown`。视觉模型负责页面与条目关系，OCR 只提供可复核的原始文字，二者不能相互冒充。

macOS 可调用本地 Vision，不需要 Tesseract：

```bash
python3 "scripts/screenshot_intake.py" ocr \
  "page-1.png" "page-2.png" --output-dir "$SCRATCH/ocr"
```

把每张图的视觉识别写成观察 JSON：

```json
[
  {
    "image": "/absolute/path/page-1.png",
    "page_type": "favorites",
    "favorites_name": "动效教程",
    "page_number": 1,
    "items": [
      {
        "title": "AE 空组对图层模糊技巧",
        "owner": "UP 主名称",
        "id_text": "BV1dPnM6NE7G",
        "order": 1,
        "cover_region": [0.05, 0.18, 0.36, 0.32]
      },
      {
        "title": "只能辨认标题的视频",
        "owner": "另一个 UP",
        "order": 2
      }
    ]
  }
]
```

`cover_region` 是可选的归一化 `[x, y, width, height]`，仅在截图中确有对应封面时填写；脚本会原分辨率裁切，不放大。`id_text` 只放该条目旁实际读到的 BV／av。只有单个视频详情页才允许从整页 OCR 文本补取标识，列表页绝不能把整页编号套给每个条目。

```bash
python3 "scripts/screenshot_intake.py" merge observations.json \
  --ocr "$SCRATCH/ocr/page-1.ocr.json" "$SCRATCH/ocr/page-2.ocr.json" \
  --output-dir "$SCRATCH/screenshots"
```

输出保留收藏夹名称、页码、列表顺序、封面、来源图片、跨页重复与连续关系。缺标题或链接的条目状态为“待补充链接／待确认”；OCR 中 `1/l`、`0/O` 等误读不自动纠正为视频编号，需由清晰画面或公开元数据复核。

## 3. 标题与封面的第一轮筛选

先生成逐项评估起点：

```bash
python3 "scripts/screenshot_intake.py" template \
  "$SCRATCH/screenshots/screenshot-intake.json" \
  --output "$SCRATCH/assessments.json"
```

实际查看标题与封面后填写，不能只凭关键词自动通过：

```json
[
  {
    "candidate_id": "bvid:BV1dPnM6NE7G",
    "decision": "keep",
    "primary_type": "教程贴",
    "other_types": ["思路贴"],
    "title_reason": "标题指向具体软件操作",
    "cover_reason": "封面能看到对应面板和效果",
    "reason": "可支持后续操作复现",
    "software": "After Effects",
    "theme": "图层模糊"
  },
  {
    "candidate_id": "bvid:BV1MYxm6jENg",
    "decision": "skip",
    "primary_type": null,
    "other_types": [],
    "title_reason": "标题是日常记录",
    "cover_reason": "封面为生活片段",
    "reason": "与当前学习和制作归档无关"
  }
]
```

允许的主要类型只有 `教程贴`、`思路贴`、`介绍贴`、`信息贴`、`软件资源贴`。`keep` 必须有合法主要类型、标题依据和封面依据；`skip` 必须有简短原因；其他情况统一 `pending`。类型可多个，但只选一个主要类型，其余进入 `other_types`。

```bash
python3 "scripts/screenshot_intake.py" screen \
  "$SCRATCH/screenshots/screenshot-intake.json" "$SCRATCH/assessments.json" \
  --output "$SCRATCH/screened.json"
```

先向用户汇报 `keep`、`skip` 和 `pending` 三组清单，再读取 Vault。标题含“教程／资源”不等于高质量，封面夸张也不是跳过理由；合集成员逐条判断。

## 4. 每 N 页一批与停止点

首批必须指定收藏夹、起始页和页数；页数也可以来自用户已确认的 `batch_pages` 偏好，当前 `--pages` 始终优先：

```bash
python3 "scripts/screenshot_intake.py" batch observations.json \
  --favorites-name "动效教程" --start-page 1 --pages 2 \
  --output-dir "$SCRATCH/batches"
```

完成筛选和放置后生成报告：

```bash
python3 "scripts/screenshot_intake.py" report \
  "$SCRATCH/batches/favorites-0001-0002.json" \
  --output "$SCRATCH/batches/report-0001-0002.json"
```

默认先汇报并停止。只有用户明确继续时才运行：

```bash
python3 "scripts/screenshot_intake.py" next observations.json \
  --previous-report "$SCRATCH/batches/report-0001-0002.json" \
  --confirm --output-dir "$SCRATCH/batches"
```

`next` 会以上一批结束页加一开始，沿用已确认页数；用户本次可用 `--pages N` 改批大小。没有报告、报告状态不对或缺少 `--confirm` 都会停止。可用 `--previous` 追加更早批次文件，以检查跨批重复。

## 5. 待处理与正文边界

- 私密收藏夹、登录页、失效视频、模糊截图、无法恢复链接、Vault 未授权和写入失败全部进入待处理清单，保留原因。
- 只有标题和封面时，只允许生成待整理元数据归档。不得生成正文摘要、操作步骤、参数、下载地址或观看结论。
- 实际读取简介、字幕、评论或完整媒体后，才能按各自证据生成对应内容；“接口未返回字幕”不能写成“视频没有字幕”。
- 用户决定继续完整笔记后，使用原 `bilibili_media.py`、转写、选帧、个人风格与阅读视图验收，不复制一套新流程。
