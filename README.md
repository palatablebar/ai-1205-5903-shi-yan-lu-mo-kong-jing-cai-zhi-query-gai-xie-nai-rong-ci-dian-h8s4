> 本地环境准备见 [RUNNING.md](RUNNING.md)。当前执行环境不提供 Docker，不要先尝试 `docker compose`。

# 实验滤膜孔径材质查询改写与耐溶词典热生效 (`membrane-filter-query`)

纯 Python 3.11 标准库实现的实验室微孔滤膜检索改写、化学耐受规则裁决、溶胀失效禁配单生成与耐溶词典热生效服务。

## 核心能力

- **孔径/材质/溶剂字节级分词 (`pore_size_tokenizer`)**：切分 `0.22μm`、`0.45um`、`400目`、`1.0×10⁻⁷m`、`13mm/25mm/33mm/47mm` 与全角/上标/希腊字母混写词，精确保持 UTF-8 字节级与字符级 Offset 映射。
- **材质耐溶优先级矩阵 (`polymer_compat_norm`)**：对 PTFE、PVDF、Nylon66、PES、MCE、CA 与强酸、酮、酯、极性非质子溶剂建立显式 `(priority, specificity, rule_id)` 全序规范，规则乱序或反转加载结果保持严格一致。
- **溶剂俗名图破环与受限束搜索 (`solvent_alias_net`)**：基于 Tarjan SCC 对溶剂俗名环（如 `丙酮 <-> 阿西酮 <-> dmk <-> acetone`）进行强连通分量收缩；受限束搜索禁止 `0.45μm` 等大孔径向 `0.22μm` 除菌级反向放宽错代，并绑定 `config_hash`。
- **溶胀失效禁配单 (`acid_swell_blocker`)**：输出溶胀率、析出物风险与安全替代材质（如 MCE 过滤酮类自动拦截并改写至 PTFE），随热生效词典同步刷新。
- **极值平移 Softmax 与能量 OOD 拒识 (`filtrate_rank_scorer`)**：对 `±500` 及更高极端 logits 稳定归一，利用 Helmholtz 自由能对离心管、移液器吸头等非滤膜耗材执行 OOD 拒识。
- **WAL 乐观锁热生效与多模块联动 (`filter_dict_release`, `filter_query_trail`)**：基于 SQLite WAL + `BEGIN IMMEDIATE` 实现版本乐观锁发布与回滚，同步广播 `config_hash` 驱动下游缓存立即失效，并支持原子 JSON 快照导出。
- **请求级同版规则束 (`rule_bundle`)**：每次检索在入口读取一次激活版本并取得按 `config_hash` 编译的不可变 `RuleBundle`（分词别名、溶剂分族、相容规则、除菌边界、禁配规则、排序参数与 SKU 索引），全流水线只使用这一版规则；热发布只让后续请求编译新束，在途请求继续使用旧束，并发检索不会跨版本混用。SKU 索引只解析一次并由各版本束共享，规则切换即时生效、全量索引重建另行切换。响应顶层与 `compatibility`/`rewrites`/`swell_inhibition`/`ranking` 各段均绑定同一 `config_hash`。
- **新俗称原文识别与分族/边界随版重算**：发布载荷中的新 `solvent_aliases`（如 `醋酐`）立即进入请求束的字节级词法表，直接从查询原文识别，无需另传 `explicit_solvents`；载荷支持 `solvent_families`（`编码 -> 族`）或 `solvent_family_rules`（`族 -> 编码/俗称列表`）热更新溶剂分族，相容裁决按新分族重算；载荷 `sterile_boundary_um`（或策略 `sterile_threshold_um`）同时驱动束搜索除菌边界裁剪与精排分层罚分，榜单与新版除菌边界一致。
- **全候选禁配后的安全替材召回**：当新版禁配/相容规则把查询材质全部挡掉（含连首个推荐替代也被新规则封禁的情形），召回计划对目录与规则全量材质做同版安全校验，把经验证的安全替材纳入召回与排序（`ranking.recall_expansion_triggered`、`replacement_polymers`、`recalled_sku_ids`、`recall` 段），并对 `banned_polymers` 执行榜单硬过滤——禁用材质只参与能量标定，绝不回榜。

## 目录结构

- `configs/`：`filter_defaults.json` 与 `filter_policies.json`
- `sample_data/`：`membrane_skus.json`、`lab_queries.json`、`dirty_filter_inputs.json`
- `src/membrane_filter_query/`：`core/` 与 7 个独立子包、`rule_bundle.py`（请求级同版规则束与安全召回计划）、`cli.py`、`server.py`
- `tests/`：7 个模块单元测试、`test_end_to_end.py` 与 `test_versioned_rule_release.py`（同版规则束、原文俗称识别、分族/边界随版、替材召回与并发一致性）

## 快速运行

```bash
# 运行全部单元测试
PYTHONPATH=src python3 -m unittest discover -s tests -p "test_*.py" -v

# 运行演示与异常降级样例
PYTHONPATH=src python3 -m membrane_filter_query.cli demo
PYTHONPATH=src python3 -m membrane_filter_query.cli degraded

# 改写单条实验查询
PYTHONPATH=src python3 -m membrane_filter_query.cli rewrite-query --query "０．２２μｍ 混纤 MCE 25mm 过滤阿西酮"

# 启动标准库 HTTP API 服务（默认端口 8000，Compose 映射宿主机 18703）
PYTHONPATH=src python3 -m membrane_filter_query.server --host 0.0.0.0 --port 8000
```

## HTTP API 路由

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| `GET` | `/healthz` | 服务健康状态与多模块 `config_hash` 同步状态 |
| `GET` | `/routes` | 路由清单 |
| `POST` | `/api/v1/filter/rewrite` | 滤膜孔径材质改写、禁配单生成与 SKU 排序 |
| `POST` | `/api/v1/filter/dict/release` | 耐溶词典热生效发布（WAL CAS 乐观锁） |
| `POST` | `/api/v1/filter/dict/rollback` | 回滚至历史词典版本并联动缓存失效 |
| `GET` | `/api/v1/filter/trail/recent` | 最近检索审计轨迹与统计 |
