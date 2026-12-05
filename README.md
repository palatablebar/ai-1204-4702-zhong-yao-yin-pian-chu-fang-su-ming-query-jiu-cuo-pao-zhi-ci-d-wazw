> 本地环境准备见 [RUNNING.md](RUNNING.md)。当前执行环境不提供 Docker，不要先尝试 `docker compose`。

# 中药饮片处方俗名查询纠错与炮制词典换版引擎 (`herb_term_search`)

面向医院药房审方检索与饮片调剂系统的纯 Python 3.11 标准库工程，将非规范中药饮片处方检索词（含繁体异体字、地方俗名、全角符号、炮制工艺前缀、传统克重与煎煮注记）归并为药典正名与合法炮制规格查询，并在命中马兜铃酸/剧毒混淆别名时自动生成禁用别名拦截审计单。

## 核心能力与架构

系统采用 7 个物理隔离的业务子包（无环 DAG，跨模块仅通过 `contracts.py` / `service.py` 衔接），共享底层 SQLite WAL 状态库 `src/herb_term_search/core/pharmacopoeia_store.py`：

1. **M1 `script_cleaner`**：繁简/药典异体字/全半角与兼容单位清洗，单趟构建精确字符级 Offset 映射，确保任意清洗子串可反切片回原处方文本。
2. **M2 `materia_dict`**：基于顺序无关并查集（Union-Find）归并地方俗名等价类，恒定选取药典正名作为代表元，并维护分版本生效的禁用混淆别称表。
3. **M3 `release_window`**：炮制词典半开生效时间窗 `[effective_from, effective_to)` 裁决、重叠冲突检测（`OVERLAP_CONFLICT`）与激活世代切换。
4. **M4 `dosage_parser`**：炮制工艺（炒/炙/煅/制等）与克重单位（g/克/钱/两/mg/kg）联合抽取，叠加带 Wu 长度归一化、非法工艺硬掩码与编辑环阻断的受控束搜索解码器。
5. **M5 `conflict_resolver`**：多条俗名映射与禁忌规则按显式安全层级、优先级与特异度全序裁决，打乱规则顺序结果与冲突归因链保持一致。
6. **M6 `fallback_router`**：最大值平移 LogSumExp/Softmax 数值稳定打分、无命中/空候选集防 0/0 安全退化路由，以及按 SQLite 状态指纹自动失效重算的改写缓存。
7. **M7 `dispense_audit`**：不可变处方改写审计留痕、结构化禁用别名拦截单（附原处方违规切片坐标）以及双版本换版影响对账报告。

## 快速运行（零第三方依赖）

### 1. 运行全量单元测试

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -p "test_*.py" -v
```

### 2. 运行 CLI 子命令

```bash
# 标准处方归一 + CP-2020-R1 -> CP-2025-R2 词典换版缓存失效演示与对账
PYTHONPATH=src python3 -m herb_term_search.cli demo

# 脏数据与退化处方验证（异体字/零宽符/非法煅制/虚构饮片/禁用别名）
PYTHONPATH=src python3 -m herb_term_search.cli degraded

# 单条处方检索并落库审计单
PYTHONPATH=src python3 -m herb_term_search.cli query --text "蜜炙黃耆 15g（先煎）"

# 按半开时间窗边界时间戳切换词典版本
PYTHONPATH=src python3 -m herb_term_search.cli switch-version --at 2025-07-01T00:00:00Z

# 查询禁用别名拦截单与跨版本对账
PYTHONPATH=src python3 -m herb_term_search.cli audit --intercepted-only --reconcile CP-2020-R1 CP-2025-R2

# 历史审方回放与版本归因（历史审方单全部参与回放，结果入审方存证）
PYTHONPATH=src python3 -m herb_term_search.cli replay

# 规则更新后按单据状态重判旧单（已进调剂/已完成/有拦截单保留原判）
PYTHONPATH=src python3 -m herb_term_search.cli rejudge

# 带护栏换版：候选与现行窗口重叠或回放无法归因时失败并保留上一版
PYTHONPATH=src python3 -m herb_term_search.cli promote --revision CP-2025-R2
```

### 2.1 换版回放、状态驱动改判与护栏切换

- **纯换版入口** `POST /api/revisions/activate`（CLI `switch-version`）只移动激活版本指针并传播世代/缓存失效；时间窗重叠是被检出并上报的数据冲突，不阻断显式激活。
- **语义版号**：`CP-2025-R10` 按数字段晚于 `CP-2025-R2`（`core/revision_version.py`），禁用别名继承与重叠裁决均不再使用字符串比较。
- **回放归因** `POST /api/revisions/replay`（`/api/audits/replay`，CLI `replay`）：回放 `dispense_audits` 历史单，优先归因到落库时实际生效版本，其次按单据时间做半开窗裁决；无法归因的单据显式标记 `UNATTRIBUTABLE`。
- **状态驱动改判** `POST /api/audits/rejudge`（CLI `rejudge`）：`AUDITED/PENDING_DISPENSE` 单据结论变化才应用改判（原始审计行不可变，新结论挂 `current_verdict`）；`IN_DISPENSING/DISPENSED/INTERCEPTED` 由单据状态裁决保留原判；`MANUAL_REVIEW` 仅出建议。状态流转用 `POST /api/audits/status`。
- **护栏换版** `POST /api/revisions/promote`（CLI `promote`）：候选窗与现行窗重叠、或回放存在不可归因单据时返回 `409` 与 `blocking_reasons`，激活版本保持上一版；通过后才激活。
- **审方存证** `GET /api/audits/evidence`：回放归因、改判、状态流转与闸门结果全部追加写入 `audit_evidence`。下游查询/召回/打分始终跟随当前 `active_revision_id` 的生效快照。

### 3. 启动 HTTP API 服务

```bash
PYTHONPATH=src python3 -m herb_term_search.server --host 127.0.0.1 --port 8000
```

或使用 Docker Compose 部署（容器内监听 8000，宿主机映射端口 `18202`）：

```bash
docker compose up --build -d
curl http://127.0.0.1:18202/healthz
curl http://127.0.0.1:18202/routes
```

## 文档索引

- 架构模块表与技术陷阱登记：[docs/DEPTH.md](docs/DEPTH.md)
- 契约规范、SQLite 表结构与 HTTP 接口说明：[docs/SPEC.md](docs/SPEC.md)
