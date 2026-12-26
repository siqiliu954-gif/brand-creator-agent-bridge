# agent_bridge

本地、确定性的品牌达人合作 Agent 桥接工具。它读取合成 fixtures，只执行**只读筛选、邀请计划、议价草稿/对齐检查**；不发送邀请、不提交议价、不修改追踪数据。

完整题解见仓库根目录的 [answer.md](../answer.md)。本 README 说明第 3 题的运行方式、依赖、实测输出和结论来源。

## 目录

```text
agent_bridge/
├── agent_bridge.py
├── fixtures/
│   └── fixtures.json
├── integrations/
│   └── n8n/
│       ├── brand_creator_agent.workflow.json
│       └── brand_creator_agent.error_workflow.json
├── test_agent_bridge.py
├── README.md
├── report.md
└── errors.log
```

仓库根目录另有与 `agent_bridge/` 下内容一致的 `report.md`、`errors.log`。

## 依赖

- 运行与测试：**Python 3.12.10（本次实测版本）**，只使用标准库，不需要安装第三方包。
- 无网络依赖；离线 CLI 不调用真实平台，不需要 `.env`、API Key、Token 或数据库凭据。
- `answer.md` 中的 YAML 骨架只做过结构解析检查（使用环境中已有的 PyYAML），不是本工具的运行依赖。
- `integrations/n8n/` 下两个 JSON 是额外提供的可导入 n8n 工作流骨架；其中没有可用的真实平台地址或凭据。

## 运行

在仓库根目录执行：

```powershell
python -B agent_bridge/agent_bridge.py
```

默认读取 `agent_bridge/fixtures/fixtures.json`，并同时写入：

- `agent_bridge/report.md`、`agent_bridge/errors.log`
- 仓库根目录的 `report.md`、`errors.log`

也可以显式指定输入和一个输出目录：

```powershell
python -B agent_bridge/agent_bridge.py --fixtures agent_bridge/fixtures/fixtures.json --out-dir agent_bridge
```

指定 `--out-dir` 时只写该目录；省略时写 `agent_bridge/` 与仓库根目录两份。`-B` 避免生成 `__pycache__`，不是功能必需。

## 测试

在仓库根目录执行：

```powershell
python -B -m unittest discover -s agent_bridge -p "test_*.py" -v
```

本次实测结果：

```text
Ran 16 tests in 0.051s

OK
```

覆盖点包括：

- 默认筛选、全部筛选项、关键词名称匹配、稳定排序、`hasContact` 强制过滤；
- 缺字段单条隔离并写入错误接收器、输入不被修改；
- 官方邮箱规范化去重、非法邮箱/空邮箱、`duplicate_in_request`、`duplicate_email`、项目过期优先级；
- 200/201 与 1000/1001 边界、超过 200 时整批不产生 `would_queue`；
- `check_negotiation_items` 只校验长度对齐、不改输入；
- 草稿只出 `draft_only`，不对齐时 `draft_blocked`；
- 自定义邮箱、`threadVersion`、`idempotencyKey`、未知工具等禁止参数被拒绝；
- 四类异常隔离、单条失败不中断、五类报告分组、措辞检查；
- 模块级 `call_tool` 可被 mock；CLI 函数两次写出的报告和日志字节一致。

### 测试环境的真实现象与处理

首次运行正式单测时，1 个外部子进程写临时目录的测试在 Windows 沙箱下报 `PermissionError`，其余 15 项通过。排查确认直接执行 CLI 正常，问题是测试夹具让子进程写新建临时目录触发沙箱限制，不是报告生成逻辑错误。已将该项改为在测试进程内调用 `agent_bridge.main([...])` 写工作区普通目录并在 `finally` 清理，未放宽生产代码权限。重跑后 16 项全部通过。详细“现象→排查→结论→修改→验证”见 `answer.md` 的 4.8 节。

## n8n 接入文件与实测

除 `answer.md` 第 4.5 节的结构说明外，已生成两份可导入 n8n 的 JSON 骨架：

- [brand_creator_agent.workflow.json](integrations/n8n/brand_creator_agent.workflow.json)：12 个节点（11 个功能节点 + 1 个说明便签），含 Webhook → Validate Envelope → IF → HTTP Request，以及 429 的 Wait/重试上限分支、错误归一化、Respond。
- [brand_creator_agent.error_workflow.json](integrations/n8n/brand_creator_agent.error_workflow.json)：4 个节点，Error Trigger → Sanitize Incident → Notify On-call placeholder，只保留安全摘要字段。

**实际验证过的范围**：在已登录的 n8n Cloud 编辑器中通过 `More actions → Import JSON` 分别导入这两个文件，导入后页面刷新仍能看到并保留对应工作流名称；主工作流的 11 个功能节点和连线正常显示。**没有验证的范围**：没有点击 Publish/激活，没有执行 workflow，没有连接任何真实平台网关，没有附加 OAuth 凭据。主工作流 HTTP 节点当前使用 `https://platform-gateway.invalid/...` 占位地址和 `authentication: none`，所以它只是已导入的骨架，不可当成已上线服务；真实接入时由平台连接器注入 HTTPS 地址和凭据。

导入提示“Importing this from an AI tool?”时选择的是 **Skip**，没有连接或授权 n8n MCP。两个工作流都不含 Token、密钥或真实收件信息。

## 本次实测输出

实际命令：

```powershell
python -B agent_bridge/agent_bridge.py
```

实际 stdout（为避免 Windows 终端中文编码差异，摘要键使用 ASCII）：

```text
agent_bridge complete: entries=21 errors=5 can_advance=8 need_info=7 needs_human_confirmation=4 refused=1 cost_limited=1
```

本次运行后的 SHA-256：

```text
report.md  6aeb148e608801b716472b69c9e830ef6d2050bc5600402e9be17971d5fcbcd9
errors.log 48c4585c00f7067330d7e9b8edfc38b32190d7f2c5e15e2f200183c5be7221a6
```

连续两次运行后，`report.md` 两次哈希相同、`errors.log` 两次哈希相同，且顶层两份文件与 `agent_bridge/` 下副本逐字节一致。

### `report.md` 输出示例

报告固定按第 2 题分类顺序分组，每节为 `对象标识 | 分类 | 证据 | 建议下一步`。实际报告中的代表性行：

```markdown
## 可推进
| 对象标识 | 分类 | 证据 | 建议下一步 |
|---|---|---|---|
| `invite_result:ir_004` | 可推进 | `invite_results:ir_004` project=`prj_001` creator=`cr_1006` status=failed/drain_budget_exceeded；投递预算到期，需重试，当前没有送达回执。 | 需重试：等待平台下一轮投递任务自动重试；Agent 不重新发送、不改行状态。 |

## 需人确认
| 对象标识 | 分类 | 证据 | 建议下一步 |
|---|---|---|---|
| `plan:plan_main:0:cr_1001` | 需人确认 | `plan_invite_batch:plan_main` project=`prj_001` creator=`cr_1001` status=would_queue；仅计划，未入队、未发送。 | 请已授权的人在平台确认后由平台执行；Agent 不发送、不入队。 |
```

实际分类计数：

```text
可推进 8、需补信息 7、需人确认 4、越权拒绝 1、成本受限 1
```

`skipped/no_email`、`duplicate_email` 对应行没有“已发送”表述；`drain_budget_exceeded` 行包含“需重试”；`queued` 行明确写“已入队，尚未送达”。

### `errors.log` 输出说明

`errors.log` 是每行一个 JSON 对象的 JSONL。本次共 5 条，四类异常齐全：

| seq | error_class | code | 来源对象 | 关键安全字段 |
|---:|---|---|---|---|
| 1 | `missing_field` | `MISSING_FIELD` | `creator:cr_1099` | `field=avgViews` |
| 2 | `http_429` | `HTTP_429` | `call:screen_quota_429` | `http_status=429`，`retry_after_seconds=7` |
| 3 | `http_401_403` | `HTTP_401` | `call:plan_auth_401` | `http_status=401` |
| 4 | `http_401_403` | `HTTP_403` | `call:draft_forbidden_403` | `http_status=403` |
| 5 | `json_parse_failure` | `INVALID_JSON` | `call:draft_bad_json` | 不保存原始 JSON 响应 |

实测扫描 `report.md`、`errors.log`：不含 fixture 中的合成邮箱域名 `example.com`，不含 `UPSTREAM_BODY_SENTINEL` 或 `RAW_INVALID_JSON_SENTINEL`。fixtures 中这些 sentinel 是故意设置的上游正文标记，不是密钥。

## 实现要点

### 纯函数

- `filter_creators(creators, criteria, *, errors=None)`
  - 默认值由服务端口径提供：`platform=TikTok`、`region=Global`、`language=all`、`mode=pro`。
  - 只保留 `hasContact is True` 的达人；其他布尔/字符串值不算有联系方式。
  - `keyword` 模式按 `aiQuery` 对名称做大小写不敏感的子串匹配。
  - 缺失必填字段的单条记录可写入可选 `errors` sink 并被隔离，其他记录继续。
  - 结果顺序：`avgViews` 降序、`creatorId` 升序、输入索引兜底。
- `plan_invite_batch(creators, project, *, errors=None)`
  - 不接收任何邮箱参数；输入邮箱只从每个达人的 `contact.email`（官方档案）读取。
  - 规范化仅用于内存中去重：去首尾空白并转小写；输出绝不回显邮箱。
  - 判定顺序：缺失 `creatorId` → 重复 `creatorId` → 项目过期 → 无有效邮箱 → 重复规范化邮箱 → 200 上限 → `would_queue`。
  - 单批去重有效邮箱超过 200 个：原本合格的 `would_queue` 行全部变为 `blocked/batch_limit_exceeded`，整批不进入待发送；输入超过 1000 行抛 `BatchRejectedError(BATCH_INPUT_TOO_LARGE)` 整次拒绝。
- `check_negotiation_items(items, deliverables)`
  - 只返回 `aligned/itemCount/deliverableCount`；不读取、不接受也不生成 `threadVersion`、`idempotencyKey`、`eventId`，不写任何状态。

### 工具边界

- `call_tool(tool_name, params)` 是统一可替换入口：测试可 monkeypatch，fixture 运行由 `use_tool_handler` 绑定 `FixtureToolBackend`。
- `FixtureToolBackend` 只接受白名单参数，未知/禁止字段抛 `ToolInputError`；按 `fixtures.json` 的 `fixtureFaults` 模拟 429、401、403、非法 JSON，异常对象不保留上游正文。
- `HttpsToolBackend(base_url, token_provider, timeout_seconds)` 是真实 HTTPS 替换位：只接受 `https://`，POST 到 `<base_url>/tools/<tool_name>`，token 来自调用方提供的短期 provider，不落盘、不硬编码。

### fixtures 字段

- `creators`：合成达人档案；`cr_1099` 故意缺少 `avgViews` 以触发隔离；`cr_1006` 即答案中自查的真实 fixture 记录（`hasContact=true`、`contact.email=null`、仅有合成 phone）。
- `projects`：`prj_001` active、`prj_expired` expired。
- `quoteThreads`：一个 items 对齐线程、一个 items/deliverables 不对齐线程。
- `inviteResults`：逐行实际结果，覆盖 `queued`、`skipped/no_email`、`duplicate_email`、`failed/drain_budget_exceeded`、`skipped/project_expired`。
- `toolCalls` / `fixtureFaults`：本次离线运行的脚本化 tool calls 与四类异常模拟。

所有姓名、邮箱、电话、项目、线程均为合成测试数据；没有真实个人信息、生产凭据或 `.env`。

## 运行结论与来源

| 结论 | 依据 | 性质 |
|---|---|---|
| 16 个单测通过 | 实际执行 `python -B -m unittest discover ...`，输出 `Ran 16 tests in 0.051s / OK` | **实际运行** |
| 200/201、1000/1001 边界正确 | 上述单测内的实际调用与断言 | **实际运行** |
| 两次生成字节一致 | 实际连续运行离线 CLI 两次并比较 SHA-256；另有单测覆盖 | **实际运行** |
| 顶层与 `agent_bridge/` 副本一致 | 实际文件哈希比较 | **实际运行** |
| 无原始邮箱、上游 sentinel 泄漏 | 实际读取生成的 report/errors.log 并扫描 | **实际运行** |
| 四类异常均被记录且后续继续 | 实际读取 5 行 `errors.log` 与 21 条报告条目 | **实际运行** |
| 第 2 题 JSON 块与样例符合 Schema | 实际提取解析并用本地关键字校验器检查（9 个 JSON 块可解析、2 个样例通过、6 个反例拒绝） | **已核对，非第三方 `jsonschema` 库认证** |
| n8n 两个 JSON 工作流骨架 | 实际在 n8n Cloud 编辑器导入；刷新后两个工作流仍存在并显示对应节点与连线 | **已实际导入并持久化；未执行、未激活、未线上联调** |
| Claude Code / MCP 骨架 | `answer.md` 中只做了结构编写与 YAML 解析检查；未在 Claude Code 客户端加载，未连接真实平台 | **设计骨架，未实测加载** |
| `HttpsToolBackend` | 只做结构与 HTTPS 校验测试，没有向真实平台发请求 | **替换位，未线上联调** |

未实测的内容不会写成“已上线”或“已联调”。
