# Vault 放置、去重与恢复

以下命令从主 `SKILL.md` 所在目录运行。用户在当前会话已经明确的目录、处理范围与当前计划授权直接复用，只询问未决项。若使用自定义偏好目录，下方 `--preferences` 也应指向同一目录的 `preferences.json`。

## 1. 最小范围目录识别

```bash
SCRATCH="项目 scratch/placement"
python3 "scripts/vault_map.py" scan \
  --vault "/path/to/Obsidian Vault" \
  --preferences "$HOME/.config/ObiliNote_skill/preferences.json" \
  --exclude "用户本次额外排除目录" \
  --output "$SCRATCH/vault-map.json"
```

扫描只保留目录路径、Markdown 路径与文件名、Frontmatter 键／状态／标签、索引名称和 B 站 BV／av 标识。正文用于定位标识时不写入映射。默认排除 `.git`、`.obsidian`、`.trash`、同步配置、`__pycache__` 和 `图片存储`；其他私人目录只能经用户确认后加入排除项，不能凭目录名自行永久排除。

输出 `directory_mappings` 的内部结构为：

```text
目录路径 → 主题／软件 → 已有笔记类型 → 适合接收的内容
```

同时保留一级、二级及实际存在的更深层目录、命名示例、MOC／索引、已有 B 站标识和相似标题所需文件名。无目的地全文阅读私人笔记不属于此流程。

## 2. 每个视频的候选位置

```bash
python3 "scripts/vault_map.py" recommend \
  --vault-map "$SCRATCH/vault-map.json" \
  --intake "$SCRATCH/screened.json" \
  --preferences "$HOME/.config/ObiliNote_skill/preferences.json" \
  --output "$SCRATCH/recommendations.json"
```

只有通过筛选的候选进入推荐。每个选项包含：

- `path`：Vault 相对完整目录；
- `reason`：软件别名、内容类型、确认映射或相似笔记依据；
- `related_note`：相关既有笔记；
- `match_confidence`：0～1 的匹配度；
- `requires_new_folder`：是否需要创建目录；
- `recommended`：是否首选。

最多返回 4 个去重选项，优先现有目录。不足 3 个可靠选项时 `needs_user_choice=true`，让用户指定，不拿弱相关目录凑数。批量时用一张表集中展示多个视频的候选，用户可选择推荐、其他候选、其他已有目录、跳过，或把同一选择用于同类后续项。

陌生软件只有身份明确、没有现有或别名目录、且父目录已经确认时才出现新建选项。父目录偏好用 `new_software_parents` 保存；没有可靠父目录就直接询问，不在根目录自动建文件夹。

## 3. 写入预览、确认与去重

用户选择写成一个 JSON 对象，键为 `candidate_id`：

```json
{
  "bvid:BV1dPnM6NE7G": {
    "choice": 1,
    "status": "待看"
  },
  "bvid:BV1MYxm6jENg": {
    "path": "用户明确指定的其他目录",
    "duplicate_action": "add_collection",
    "existing_note": "目标目录/既有笔记.md"
  },
  "bvid:BV18hWx6nEnc": {
    "path": "软件教程/Rive",
    "confirm_new_folder": true
  }
}
```

`choice` 是本次推荐选项的 1 基序号；`path` 可记录用户直接指定的目录。新目录必须另有 `confirm_new_folder:true`。重复处理支持：

- `skip`：跳过；
- `update_metadata`：在既有笔记前追加本次归档元数据，不改正文；
- `add_collection`：只补充合集和批次信息；
- `move`：把既有笔记移到本次确认目录。

未选择重复方式、同批 BV 重复、目标冲突、路径越界或新目录未确认时，计划状态为 `needs_user_input`，整批禁止执行。

```bash
python3 "scripts/note_writer.py" plan \
  --intake "$SCRATCH/screened.json" \
  --recommendations "$SCRATCH/recommendations.json" \
  --vault-map "$SCRATCH/vault-map.json" \
  --selections "$SCRATCH/selections.json" \
  --recovery-dir "项目 scratch/recovery/batch-001" \
  --output "$SCRATCH/write-plan.json"
```

先把 `preview` 和 `pending` 展示给用户。计划中的 `content` 允许核对实际待写文本；恢复目录必须在 Vault 外。用户确认当前计划后，将 `plan_hash` 原样传入：

```bash
python3 "scripts/note_writer.py" apply \
  --plan "$SCRATCH/write-plan.json" \
  --confirm --confirm-hash "当前 plan_hash"
```

创建采用排他写入，更新与移动先备份，日志逐步写入 `apply-log.json`。任一目标已有变化时停止，不默认覆盖。

回滚也要求确认：

```bash
python3 "scripts/note_writer.py" rollback \
  --log "项目 scratch/recovery/batch-001/apply-log.json" \
  --confirm --confirm-hash "当前 plan_hash"
```

只回滚日志中的动作：新建文件哈希未变才删除，更新先核对应用后哈希再恢复备份，移动先确认目标未改再移回，目录只在为空时移除。用户后来又改过的文件不会被删除或覆盖。

## 4. 笔记模板与完整流程衔接

`assets/video-intake-template.md` 仅用于待整理归档。`note_writer.py` 记录标题、规范化链接、BV／av、UP、合集顺序、分类、封面、添加日期、来源批次、放置目录、筛选理由和状态。

目标目录已有 Frontmatter 规范时才添加 YAML；否则使用来源 Callout，不机械改变 Vault 风格。已有 `待看` 状态时默认沿用，否则用 `待整理`。截图本地封面复制到约定的 `图片存储`，在线封面可保留链接。

待整理文本不会写教程摘要、步骤、参数、下载地址或观看结论。需要完整笔记时，在确认目录后继续原有完整媒体、转写、代表帧、个人风格和阅读视图流程；`selections` 中的 `content_file` 只用于插入已由该流程生成的正文，不接受第二个 Frontmatter 块。

## 偏好与核心版本

偏好默认位于 `~/.config/ObiliNote_skill/`，测试时用 `VIDEO_NOTE_PREFS_HOME` 或 `--store-dir` 隔离。它不写入 Vault，也不保存无关私人正文。

### 单次修正与自动积累

```bash
python3 "scripts/note_preferences.py" --store-dir "$SCRATCH/preferences" \
  record correction.json --confirm
```

事件示例：

```json
{
  "kind": "alias",
  "software": "Rive",
  "alias": "rv",
  "apply_to_future": true
}
```

支持 `batch_pages`、`alias`、`directory_mapping`、`new_software_parent`、`excluded_directory` 和 `content_preference`。`apply_to_future:false` 只记录当次修正，不改变后续行为；只有用户明确要求“以后也这样”时才设为 `true`。事件只保留软件、别名、路径、类型和简短理由，不保存无关笔记内容。

```bash
python3 "scripts/note_preferences.py" --store-dir "$SCRATCH/preferences" show
python3 "scripts/note_preferences.py" --store-dir "$SCRATCH/preferences" \
  diff --from-revision 0 --to-revision 3
python3 "scripts/note_preferences.py" --store-dir "$SCRATCH/preferences" \
  rollback --revision 2 --confirm
```

每次永久修改生成新快照，回滚也会生成新修订，不删除历史。当前用户指令始终覆盖旧偏好。

### 核心规则提案、应用与回滚

主流程、筛选标准、目录创建原则、笔记模板和自我修改逻辑不能通过普通偏好事件修改。先准备更新文件并生成差异：

```bash
python3 "scripts/note_preferences.py" --store-dir "$SCRATCH/preferences" core-propose \
  --skill-root . --change "SKILL.md=/path/to/reviewed-SKILL.md" \
  --summary "本次核心规则变更摘要"
```

检查提案中的 `diff` 后才应用：

```bash
python3 "scripts/note_preferences.py" --store-dir "$SCRATCH/preferences" core-apply \
  "core-提案ID" --skill-root . --confirm
```

应用前核对每个基线哈希，备份原文件并写入 `core-history.jsonl`。若另一任务已修改同一文件，必须重新审查，不能覆盖：

```bash
python3 "scripts/note_preferences.py" --store-dir "$SCRATCH/preferences" core-rollback \
  "core-提案ID" --skill-root . --confirm
```

回滚同样核对应用后哈希；出现后续修改时保留当前文件并停止。`note_template` 等核心类别走此提案路径，普通偏好命令只返回 `core_review_required`。
