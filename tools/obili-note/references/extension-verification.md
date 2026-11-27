# 扩展测试与更新说明

## 更新范围

`obili-note` 集成自 `ObiliNote_skill`，来源说明见 [CREDITS.md](../CREDITS.md)。它包含归档前置与批次管理，并复用 `bilibili_media.py`、`video_frames.py`、`check_note_links.py`、笔记风格参考、完整媒体证据、Obsidian 阅读视图验收和 Rich Media PDF 分支。

主要工具：

- `scripts/bilibili_intake.py`：BV／av／短链规范化、多P与 UP 合集元数据、范围确认、重复输入合并；
- `scripts/macos_ocr.swift`、`screenshot_intake.py`：本地 OCR、视觉观察合并、跨页去重、五类筛选与收藏夹批次；
- `scripts/vault_map.py`：最小 Vault 映射、软件别名和 3～4 个候选位置；
- `scripts/note_writer.py`：放置计划、重复处理、确认写入、日志和恢复；
- `scripts/note_preferences.py`：用户偏好修订、核心差异提案和版本回滚；
- `assets/video-intake-template.md`：只含元数据的待整理归档；
- `references/intake-workflow.md`、`placement-and-preferences.md`：使用文档；
- `tests/test_workflow.py`：隔离行为测试。

## 测试命令

```bash
uv run --no-project --python 3.12 \
  --with-requirements requirements.txt \
  python -B -m unittest discover -s tests -v
```

测试命令从主 `SKILL.md` 所在目录运行。已有 Python 环境包含 Pillow 与 PyYAML 时，也可直接运行 `python3 -B -m unittest discover -s tests -v`。测试使用标准库 `unittest`，不需要 `pytest`；若环境提供 `skill-creator` 的 `quick_validate.py`，另用它校验此目录的 skill 元数据。

测试中的网络元数据由 fixture 提供，Vault 与偏好写入使用临时目录，不修改真实笔记库。OCR 测试使用合成图片和系统 Swift／Vision；非 macOS 或缺少 Swift／测试字体时跳过，实际 OCR 执行失败仍应报告为失败。跳过不代表该能力已验证。

## 覆盖矩阵

| 场景 | 验证点 |
|---|---|
| 单视频、BV、av、短链 | 规范化与当前视频候选 |
| 多P、UP 合集、两者同时存在 | 由真实元数据区分，不看 URL 参数猜测 |
| 只处理当前、整个合集、部分成员 | 默认不展开；范围与确认缺一不可 |
| 合集重复与重复链接 | 唯一 BV、重复记录和候选 ID 不互相覆盖 |
| 视频截图、多页收藏夹 | 页面类型、标题／UP／页码、跨页重复与待补充链接 |
| 每 N 页一批 | 页数必需、批后报告、下一批明确确认 |
| 五类保留内容 | 主类型和其他标签 |
| 不相关与信息不足 | 跳过原因和待确认，不靠关键词或夸张封面武断判断 |
| Vault 目录与索引 | 排除目录、Frontmatter、已有 BV 和最小映射 |
| 3～4 个候选位置 | 去重路径、理由、关系、置信度和推荐项 |
| 新软件与别名 | 未重复建目录，父目录明确才可新建 |
| 重复视频与已有笔记 | 未决不写，支持跳过、补充、更新与移动 |
| 创建、封面、更新和移动 | 确认哈希、实际文件结果及逐项回滚 |
| 私密与访问失败 | 进入错误清单，不写成空合集 |
| 用户修正偏好 | 单次记录、永久确认、差异与回滚 |
| 核心规则修改 | 差异提案、基线哈希、应用和回滚 |
| macOS Vision OCR | 合成中英截图的真实 OCR，原始误读不自动改成 BV |

## 公开接口与宿主验证

公开接口验证使用当前可访问的 B 站 `view` 元数据，分别覆盖单视频、多P和 UP 合集；这只证明当次公开接口结果，不保证以后条目数量不变。默认候选不下载完整视频。

macOS OCR 使用合成收藏夹截图实测标题、UP、页码和 BV 文本输出。OCR 结果仍需视觉复核，尤其 `1/l`、`0/O`；测试不会把误识别文本当成有效编号。

Vault 写入、移动、更新和回滚均在临时 Vault 执行。未经用户当次确认，不对真实 Vault 运行 `apply`，也不以临时 Vault 结果宣称真实笔记已经写入。

## 验证结果的记录方式

每次交付分别报告离线测试、真实 OCR、公开接口、媒体下载／转写和 Obsidian 宿主检查的实际覆盖范围。来源包的历史测试、接口数据与真实 Vault 扫描不作为本次证据；24 项本地测试通过也不等于完整视频与宿主流程已通过。

## 已知边界

- 标题与封面的语义筛选由实际查看图片的模型完成，脚本负责证据校验和状态流转，不假装本地关键词分类器能判断教程质量。
- 私密收藏夹需要用户授权的页面或截图；脚本不携带 Cookie、不绕过登录。
- 元数据归档和完整图文笔记是两种明确状态；只有后者才进入完整媒体、语音／画面核对与阅读视图验收。
- 当前用户指令、目标 Vault 的既有习惯和明确排除项优先于历史偏好；单次偶然选择不会自动成为永久规则。
