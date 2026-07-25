# MAS Production Blog Scenario

> 状态：**BLOCKED (`required_tools_unsupported`)**。

这个目录保留约 2 万字中文 MAS 技术博客的未来目标契约，但当前不是可运行的验收场景。
它要求可证明地执行 `search.web` 和 `image.generate`；现有 `ToolExecution` ledger
只能证明调用事实，不能单独授权任务质量通过。

## 当前阻断行为

```bash
bash examples/scenarios/mas-production-blog/run_scenario.sh
```

脚本会在进入 HydraMind runtime 前退出：

- exit code：`3`
- reason：`required_tools_unsupported`
- 不创建 session、artifact、trace 或 evidence package

这是有意的 fail-closed 行为。不得通过以下方式让场景“恢复运行”：

- 从 `goal_spec.json` 删除 `required_tools`；
- 只依赖 prompt 要求模型自报已调用工具；
- 从 trace 文本或 ledger 成功状态重建质量授权；
- 给 gate 增加特殊场景分支或默认 PASS。

## 未来目标契约（非当前能力、非验收）

在 typed required-effect contract 和 evaluator 落地后，这个场景才可以重新启用。未来验收至少应同时证明：

1. `search.web` 与 `image.generate` 的 required effects 具有类型化 contract、identity 和覆盖结果；
2. `blog/mas-production-blog.md` 位于 artifact root 内并满足 `quality_contract.json`；
3. semantic rubric 结果带完整 provider/model/usage/trace provenance；
4. required-effect、deterministic quality 或 semantic proof 任一缺失时，GateResult 为非授权状态；
5. 证据包仅投影已经提交的 Control 事实，不参与授权。

当前 `goal_spec.json` 中的非空 `required_tools` 被保留，用来表达尚未实现的需求，
不是一个可传给 CLI 并获得通过的配置。

## 文件说明

- `goal_spec.json`：未来目标与未满足的 required-effect 需求。
- `quality_contract.json`：artifact 与 semantic 质量要求。
- `run_scenario.sh`：当前 fail-fast guard；不会调用 HydraMind。
- `evidence_collector.py`：历史/未来证据投影工具；当前 blocked 场景不会产生可收集 session。
