# 系统设计文档 · 实验滤膜孔径材质查询改写与耐溶词典热生效（`membrane_filter_query`）

## 1. 系统定位与架构概览

- **领域**：AI/ML - 搜索与推荐
- **核心机制**：围绕实验滤膜孔径/材质检索词改写与耐溶词典热生效，实现 UTF-8 字节级对齐切分、全序耐受规则矩阵、Tarjan 俗名破环与防除菌反向放宽束搜索、溶胀禁配单生成、极值平移 Softmax 与自由能 OOD 门控，以及 SQLite WAL 乐观锁热发布联动三模块缓存失效。
- **使用者与场景**：分析实验员与实验室试剂耗材检索系统在混写检索词、强酸/酮/酯溶胀风险及耐溶词典热更新并发发布下保持准确改写与化学安全裁决。
- **业务对象与输出**：对象：分析实验员滤膜孔径材质检索词与耐溶词典热生效版本；结果：材质孔径规范化改写集与溶胀失效禁配单
- **运行与存储基线**：零第三方运行时依赖；持久化采用本地 SQLite WAL 事务与原子 JSON 快照写入，支持只读目录挂载下自动回退临时运行目录。

## 2. 子系统职责与模块边界

各功能子系统采用物理子包隔离，仅通过公开契约（`contracts.py` / `service.py` / `__init__.py`）交互，模块依赖保持严格有向无环图（DAG）。

| 子系统 | 核心职责 | 调用入口 | 关键源码 | 对应测试 |
| --- | --- | --- | --- | --- |
| 孔径材质分词 | 切分混写孔径/目数/直径与材质并输出 UTF-8 字节 Offset | `POST /api/v1/filter/rewrite` | `src/membrane_filter_query/pore_size_tokenizer/contracts.py` `src/membrane_filter_query/pore_size_tokenizer/micron_lexer.py` `src/membrane_filter_query/pore_size_tokenizer/service.py` | `tests/test_pore_size_tokenizer.py` |
| 材质耐溶规整 | 依据显式优先级裁决材质与酸/酮/酯耐受结论 | `POST /api/v1/filter/rewrite` | `src/membrane_filter_query/polymer_compat_norm/contracts.py` `src/membrane_filter_query/polymer_compat_norm/solvent_matrix.py` `src/membrane_filter_query/polymer_compat_norm/service.py` | `tests/test_polymer_compat_norm.py` |
| 溶剂俗名图与束搜索 | Tarjan 破环并运行受限束搜索防除菌级错代 | `POST /api/v1/filter/rewrite` | `src/membrane_filter_query/solvent_alias_net/contracts.py` `src/membrane_filter_query/solvent_alias_net/alias_lattice.py` `src/membrane_filter_query/solvent_alias_net/service.py` | `tests/test_solvent_alias_net.py` |
| 溶胀失效禁配阻断 | 拦截溶胀/溶解材质并生成替代材质禁配单 | `POST /api/v1/filter/rewrite` | `src/membrane_filter_query/acid_swell_blocker/contracts.py` `src/membrane_filter_query/acid_swell_blocker/swell_guard.py` `src/membrane_filter_query/acid_swell_blocker/service.py` | `tests/test_acid_swell_blocker.py` |
| 滤膜精排与 OOD 拒识 | 计算极值平移 Softmax 概率并对非滤膜耗材执行能量拒识 | `POST /api/v1/filter/rewrite` | `src/membrane_filter_query/filtrate_rank_scorer/contracts.py` `src/membrane_filter_query/filtrate_rank_scorer/filtrate_ranker.py` `src/membrane_filter_query/filtrate_rank_scorer/service.py` | `tests/test_filtrate_rank_scorer.py` |
| 耐溶词典热生效发布 | 通过 WAL 乐观锁发布/回滚词典并广播配置哈希 | `POST /api/v1/filter/dict/release` | `src/membrane_filter_query/filter_dict_release/contracts.py` `src/membrane_filter_query/filter_dict_release/release_vault.py` `src/membrane_filter_query/filter_dict_release/service.py` | `tests/test_filter_dict_release.py` |
| 检索审计与快照导出 | 记录版本绑定审计轨迹并原子导出 JSON 快照 | `GET /api/v1/filter/trail/recent` | `src/membrane_filter_query/filter_query_trail/contracts.py` `src/membrane_filter_query/filter_query_trail/trail_journal.py` `src/membrane_filter_query/filter_query_trail/service.py` | `tests/test_filter_query_trail.py` |

### 模块调用关系


```text
core/filter_wal_store.py (SQLite WAL + BEGIN IMMEDIATE CAS + atomic_write_json)
▲
├── M1: pore_size_tokenizer
├── M2: polymer_compat_norm -> M1.contracts
├── M3: solvent_alias_net -> M1.contracts, M2.contracts
├── M4: acid_swell_blocker -> M1..M3.contracts
├── M5: filtrate_rank_scorer -> M1..M4.contracts
├── M7: filter_query_trail -> core, M1, M4, M5.contracts
└── M6: filter_dict_release -> core, M3.service, M4.service, M7.service
```


## 3. 边界条件与可靠性设计

下表汇总系统在数值计算、时间窗口、并发版本、数据隔离及状态同步等关键边界上的工程保护策略：

| 边界场景 | 异常风险与背景 | 工程实现方案 | 代码位置 | 验证测试 |
| --- | --- | --- | --- | --- |
| 规则优先级冲突仲裁 | 多条材质耐受规则同时命中同一溶剂类别；直觉处理易导致：依赖列表书写顺序覆盖导致结果随配置顺序变化 | 定义显式全序键并规范化重排规则列表 | `src/membrane_filter_query/polymer_compat_norm/solvent_matrix.py:38` | `tests/test_polymer_compat_norm.py::TestPolymerCompatNorm::test_rule_order_invariance` |
| 同义图与依赖环路检测 | 热更新溶剂俗名边集存在双向或多跳环；直觉处理易导致：递归或直接展开死循环或丢弃标准词 | 运行 Tarjan SCC 破环坍缩为无环 DAG | `src/membrane_filter_query/solvent_alias_net/alias_lattice.py:11` | `tests/test_solvent_alias_net.py::TestSolventAliasNet::test_tarjan_cycle_condensation` |
| 并发更新乐观锁冲突拦截 | 多操作员并发发布耐溶词典版本发生覆盖；直觉处理易导致：后提交静默覆写先提交的新规则 | 采用 SQLite WAL BEGIN IMMEDIATE 加 active_revision CAS 拦截 | `src/membrane_filter_query/core/filter_wal_store.py:218` | `tests/test_filter_dict_release.py::TestFilterDictRelease::test_optimistic_lock_collision` |
| 极端得分数值溢出稳定性 | 极值 Logits 达到 ±500 至 ±1200；直觉处理易导致：直接求指数发生 OverflowError 或 NaN | 按局部最大值平移后再求指数并归一化 | `src/membrane_filter_query/filtrate_rank_scorer/filtrate_ranker.py:16` | `tests/test_filtrate_rank_scorer.py::TestFiltrateRankScorer::test_shifted_softmax_extreme_logits` |
| 置信度校准与分布外拒识 | 检索离心管/吸头等非滤膜耗材；直觉处理易导致：强制排序并高置信返回错误滤器 SKU | 计算 Helmholtz 自由能并结合信号门限触发 OOD 拒识 | `src/membrane_filter_query/filtrate_rank_scorer/filtrate_ranker.py:170` | `tests/test_filtrate_rank_scorer.py::TestFiltrateRankScorer::test_energy_ood_rejection` |
| 多字节混排与偏移映射保真 | 全角数字/上标与希腊字母 μ/µ 混写；直觉处理易导致：归一化后切片回原文发生字节 Offset 错位 | 逐字符建立归一化到原始字符与 UTF-8 字节起止表 | `src/membrane_filter_query/pore_size_tokenizer/micron_lexer.py:170` | `tests/test_pore_size_tokenizer.py::TestPoreSizeTokenizer::test_byte_offset_multibyte_fullwidth` |
| 束搜索预算与合法序列约束 | 大孔径 0.45μm 查询夹带除菌级 0.22μm 词；直觉处理易导致：束搜索向 0.22μm 反向放宽导致错误替换 | 在束搜索转移门限处硬性裁剪跨除菌边界改写并记录原因码 | `src/membrane_filter_query/solvent_alias_net/alias_lattice.py:161` | `tests/test_solvent_alias_net.py::TestSolventAliasNet::test_beam_search_blocks_sterile_reverse_relaxation` |
| 版本与参数变更缓存自动失效 | 热生效发布或回滚后下游继续命中旧缓存；直觉处理易导致：别名展开与溶胀阻断仍返回旧版词典结论 | 发布与回滚即时向 M3/M4/M7 广播 config_hash 并清空旧缓存，同时刷新 M1 词法表 | `src/membrane_filter_query/filter_dict_release/service.py:33` | `tests/test_end_to_end.py::TestEndToEnd::test_hot_release_config_hash_propagation` |
| 请求级同版规则束（并发不混版） | 词典热发布与在途检索并发；各模块共享单例并被逐模块热替换，一次查询可能前半段用 v1 别名/分族、后半段用 v2 禁配；SKU 索引全量重建又无法随发布瞬间切换 | 入口读取一次激活状态，按 `config_hash` 编译不可变 `RuleBundle`（词法别名/分族表/相容规则/除菌边界/禁配规则/排序参数/共享索引），全流水线绑定同一束；注册表按哈希缓存，发布只新增束 | `src/membrane_filter_query/rule_bundle.py`、`src/membrane_filter_query/server.py:97` | `tests/test_versioned_rule_release.py::TestVersionedRuleRetrieval::test_concurrent_queries_during_releases_never_mix_versions` |
| 新俗称原文识别与分族/边界随版 | 新溶剂俗称只存在于发布载荷，旧词法表不识别；分族注册表与除菌边界在服务构造时固化，发布后相容与榜单仍用旧族/旧边界 | 请求束内词法表直接由发布载荷构建；载荷 `solvent_families`/`solvent_family_rules` 合并进版本化族注册表；`sterile_boundary_um` 同时注入束搜索守卫与精排器 | `src/membrane_filter_query/polymer_compat_norm/solvent_matrix.py`、`src/membrane_filter_query/rule_bundle.py` | `tests/test_versioned_rule_release.py::test_new_colloquial_alias_recognized_from_raw_text`、`test_released_sterile_boundary_drives_alias_guard_and_ranker` |
| 全候选禁配后的安全替材召回 | 新禁配挡掉全部原候选甚至首个替代时，仅做罚分的旧榜单会让禁用材质回榜，且替代回退可能盲目重加已被新规则封禁的材质 | 召回计划对目录与规则中的全材质执行同版相容+溶胀校验，产出硬禁用集与经验证替材序；精排硬过滤禁用材质出榜，替材加权并回填 `recalled_sku_ids` | `src/membrane_filter_query/filtrate_rank_scorer/filtrate_ranker.py:152`、`src/membrane_filter_query/rule_bundle.py:249` | `tests/test_versioned_rule_release.py::TestVersionedRuleRetrieval::test_all_originals_blocked_recalls_verified_substitutes_no_ban_leak` |

## 4. 核心不变式与一致性约束

- **版本与缓存一致性**：每次策略、词典、特征契约或权限配置发生发布或回滚，均生成确定性配置指纹并同步失效关联子系统缓存。
- **并发写原子性**：所有状态切换均在 SQLite WAL 事务内执行版本校验与原子落盘，过期提交直接拒绝并保留错误码。
- **数值与边界稳定性**：概率归一化、方差归约与空集指标计算均经过极端值保护，确保无 `NaN` / `Inf` 或除零异常。

## 5. 运行边界与非目标范围

- 本系统定位为单机离线自足的检索/推荐核心引擎（CLI + 标准库 HTTP 服务），不依赖外部消息队列、分布式向量库或第三方 Python 运行时包。
- 持久化状态默认写入本地 SQLite WAL 数据库与原子 JSON 快照文件；容器部署支持纯标准库跨架构（`arm64` / `amd64`）无网运行。
