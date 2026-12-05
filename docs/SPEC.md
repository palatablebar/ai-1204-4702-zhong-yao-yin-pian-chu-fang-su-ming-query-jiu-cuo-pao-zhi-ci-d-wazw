# 架构契约与数据规范（SPEC）

## 1. 模块依赖拓扑（无环 DAG）

系统严格遵守单向无环依赖，跨模块仅允许导入对方公开契约（`contracts.py`）与服务门面（`service.py`），禁止穿透私有实现文件：

- `core/pharmacopoeia_store.py`：SQLite WAL 基础设施层（不依赖任何业务模块）
- `core/revision_version.py`：版号语义排序（数字段按数值比较，R10 晚于 R2），纯标准库
- `M1 script_cleaner`：独立叶模块（仅依赖标准库）
- `M3 release_window`：独立叶模块（仅依赖 `core`）
- `M2 materia_dict` → `core`, `M1`
- `M4 dosage_parser` → `M1`, `M2`
- `M5 conflict_resolver` → `core`, `M2`, `M3`, `M4(contracts)`
- `M6 fallback_router` → `core`, `M2`, `M3`, `M4`, `M5`
- `M7 dispense_audit` → `core`, `M3`, `M6`
- `M8 revision_replay` → `M7`（回放归因 / 状态驱动改判 / 护栏换版门面，编排 M3+M6+M7）

## 2. SQLite WAL 持久化表结构与版本传播

状态库默认开启 `PRAGMA journal_mode=WAL` 与 `PRAGMA synchronous=NORMAL`，包含 8 张核心表：

| 表名 | 职责 | 关键字段 |
| --- | --- | --- |
| `dictionary_revisions` | 炮制词典版本与半开时间窗 | `revision_id`, `effective_from`, `effective_to`, `status`, `is_active`, `conflict_flag` |
| `materia_entries` | 药典饮片正名与炮制允许集 | `herb_code`, `canonical_name`, `plant_part`, `default_method`, `allowed_methods_json`, `toxic_raw` |
| `alias_edges` | 俗名等价类无向边集合 | `term_a`, `term_b`, `source_tag` |
| `banned_aliases` | 分版本生效的禁用混淆别称表 | `alias`, `risk_level`, `notice_id`, `suggested_canonical`, `introduced_in_revision`, `active` |
| `conflict_rules` | 多规则优先级裁决表 | `rule_id`, `tier`, `priority`, `match_term`, `match_method`, `action`, `revision_scope` |
| `state_meta` | 当前激活版本、世代号与全局状态指纹 | `active_revision_id`, `generation_seq`, `state_fingerprint` |
| `rewrite_cache` | 按查询哈希与状态指纹键控的改写缓存 | `cache_key`, `query_hash`, `revision_id`, `state_fingerprint`, `status`, `invalidated_at` |
| `dispense_audits` | 处方改写审计单与禁用别名拦截单 | `ticket_id`, `raw_query`, `orig_span_json`, `route_status`, `intercepted_flag`, `cache_status`, `document_status`, `rejudge_state`, `current_verdict_json` |
| `audit_evidence` | 审方存证不可变流水（只追加）：回放归因、改判、单据状态流转、换版闸门 | `evidence_id`, `ticket_id`, `evidence_type`, `revision_id`, `candidate_revision_id`, `attribution_status`, `policy_decision`, `reason_code`, `payload_json`, `created_at` |

`dispense_audits.document_status` 单据状态机取值：`AUDITED`（审方完成待调剂，可自动改判）、`PENDING_DISPENSE`（待调剂）、`IN_DISPENSING`（已进调剂，保留原判）、`DISPENSED`（调剂完成终态，保留原判）、`INTERCEPTED`（已签发拦截单，安全锁定）、`MANUAL_REVIEW`（人工审方，仅建议）。旧库由 `_migrate_dispense_audit_columns` 幂等补列。

### 跨模块换版传播协议

当 `release_window` 切换激活版本，或 `materia_dict` 新增/更新禁用别名与俗名边，或 `conflict_resolver` 更新裁决规则时：
1. `PharmacopoeiaStore.bump_state_generation` 在同一事务中递增 `generation_seq`，并对激活版本、禁用表、规则集、词条集计算确定性 SHA-256 `state_fingerprint`。
2. 事务内将 `rewrite_cache` 中所有 `status='VALID'` 且指纹不等的记录原子标记为 `status='INVALIDATED'`。
3. 下游 `conflict_resolver`、`fallback_router`、`dispense_audit` 在下次请求读取最新快照与指纹，自动跳过陈旧缓存并重新计算，结果标记 `cache_status="INVALIDATED_RECOMPUTED"`。

## 3. 核心业务路由状态码

- `ROUTE_OK`：成功归并为合法药典正名与合规炮制规格。
- `ROUTE_BLOCKED_BANNED_ALIAS`：命中当前版本禁用混淆别名，阻断调剂并签发 `BannedAliasInterceptOrder`。
- `ROUTE_DEGRADED_NO_MATCH`：词典未收录且束搜索无合法候选，安全退化不触发 0/0 异常。
- `ROUTE_DEGRADED_EMPTY_QUERY`：剥离空白、标点与括号注记后检索词为空。
- `ROUTE_DEGRADED_LOW_CONFIDENCE`：首位候选概率低于置信度阈值，退化转人工审方。

## 4. HTTP 接口契约

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| `GET` | `/healthz` | 返回服务健康状态、SQLite WAL 模式、当前激活版本与状态指纹 |
| `GET` | `/routes` | 返回全部已注册 HTTP 路由清单 |
| `GET` | `/api/revisions` | 查询词典版本列表、时间窗重叠冲突及可选 `?at=<ISO8601>` 边界裁决 |
| `POST` | `/api/revisions/activate` | 纯激活指针切换：只改 `active_revision_id`/`is_active` 并传播世代与缓存失效；**窗口重叠不阻断**（重叠仅随报告返回），`allow_draft=true` 可激活草案 |
| `POST` | `/api/revisions/replay`（别名 `POST /api/audits/replay`） | 回放 `dispense_audits` 中全部历史审方单，按记录版本/单据时间窗逐单归因，返回 `ReplayReport` 与逐单 `ReplayAttribution`，归因写入 `audit_evidence` |
| `POST` | `/api/revisions/promote`（别名 `/api/revisions/switch-with-replay`、`/api/revisions/guarded-activate`） | 护栏换版：候选与现行窗口重叠或回放存在 `UNATTRIBUTABLE` 单据时返回 `409` 与结构化 `blocking_reasons`，激活版本保持上一版；护栏通过才执行激活并写 `SWITCH_GATE_PASSED` 存证 |
| `POST` | `/api/query` | 执行处方清洗、束搜索归一、规则裁决并落库审计单 |
| `POST` | `/api/banned-aliases` | 动态录入或更新禁用别名通告并立即传播缓存失效 |
| `GET` | `/api/audits` | 按 `limit` / `intercepted_only` / `revision_id` 查询审计单与拦截单 |
| `GET` | `/api/audits/evidence` | 按 `ticket_id` / `evidence_type` / `limit` 查询审方存证流水 |
| `POST` | `/api/audits/reconcile` | 对比 `from_revision` 与 `to_revision` 下的处方影响变化清单 |
| `POST` | `/api/audits/rejudge` | 规则更新后对历史旧单状态驱动重判：`AUDITED/PENDING_DISPENSE` 变化即应用改判（`REJUDGED_APPLIED` + `current_verdict`，原始审计行不可变）；`IN_DISPENSING/DISPENSED/INTERCEPTED` 保留原判（`ORIGINAL_KEPT`）；`MANUAL_REVIEW` 仅存证建议；改判与归因全部写 `audit_evidence` |
| `POST` | `/api/audits/status`（别名 `/api/audits/update-status`） | 流转单据状态，校验状态机合法跃迁，非法流转返回 `400`，流转写 `TICKET_STATUS_TRANSITION` 存证 |

### 5. 版号语义比较与回放归因协议

- 版号比较统一走 `core/revision_version.py`：数字段（年份、`R` 后序列号）按整数比较，文本段忽略大小写，保证 `CP-2025-R10 > CP-2025-R2`；禁用别名继承（`introduced_in_revision <= active`）与重叠裁决的同起始时间 tiebreak 均使用该键，禁止再用字符串字典序。
- 归因优先级：审方单落库时记录且仍注册的 `revision_id`（请求时实际生效版本，人工激活可与时间窗日程独立）→ 按 `created_at` 半开窗唯一 `RESOLVED` → 否则 `UNATTRIBUTABLE`（无窗 / 重叠歧义 / 版本未注册）。
- 回放与重判均以 `revision_override` + `use_cache=False` 绕过改写缓存，不污染缓存、不改变当前激活版本；在线查询与下游召回排序始终读取 `state_meta.active_revision_id` 对应的实际生效版本快照。
