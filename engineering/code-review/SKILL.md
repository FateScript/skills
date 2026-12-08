---
name: code-review
description: 从一个固定点（commit、branch、tag 或 merge-base）开始，沿两个维度审查变更——Standards（代码是否遵循本仓库已记录的编码标准？）和 Spec（代码是否符合原始 issue/spec 的要求？）。在并行 sub-agent 中运行两项审查，并将结果并列报告。用于用户想要审查 branch、PR、进行中的变更，或要求“review since X”时。
---

沿两个维度审查自用户提供的固定点以来的变更，包括未提交的修改和未跟踪文件：

- **Standards**——代码是否符合本仓库已记录的编码标准？
- **Spec**——代码是否忠实实现了原始 issue / spec？

分别由两个**并行 sub-agent** 审查这两个维度，避免相互影响判断；随后由本技能汇总审查结果。每个 sub-agent 都使用全新的上下文窗口。

issue tracker 应当已经提供给你。如果没有提供 tracker 配置，请让用户运行 `/setup-matt-pocock-skills`。

## 流程

### 1. 锁定固定点

用户指定的任何内容都是固定点——commit SHA、branch 名称、tag、`main`、`HEAD~5` 等。如果用户没有指定，就询问。

一次性确定并记录本次审查使用的命令：`git diff --merge-base <fixed-point>`（从 merge-base 比较到当前工作区，包含已提交、已暂存和未暂存的修改），再用 `git ls-files --others --exclude-standard` 列出未跟踪文件并读取其内容。同时通过 `git log <fixed-point>..HEAD --oneline` 记录 commit 列表。

继续之前，先确认固定点可以解析（`git rev-parse <fixed-point>`），并且 diff 或未跟踪文件列表至少一项非空。发现 ref 无效或两者都为空时，应在此处报告并停止，避免两个 sub-agent 启动后才发现问题。

### 2. 确定规格来源

按以下顺序查找原始 spec：

1. commit message 中的 issue 引用（`#123`、`Closes #45`、GitLab `!67` 等）——按照 tracker 文档中的工作流获取。
2. 用户作为参数传入的路径。
3. `docs/`、`specs/` 或 `.scratch/` 下与 branch 名称或 feature 匹配的 spec 文件。
4. 如果仍未找到，询问用户 spec 在哪里。如果用户表示没有 spec，则跳过 **Spec** sub-agent，并报告“没有可用的 spec”。

### 3. 确定标准来源

搜索仓库中所有说明代码应当如何编写的文件；如果存在 `CODING_STANDARDS.md` 或 `CONTRIBUTING.md`，必须将它们列入来源。

除了仓库自身记录的内容之外，Standards 维度始终还要带上下面的**坏味道基线**——这是一组固定的 Fowler code smells（_Refactoring_，第 3 章），即使仓库没有记录任何标准也适用。它受两条规则约束：

- **以仓库为准。** 已记录的仓库标准始终优先；如果仓库标准明确认可某种会被基线标记的写法，就不要报告该 smell。
- **始终需要判断。** 每一种 smell 都只是带标签的启发式判断（例如 “possible Feature Envy”），绝不是硬性违规；而且与这里的任何标准一样，已经由工具强制检查的内容应当跳过。

每一种 smell 都按“它是什么”→“如何修复”的方式描述；将它们与 diff 对照：

- **Mysterious Name**——函数、变量或类型的名称没有揭示它做什么或保存什么。→ 重命名；如果找不到一个准确的名称，说明设计本身还很模糊。
- **Duplicated Code**——同样的逻辑结构出现在变更中的多个 hunk 或文件里。→ 提取共享结构，并从两处调用。
- **Feature Envy**——某个 method 访问另一个 object 的数据，多于访问自身的数据。→ 将该 method 移到它主要访问的数据所属的对象中。
- **Data Clumps**——同样的几个 field 或 param 总是结伴传递（说明它们适合组成一个 type）。→ 将它们组合成一个 type，再传递该 type。
- **Primitive Obsession**——使用 primitive 或 string 表示一个本应拥有自身 type 的领域概念。→ 为该概念创建一个小型专用 type。
- **Repeated Switches**——针对同一个 type 的相同 `switch`/`if` 级联在变更中反复出现。→ 用 polymorphism 替代，或让两处共用同一个 map。
- **Shotgun Surgery**——一个逻辑变更迫使你在 diff 中分散修改许多文件。→ 将会一起变化的内容聚集到同一个 module 中。
- **Divergent Change**——一个文件或 module 因为多个互不相关的原因而被修改。→ 拆分它，使每个 module 只因一种原因而变化。
- **Speculative Generality**——为 spec 并不需要的需求添加 abstraction、parameter 或 hook。→ 删除它；重新内联，直到真正的需求出现。
- **Message Chains**——调用方依赖了本不该知道的长串 `a.b().c().d()` 导航。→ 将这段遍历隐藏在第一个 object 的某个 method 后面。
- **Middle Man**——某个 class 或 function 的主要作用只是转发调用。→ 删除中间层，直接调用真正的目标。
- **Refused Bequest**——某个 subclass 或 implementer 忽略或覆盖了所继承内容中的大部分。→ 放弃 inheritance，改用 composition。

### 4. 并行启动两个子代理

同时发起两个前台子代理调用，等待两份报告返回后再汇总。

**Standards sub-agent 的 prompt**——包含：

- 完整的 diff 命令、未跟踪文件列表命令和 commit 列表。
- 步骤 3 中找到的 standards-source 文件列表，**再加上完整粘贴的步骤 3 坏味道基线**——sub-agent 无法通过其他方式获得它。
- 任务说明：“按相关文件/hunk 报告：(a) diff 中每一处违反已记录标准的位置，并引用相应标准（文件 + 规则）；(b) 发现的所有基线 smell，写明名称并引用对应 hunk。区分硬性违规与判断性意见——违反已记录标准可以是硬性违规，但基线 smell 始终只是判断性意见，而且已记录的仓库标准优先于基线。跳过工具已经强制检查的内容。控制在 400 字以内。”

**Spec sub-agent 的 prompt**——包含：

- diff 命令、未跟踪文件列表命令和 commit 列表。
- spec 的路径或已获取的内容。
- 任务说明：“报告：(a) spec 要求但缺失或只完成一部分的需求；(b) diff 中未被要求的行为（scope creep）；(c) 看起来已经实现、但实现方式似乎有误的需求。每项发现都要引用对应的 spec 行。控制在 400 字以内。”

如果缺少 spec，就跳过 Spec sub-agent，并在最终报告中说明。

### 5. 汇总

将两份报告分别放在 `## Standards` 和 `## Spec` 标题下，保留原文，或只做少量文字整理。**不要**合并或重新排序发现——两个维度是有意分开的（参见_为什么要分成两个维度_）。

最后用一行总结收尾：每个维度的发现总数，以及该维度内最严重的问题（如果存在）。不要把两个维度的问题混在一起选出一个最严重的问题——维度分离正是为了避免这种重新排序。

## 为什么要分成两个维度

一项变更可能通过其中一个维度，却未通过另一个：

- 代码遵循了所有标准，却实现了错误的内容 → **Standards 通过，Spec 失败。**
- 代码完全按照 issue 的要求实现，却破坏了项目约定 → **Spec 通过，Standards 失败。**

分开报告可防止一个维度掩盖另一个维度的问题。
