# 项目深度与模块登记

- 项目名称：中药饮片处方俗名查询纠错与炮制词典换版引擎（`herb_term_search`）
- 领域：AI/ML - 搜索与推荐
- 子方向：查询改写与词典版本生效
- 规模：精简
- 形态：纯后端（CLI + 标准库 HTTP API，零第三方依赖）
- 主业务对象：饮片处方检索词 → 炮制规格归一查询与禁用别名拦截单

## 功能模块

| 编号 | 模块名称 | 核心职责 | 核心文件 | 独立测试 |
| --- | --- | --- | --- | --- |
| M1 | 处方文本清洗 (`script_cleaner`) | 繁简/异体/全半角清洗、括号注记剥离与字符级 Offset 映射还原 | `src/herb_term_search/script_cleaner/contracts.py` `src/herb_term_search/script_cleaner/normalizer.py` `src/herb_term_search/script_cleaner/service.py` | `tests/test_script_cleaner.py` |
| M2 | 药典俗名归并词典 (`materia_dict`) | 顺序无关并查集等价类归并（固定药典正名代表元）与分版本禁用混淆别称表 | `src/herb_term_search/materia_dict/contracts.py` `src/herb_term_search/materia_dict/lexicon_index.py` `src/herb_term_search/materia_dict/service.py` | `tests/test_materia_dict.py` |
| M3 | 词典换版时间窗 (`release_window`) | 半开时间窗 `[start, end)` 生效裁决、重叠冲突检测与激活世代切换 | `src/herb_term_search/release_window/contracts.py` `src/herb_term_search/release_window/window_scheduler.py` `src/herb_term_search/release_window/service.py` | `tests/test_release_window.py` |
| M4 | 工艺克重与束搜索 (`dosage_parser`) | 炮制工艺与克重联合抽取、受控束搜索长度归一化、非法工艺掩码与环阻断 | `src/herb_term_search/dosage_parser/contracts.py` `src/herb_term_search/dosage_parser/beam_decoder.py` `src/herb_term_search/dosage_parser/service.py` | `tests/test_dosage_parser.py` |
| M5 | 规则冲突裁决 (`conflict_resolver`) | 多条俗名映射与禁忌规则显式优先级全序裁决（规则顺序无关）与归因报告 | `src/herb_term_search/conflict_resolver/contracts.py` `src/herb_term_search/conflict_resolver/priority_arbiter.py` `src/herb_term_search/conflict_resolver/service.py` | `tests/test_conflict_resolver.py` |
| M6 | 稳定打分与退化路由 (`fallback_router`) | 数值稳定 Softmax/LogSumExp 打分、无命中/空候选防 0/0 安全退化与换版缓存失效 | `src/herb_term_search/fallback_router/contracts.py` `src/herb_term_search/fallback_router/scoring_router.py` `src/herb_term_search/fallback_router/service.py` | `tests/test_fallback_router.py` |
| M7 | 处方改写审计对账 (`dispense_audit`) | 改写审计留痕、结构化禁用别名拦截单生成、双版本换版影响对账、历史回放归因、单据状态驱动改判与审方存证 | `src/herb_term_search/dispense_audit/contracts.py` `src/herb_term_search/dispense_audit/audit_ledger.py` `src/herb_term_search/dispense_audit/replay_engine.py` `src/herb_term_search/dispense_audit/service.py` | `tests/test_dispense_audit.py` `tests/test_requirements_acceptance.py` |
| M8 | 换版回放治理门面 (`revision_replay`) | 统一门面 `RevisionReplayService`：历史审方回放、状态驱动重判、重叠/归因护栏换版、存证查询；兼容 `(audit)` 与 `(store, router, window)` 两种接线 | `src/herb_term_search/revision_replay/service.py` | `tests/test_requirements_acceptance.py` |
| 基础 | 版号语义排序 (`core/revision_version`) | 数字段按数值比较的版号键与继承判定，根治字符串比较让 R10 早于 R2 | `src/herb_term_search/core/revision_version.py` | `tests/test_requirements_acceptance.py` |

## 陷阱登记

| 编号 | 陷阱场景 | 解决机制 | 处理位置 | 测试 |
| --- | --- | --- | --- | --- |
| TRAP-19 | 多条俗名与禁忌规则同时命中同一饮片，规则顺序变化导致裁决漂移 | 按 `(-安全层级, -优先级, -特异度, rule_id)` 全序排序裁决并输出确定性归因链 | `src/herb_term_search/conflict_resolver/priority_arbiter.py` | `tests/test_conflict_resolver.py::TestConflictResolver::test_rule_order_invariance_across_shuffled_permutations_trap19` |
| TRAP-22 | 同一饮片多地方俗名等价类归并，输入顺序变化导致代表元漂移 | 并查集按 `(非药典标志, herb_code, canonical_name)` 确定唯一代表元并在分量内固化 | `src/herb_term_search/materia_dict/lexicon_index.py` | `tests/test_materia_dict.py::TestMateriaDict::test_equivalence_class_representative_invariant_under_shuffled_edges_trap22` |
| TRAP-25 | 炮制词典版本生效时间窗边界空洞、双生效与重叠冲突漏检 | 严格采用半开区间 `[effective_from, effective_to)` 裁决，相邻边界无重叠，重叠区间标 `OVERLAP_CONFLICT` | `src/herb_term_search/release_window/window_scheduler.py` | `tests/test_release_window.py::TestReleaseWindow::test_half_open_boundary_exact_switch_zero_gap_zero_overlap_trap25` |
| TRAP-31 | 候选打分 Softmax/LogSumExp 在极端正负 Logits 下溢出或产生 NaN/Inf | 最大值平移 LogSumExp 与截断指数稳定 Softmax，拒绝非有限输入并保证概率和为 1 | `src/herb_term_search/fallback_router/scoring_router.py` | `tests/test_fallback_router.py::TestFallbackRouter::test_extreme_logits_softmax_and_logsumexp_numerically_stable_trap31` |
| TRAP-43 | 无命中处方或空候选集/空正样本集触发 0/0 异常或隐式 NaN | 路由输出显式退化状态码（`ROUTE_DEGRADED_NO_MATCH` 等），评测器显式返回 `NO_POSITIVES`/`EMPTY_BOTH` | `src/herb_term_search/fallback_router/scoring_router.py` | `tests/test_fallback_router.py::TestFallbackRouter::test_zero_candidate_and_empty_positive_safe_degradation_trap43` |
| TRAP-45 | 含异体字、全角符号、零宽字符、兼容单位扩张与括号注记的处方词 Offset 漂移 | 单趟字符流维护每字符原始 `[orig_start, orig_end)` 映射，确保任意清洗子串精确反切原串 | `src/herb_term_search/script_cleaner/normalizer.py` | `tests/test_script_cleaner.py::TestScriptCleaner::test_traditional_and_variant_normalization_preserves_exact_slice_trap45` |
| TRAP-49 | 处方纠错束搜索偏向短串、生成非法炮制工艺或陷入编辑循环 | 引入 Wu 长度归一化因子、按药材基原/毒性施加 `-inf` 非法工艺掩码与 `visited_terms` 环阻断 | `src/herb_term_search/dosage_parser/beam_decoder.py` | `tests/test_dosage_parser.py::TestDosageParser::test_illegal_processing_transition_masked_for_leaf_herb_trap49` |
| TRAP-54 | 炮制词典换版或禁用别名表变更后命中陈旧改写缓存 | SQLite WAL 写入自动递增 `generation_seq` 并重算 `state_fingerprint`，将旧缓存置 `INVALIDATED` 触发重算 | `src/herb_term_search/fallback_router/service.py` `src/herb_term_search/core/pharmacopoeia_store.py` | `tests/test_fallback_router.py::TestFallbackRouter::test_revision_switch_invalidates_stale_rewrite_cache_trap54` |
| TRAP-55 | 版号文本比较使 `CP-2025-R10` 字典序早于 `CP-2025-R2`，分版本禁令继承与重叠裁决取错版本 | `core/revision_version.py` 数字段按整数比较的语义排序键，`lexicon_index.revision_applies_to` 与 `window_scheduler` tiebreak 全部改用语义比较 | `src/herb_term_search/core/revision_version.py` `src/herb_term_search/materia_dict/lexicon_index.py` `src/herb_term_search/release_window/window_scheduler.py` | `tests/test_requirements_acceptance.py::TestSemanticRevisionVersioning::test_r10_is_not_earlier_than_r2_under_semantic_compare` |
| TRAP-56 | 换版评估只跑临时探针查询，已落库的历史审方单没有参与回放，归因缺失 | `DispenseAuditService.replay_historical_tickets` 装载全部 `dispense_audits`，逐单按记录版本/时间窗归因并重放，归因写 `audit_evidence` | `src/herb_term_search/dispense_audit/service.py` `src/herb_term_search/dispense_audit/replay_engine.py` | `tests/test_requirements_acceptance.py::TestHistoricalReplayAttribution::test_stored_historical_tickets_participate_in_replay_with_attribution_evidence` |
| TRAP-57 | 规则更新后对旧单一刀切停版或批量改写，破坏已进调剂/已有拦截单的业务与安全凭证 | 单据状态机裁决：`AUDITED/PENDING_DISPENSE` 才应用改判；`IN_DISPENSING/DISPENSED/INTERCEPTED` 保留原判仅影子重判；`MANUAL_REVIEW` 仅建议；原始审计行不可变，改判挂 `current_verdict` 并写存证 | `src/herb_term_search/dispense_audit/replay_engine.py` `src/herb_term_search/dispense_audit/service.py` | `tests/test_requirements_acceptance.py::TestStatusDrivenRejudge` |
| TRAP-58 | 候选版本与现行版本窗口重叠、或历史回放无法归因时仍切换，造成双生效/归因断裂 | `guarded_activate_revision` 先做重叠半开区间检查与全量归因检查，任一失败即不调用激活、保留上一版并返回 `BlockingReason` 列表与 409；纯激活入口 `/api/revisions/activate` 仍只改指针、重叠可切 | `src/herb_term_search/dispense_audit/service.py` `src/herb_term_search/server.py` | `tests/test_requirements_acceptance.py::TestGuardedSwitchOverlap` `tests/test_requirements_acceptance.py::TestHistoricalReplayAttribution::test_unattributable_replay_blocks_gate_and_keeps_previous_version` |
| TRAP-59 | 改判与归因不留痕、下游召回排序仍按旧版数据 | 新增 append-only `audit_evidence` 表记录 `REPLAY_ATTRIBUTION/REJUDGEMENT/TICKET_STATUS_TRANSITION/SWITCH_GATE_*`；回放/重判以版本覆盖绕过缓存，在线路由与打分始终跟随 `active_revision_id` 语义生效版本 | `src/herb_term_search/core/pharmacopoeia_store.py` `src/herb_term_search/dispense_audit/service.py` | `tests/test_requirements_acceptance.py::TestGuardedSwitchOverlap::test_clean_history_adjacent_candidate_promotes_and_downstream_follows_effective_rev` |
