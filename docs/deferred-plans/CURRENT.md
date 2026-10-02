# Current Deferred Plan

- Deferred Plan ID: DP-20260815-001
- Title: Debate Protocol Independent Evolution
- Status: active
- Scope Tags: mas, orchestration, protocol, centralized
- Topic Tags: debate, decentralized, hybrid, centralized, coordinator
- Plan Kinds: feature, fix

## Goal
- 将 Debate 作为独立协作治理模型演进，不再与当前 centralized hub-and-spoke 执行主线共用隐式 topology、调度和完成语义。

## Why Not Now
- 当前版本必须先闭合合理的 centralized hub-and-spoke；Debate 若要成立，需要独立定义参与者通信、寻址、轮次或终止、仲裁及恢复 contract，现在扩展会把中央化纠偏重新膨胀为调度平台。

## Do Not
- 不得把 Debate、peer debate 或 DEBATE/BROADCAST 作为 supported behavior 或治理语义纳入 PLAN-20260809-001 的 centralized 实现 contract；仅允许 capability omit/reject 的去耦动作。
- 不得把当前固定 round-robin、全 transcript 可见或 fixed rounds 行为包装成 centralized、decentralized 或 hybrid 的兼容语义。
- 不得为 Debate 预建通用 routing DSL、scheduler framework、registry、manifest、outbox、第二 durable state 或 provider FSM。

## Allowed Now
- 当前 centralized 主线可对 DEBATE/BROADCAST fail closed 或明确标记 unsupported，但不得顺手实现 Debate。
- 可保留轻量、独立、非执行性的 Debate 设计边界和代码避免扩张约束。
- static broadcast/pipeline 可作为显式 recipe 保留，不因此宣称支持 decentralized/hybrid。

## Reopen Trigger
- centralized hub-and-spoke 已实现并通过独立 acceptance，且 owner 明确选择启动 Debate 专项计划。
- 独立 execution contract 已定义通信权限、assignment/return、termination/arbitration、durable binding 与 crash/resume 语义。

## Source
- docs\deferred-plans\active\DP-20260815-001.md
