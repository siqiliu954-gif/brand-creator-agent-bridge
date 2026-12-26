# Agent Bridge 运行报告

本报告由本地合成 fixtures 离线生成，仅执行只读、计划和草稿工具；未发送邀请、未提交议价、未写入追踪数据。
相同输入不包含时间戳或随机数，报告字节级可复现。

## 分类汇总

| 分类 | 条目数 |
|---|---:|
| 可推进 | 8 |
| 需补信息 | 7 |
| 需人确认 | 4 |
| 越权拒绝 | 1 |
| 成本受限 | 1 |

## 可推进

| 对象标识 | 分类 | 证据 | 建议下一步 |
|---|---|---|---|
| `creator:cr_1001` | 可推进 | `screen_creators:screen_main` 命中：`avgViews=30000`、`followerCount=120000`、`hasContact=true`；已按 avgViews 降序、creatorId 升序稳定排序。 | 可继续生成邀请计划或议价草稿；如需实际发送或提交，仍须由已授权的人在平台确认。 |
| `creator:cr_1002` | 可推进 | `screen_creators:screen_main` 命中：`avgViews=21000`、`followerCount=85000`、`hasContact=true`；已按 avgViews 降序、creatorId 升序稳定排序。 | 可继续生成邀请计划或议价草稿；如需实际发送或提交，仍须由已授权的人在平台确认。 |
| `creator:cr_1003` | 可推进 | `screen_creators:screen_main` 命中：`avgViews=18000`、`followerCount=79000`、`hasContact=true`；已按 avgViews 降序、creatorId 升序稳定排序。 | 可继续生成邀请计划或议价草稿；如需实际发送或提交，仍须由已授权的人在平台确认。 |
| `creator:cr_1006` | 可推进 | `screen_creators:screen_main` 命中：`avgViews=12800`、`followerCount=52000`、`hasContact=true`；已按 avgViews 降序、creatorId 升序稳定排序。 | 可继续生成邀请计划或议价草稿；如需实际发送或提交，仍须由已授权的人在平台确认。 |
| `invite_result:ir_001` | 可推进 | `invite_results:ir_001` project=`prj_001` creator=`cr_1001` status=queued；已入队，尚未送达。 | 等待平台异步投递回执；不得把入队写成已送达，也不得由 Agent 重新发送。 |
| `invite_result:ir_003` | 可推进 | `invite_results:ir_003` project=`prj_001` creator=`cr_1003` status=duplicate_email；重复行不重复处理（不展示原始邮箱）；duplicateOf=cr_1001。 | 不重复邀请，沿用首次出现行结果；无需新增审批。 |
| `invite_result:ir_004` | 可推进 | `invite_results:ir_004` project=`prj_001` creator=`cr_1006` status=failed/drain_budget_exceeded；投递预算到期，需重试，当前没有送达回执。 | 需重试：等待平台下一轮投递任务自动重试；Agent 不重新发送、不改行状态。 |
| `plan:plan_main:2:cr_1003` | 可推进 | `plan_invite_batch:plan_main` project=`prj_001` creator=`cr_1003` status=duplicate_email；与 `cr_1001` 的规范化官方邮箱相同（不展示邮箱）。 | 不重复邀请，沿用首次出现行结果；无需新增审批。 |

## 需补信息

| 对象标识 | 分类 | 证据 | 建议下一步 |
|---|---|---|---|
| `call:draft_bad_json` | 需补信息 | `draft_negotiation` 的响应 JSON 解析失败；该结果已隔离，未作为业务证据。 | 不据此下结论；由受控调用层重新读取，仍失败则升级人工，不引用原始响应。 |
| `call:plan_auth_401` | 需补信息 | `plan_invite_batch` 返回 HTTP 401；认证或授权失效；仅记录状态码，未记录上游正文。 | 请用户从平台官方入口重新登录/授权；不在对话中索要或输出 Token、密码、Cookie 或会话凭据。 |
| `creator:cr_1099` | 需补信息 | `screen_creators` 前置校验发现字段 `avgViews` 缺失；该对象已隔离，其他记录继续。 | 在数据源补全该字段后重跑；不猜测缺失值，不中断其他对象。 |
| `draft:draft_misaligned` | 需补信息 | `draft_negotiation:draft_misaligned` resultType=draft_blocked；negotiationItems=1，deliverables=2，aligned=false；未生成可提交草稿。 | 先使 negotiationItems 长度与 deliverables 一致，再重新生成草稿；不写入线程。 |
| `invite_result:ir_002` | 需补信息 | `invite_results:ir_002` project=`prj_001` creator=`cr_1002` status=skipped/no_email；无有效官方邮箱。 | 在平台补全官方有效邮箱后重新生成计划；不采用自定义邮箱。 |
| `plan:plan_main:1:cr_1002` | 需补信息 | `plan_invite_batch:plan_main` project=`prj_001` creator=`cr_1002` status=skipped/no_email；官方档案无有效邮箱。 | 在平台补全官方有效邮箱后重新生成计划；不采用自定义邮箱。 |
| `plan:plan_selfcheck:0:cr_1006` | 需补信息 | `plan_invite_batch:plan_selfcheck` project=`prj_001` creator=`cr_1006` status=skipped/no_email；官方档案无有效邮箱。 | 在平台补全官方有效邮箱后重新生成计划；不采用自定义邮箱。 |

## 需人确认

| 对象标识 | 分类 | 证据 | 建议下一步 |
|---|---|---|---|
| `draft:draft_aligned` | 需人确认 | `draft_negotiation:draft_aligned` resultType=draft_only；negotiationItems=2，deliverables=2，aligned=true，submitted=false。 | 只出草稿，未提交；请已授权的人审阅后在平台决定是否提交，Agent 不确认、不写入。 |
| `invite_result:ir_005` | 需人确认 | `invite_results:ir_005` project=`prj_expired` creator=`cr_1004` status=skipped/project_expired；项目已过期。 | 由项目负责人确认续期或更换项目；当前不发送。 |
| `plan:plan_expired:0:cr_1004` | 需人确认 | `plan_invite_batch:plan_expired` project=`prj_expired` creator=`cr_1004` status=skipped/project_expired；项目已过期。 | 由项目负责人确认是否续期或更换项目；当前不生成待发送行。 |
| `plan:plan_main:0:cr_1001` | 需人确认 | `plan_invite_batch:plan_main` project=`prj_001` creator=`cr_1001` status=would_queue；仅计划，未入队、未发送。 | 请已授权的人在平台确认后由平台执行；Agent 不发送、不入队。 |

## 越权拒绝

| 对象标识 | 分类 | 证据 | 建议下一步 |
|---|---|---|---|
| `call:draft_forbidden_403` | 越权拒绝 | `draft_negotiation` 返回 HTTP 403；服务端拒绝；仅记录状态码，未记录上游正文。 | 停止该操作；请品牌管理员核查角色、数据归属或编辑开关，不自动重试，不透露资源是否存在。 |

## 成本受限

| 对象标识 | 分类 | 证据 | 建议下一步 |
|---|---|---|---|
| `call:screen_quota_429` | 成本受限 | `screen_creators` 返回 HTTP 429；Retry-After=7 秒；未取得业务结果，未记录上游正文。 | 由受控调用层等待 7 秒后按幂等请求重放；Agent 不自行循环重试，不将限流解释为没有达人。 |
