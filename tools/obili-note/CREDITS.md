# 来源与适配

- 来源：用户提供的本地 `ObiliNote_skill` 分享包，内部 skill 名称为 `obili-note`。
- 来源包自述为 `video-to-obsidian-note` 的独立分享副本；包内 manifest 记录创建时间为 `2026-11-11T08:02:06+00:00`。
- 来源 `SKILL.md` 的 SHA-256：`710876d580d7ade09a0b6bb30774a2c87f772e2368976a4634e9d9e08610a249`。

本仓库使用 `tools/obili-note/`，由 `link-skill.sh` 按现有分类层级发现和链接。保留原有脚本、模板、参考图与测试；脚本和资源路径相对于 `SKILL.md` 所在目录，外部转写、浏览器、Obsidian 和 PDF 能力按当前环境选择。补充依赖清单与调用信息，来源作者的风格示例作为可选参考。

测试补充 macOS、Swift 与字体可用性判断，在不具备 OCR 环境时明确跳过该项；原有业务脚本未改动。

偏好默认目录保留为 `~/.config/ObiliNote_skill/`，以兼容来源包；通过 `VIDEO_NOTE_PREFS_HOME` 或 `--store-dir` 可隔离。原包的安装 README 和文件哈希 manifest 未作为运行文件引入，避免继续引用旧安装路径或把修改后的文件当成原始包。

来源包中的历史验收记录不代表当前环境的验证结果。迁移验证范围见 [扩展测试与更新说明](references/extension-verification.md)。
