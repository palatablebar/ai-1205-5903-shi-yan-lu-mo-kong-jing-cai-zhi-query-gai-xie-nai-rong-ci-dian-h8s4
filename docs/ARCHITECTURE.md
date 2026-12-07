# 架构与核心设计 · 实验滤膜孔径材质查询改写与耐溶词典热生效 (`membrane-filter-query`)

- **运行栈**：Python 3.11 标准库（CLI + HTTP JSON API + SQLite WAL）
- **核心机制**：围绕实验滤膜孔径/材质检索词改写与耐溶词典热生效，实现 UTF-8 字节级对齐切分、全序耐受规则矩阵、Tarjan 俗名破环与防除菌反向放宽束搜索、溶胀禁配单生成、极值平移 Softmax 与自由能 OOD 门控，以及 SQLite WAL 乐观锁热发布联动三模块缓存失效。
- **业务场景**：分析实验员与实验室试剂耗材检索系统在混写检索词、强酸/酮/酯溶胀风险及耐溶词典热更新并发发布下保持准确改写与化学安全裁决。

## 子系统与模块边界

| 子系统 | 核心职责 | 核心源码 | 单元测试 |
| --- | --- | --- | --- |
| `孔径材质分词` | 切分混写孔径/目数/直径与材质并输出 UTF-8 字节 Offset | `src/membrane_filter_query/pore_size_tokenizer/contracts.py` `src/membrane_filter_query/pore_size_tokenizer/micron_lexer.py` `src/membrane_filter_query/pore_size_tokenizer/service.py` | `tests/test_pore_size_tokenizer.py` |
| `材质耐溶规整` | 依据显式优先级裁决材质与酸/酮/酯耐受结论 | `src/membrane_filter_query/polymer_compat_norm/contracts.py` `src/membrane_filter_query/polymer_compat_norm/solvent_matrix.py` `src/membrane_filter_query/polymer_compat_norm/service.py` | `tests/test_polymer_compat_norm.py` |
| `溶剂俗名图与束搜索` | Tarjan 破环并运行受限束搜索防除菌级错代 | `src/membrane_filter_query/solvent_alias_net/contracts.py` `src/membrane_filter_query/solvent_alias_net/alias_lattice.py` `src/membrane_filter_query/solvent_alias_net/service.py` | `tests/test_solvent_alias_net.py` |
| `溶胀失效禁配阻断` | 拦截溶胀/溶解材质并生成替代材质禁配单 | `src/membrane_filter_query/acid_swell_blocker/contracts.py` `src/membrane_filter_query/acid_swell_blocker/swell_guard.py` `src/membrane_filter_query/acid_swell_blocker/service.py` | `tests/test_acid_swell_blocker.py` |
| `滤膜精排与 OOD 拒识` | 计算极值平移 Softmax 概率并对非滤膜耗材执行能量拒识 | `src/membrane_filter_query/filtrate_rank_scorer/contracts.py` `src/membrane_filter_query/filtrate_rank_scorer/filtrate_ranker.py` `src/membrane_filter_query/filtrate_rank_scorer/service.py` | `tests/test_filtrate_rank_scorer.py` |
| `耐溶词典热生效发布` | 通过 WAL 乐观锁发布/回滚词典并广播配置哈希 | `src/membrane_filter_query/filter_dict_release/contracts.py` `src/membrane_filter_query/filter_dict_release/release_vault.py` `src/membrane_filter_query/filter_dict_release/service.py` | `tests/test_filter_dict_release.py` |
| `检索审计与快照导出` | 记录版本绑定审计轨迹并原子导出 JSON 快照 | `src/membrane_filter_query/filter_query_trail/contracts.py` `src/membrane_filter_query/filter_query_trail/trail_journal.py` `src/membrane_filter_query/filter_query_trail/service.py` | `tests/test_filter_query_trail.py` |

## 关键工程约束与不变量

| 约束编号 | 边界场景与工程实现 | 实现位置 | 回归测试 |
| --- | --- | --- | --- |
| INV-01 | 多条材质耐受规则同时命中同一溶剂类别：定义显式全序键并规范化重排规则列表 | `src/membrane_filter_query/polymer_compat_norm/solvent_matrix.py:38` | `tests/test_polymer_compat_norm.py::TestPolymerCompatNorm::test_rule_order_invariance` |
| INV-02 | 热更新溶剂俗名边集存在双向或多跳环：运行 Tarjan SCC 破环坍缩为无环 DAG | `src/membrane_filter_query/solvent_alias_net/alias_lattice.py:11` | `tests/test_solvent_alias_net.py::TestSolventAliasNet::test_tarjan_cycle_condensation` |
| INV-03 | 多操作员并发发布耐溶词典版本发生覆盖：采用 SQLite WAL BEGIN IMMEDIATE 加 active_revision CAS 拦截 | `src/membrane_filter_query/core/filter_wal_store.py:218` | `tests/test_filter_dict_release.py::TestFilterDictRelease::test_optimistic_lock_collision` |
| INV-04 | 极值 Logits 达到 ±500 至 ±1200：按局部最大值平移后再求指数并归一化 | `src/membrane_filter_query/filtrate_rank_scorer/filtrate_ranker.py:16` | `tests/test_filtrate_rank_scorer.py::TestFiltrateRankScorer::test_shifted_softmax_extreme_logits` |
| INV-05 | 检索离心管/吸头等非滤膜耗材：计算 Helmholtz 自由能并结合信号门限触发 OOD 拒识 | `src/membrane_filter_query/filtrate_rank_scorer/filtrate_ranker.py:170` | `tests/test_filtrate_rank_scorer.py::TestFiltrateRankScorer::test_energy_ood_rejection` |
| INV-06 | 全角数字/上标与希腊字母 μ/µ 混写：逐字符建立归一化到原始字符与 UTF-8 字节起止表 | `src/membrane_filter_query/pore_size_tokenizer/micron_lexer.py:170` | `tests/test_pore_size_tokenizer.py::TestPoreSizeTokenizer::test_byte_offset_multibyte_fullwidth` |
| INV-07 | 大孔径 0.45μm 查询夹带除菌级 0.22μm 词：在束搜索转移门限处硬性裁剪跨除菌边界改写并记录原因码 | `src/membrane_filter_query/solvent_alias_net/alias_lattice.py:161` | `tests/test_solvent_alias_net.py::TestSolventAliasNet::test_beam_search_blocks_sterile_reverse_relaxation` |
| INV-08 | 热生效发布或回滚后下游继续命中旧缓存：发布与回滚即时向 M3/M4/M7 广播 config_hash 并清空旧缓存 | `src/membrane_filter_query/filter_dict_release/service.py:33` | `tests/test_end_to_end.py::TestEndToEnd::test_hot_release_config_hash_propagation` |
