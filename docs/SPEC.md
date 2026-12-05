# 架构契约与数据规范（SPEC）

## 1. 模块依赖拓扑（无环 DAG）

系统严格遵守单向无环依赖，跨模块仅允许导入对方公开契约（`contracts.py`）与服务门面（`service.py`），禁止穿透私有实现文件：

- `core/pharmacopoeia_store.py`：SQLite WAL 基础设施层（不依赖任何业务模块）
- `M1 script_cleaner`：独立叶模块（仅依赖标准库）
- `M3 release_window`：独立叶模块（仅依赖 `core`）
- `M2 materia_dict` → `core`, `M1`
- `M4 dosage_parser` → `M1`, `M2`
- `M5 conflict_resolver` → `core`, `M2`, `M3`, `M4(contracts)`
- `M6 fallback_router` → `core`, `M2`, `M3`, `M4`, `M5`
- `M7 dispense_audit` → `core`, `M3`, `M6`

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
| `dispense_audits` | 处方改写审计单与禁用别名拦截单 | `ticket_id`, `raw_query`, `orig_span_json`, `route_status`, `intercepted_flag`, `cache_status` |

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
| `POST` | `/api/revisions/activate` | 按 `revision_id` 或 `at` 切换激活版本并返回失效缓存行数 |
| `POST` | `/api/query` | 执行处方清洗、束搜索归一、规则裁决并落库审计单 |
| `POST` | `/api/banned-aliases` | 动态录入或更新禁用别名通告并立即传播缓存失效 |
| `GET` | `/api/audits` | 按 `limit` / `intercepted_only` / `revision_id` 查询审计单与拦截单 |
| `POST` | `/api/audits/reconcile` | 对比 `from_revision` 与 `to_revision` 下的处方影响变化清单 |
