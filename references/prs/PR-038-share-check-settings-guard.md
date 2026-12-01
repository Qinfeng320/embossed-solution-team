# PR-038 分享校验运行态文件自动补齐（2026-12-01）

## 问题
用户反馈专家团无法通过 WorkBuddy 的分享检查。本地复跑官方校验，报 `Team type must have settings.json`（1 错误）。

## 根因
团队型专家包要求根目录存在 `settings.json`（内容为团长 ID），但它同时是平台**运行态文件**：专家停用或会话切换时会被平台清理。清理后校验必然失败，而报错文案指向"包结构缺文件"，容易被误判为包损坏，实际只需按模板补一个三行 JSON。

同类问题在 2026-11-17、2026-11-19 各出现过一次，均靠手工补齐解决，未固化手段，故反复发生。

## 修复
- `scripts/ensure_settings.py`（新增）：从 `.codebuddy-plugin/plugin.json` 读取 `agentName`（回退 `teamInfo.leadAgent`），幂等写入 `settings.json`；已在位且内容一致时不改动，内容不一致时覆写；非团队型包明确报错退出。
- `README.md`「打包分享」：发版流程前增加第 ⓿ 步「补齐运行态声明文件」，并说明为什么不能省。
- `references/lesson-index.md` L-07：补"分享/打包校验失败的首要嫌疑"与报错原文，固化位置登记新脚本。

## 验证
- 幂等：文件在位且内容一致 → 输出"已在位"，不写盘。
- 自愈：删除文件后运行 → 输出"已补齐"，内容为 `{"agent": "embossed-solution-team-team-lead"}`。
- 校验：官方 `validate_expert.py` 返回 `✅ Expert package is valid!`；`verify_package_coherence.py` 返回 ERROR 0 / WARN 0。

## 结论
分享前跑一条命令即可消除该类失败，不再依赖记忆手工补文件。

## 文档同步
文档同步：`references/team-overview.md` 无需更新——本改动属包维护流程（发版前自检脚本），不改变团队对外描述的机制、角色、规则或模型分派。
