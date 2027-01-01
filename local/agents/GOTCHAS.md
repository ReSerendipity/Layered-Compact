# GOTCHAS（坑点台账）

> 本文件由自进化协议维护：每次踩坑 / 修 bug 后追加到表尾，不删不改历史行。
> 路径优先 `local/agents/GOTCHAS.md`；存量 `docs/agents/GOTCHAS.md` 视为历史分片。
> 不得写密钥 / token / 口令 / 连接串；限制级内容只写指路，不摘正文。

| # | 坑点标题 | 触发场景 | 现象/报错 | 正确做法 | 首次发现日期 |
|---|---|---|---|---|---|
| 1 | 治理审查补齐：台账初始化 | 三个 tool 仓治理欠账补齐（本地 agent 上下文 + README 公开装修） | 根 `AGENTS.md`、`local/agents/` 台账缺失；`.gitignore` 未覆盖 `data/`、`runtimes/` | 按 `.github/governance/templates/` 骨架补齐；`.gitignore` 先确认无跟踪内容再补规则；README 只做增量编辑 | 2026-12-14 |
