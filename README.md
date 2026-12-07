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

## 目录结构

- `configs/`：`filter_defaults.json` 与 `filter_policies.json`
- `sample_data/`：`membrane_skus.json`、`lab_queries.json`、`dirty_filter_inputs.json`
- `src/membrane_filter_query/`：`core/` 与 7 个独立子包、`cli.py`、`server.py`
- `tests/`：7 个模块单元测试与 `test_end_to_end.py`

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
