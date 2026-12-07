# 接口与行为规格说明书 (SPEC)

## 1. 服务配置与环境变量

| 变量名 | 默认值 | 说明 |
| --- | --- | --- |
| `PORT` | `8000` | 容器内 HTTP 监听端口（Compose 映射宿主机 `18703`） |
| `FILTER_DB_PATH` | `/app/var/filter_query.db` | SQLite WAL 词典版本库与检索审计数据库路径 |
| `FILTER_CONFIG_DIR` | `/app/configs` | 默认词典 `filter_defaults.json` 与策略 `filter_policies.json` 目录 |
| `FILTER_SAMPLE_DIR` | `/app/sample_data` | SKU 目录与示例查询目录 |

## 2. CLI 子命令契约

- `python3 -m membrane_filter_query.cli demo`
  - 使用隔离临时 WAL 数据库加载 `sample_data/lab_queries.json`，顺序执行改写、热生效发布 `v2`、验证三模块 `config_hash` 同步、执行版本回滚并导出审计快照，输出 JSON。
- `python3 -m membrane_filter_query.cli degraded`
  - 加载 `sample_data/dirty_filter_inputs.json`，验证非滤膜耗材 OOD 拒识、空白串防护、大孔径向除菌级反向放宽拦截、混合全角上标字节 Offset 对齐与未知溶剂提示，输出 JSON。
- `python3 -m membrane_filter_query.cli rewrite-query --query "<text>" [--top-k 5] [--db-path <path>]`
  - 对单条检索词执行完整 5 阶段流水线并写入审计记录。
- `python3 -m membrane_filter_query.cli hot-release --version <ver> --payload-file <json> [--expected-revision N] [--rollback]`
  - 执行词典版本发布或回滚，输出 `HotReleaseReceipt` JSON。

## 3. HTTP REST 接口契约

### `GET /healthz`
返回服务健康状态、当前 `active_revision`、`active_version`、`config_hash` 与 `module_hashes`。

### `POST /api/v1/filter/rewrite`
请求体：
```json
{
  "query": "０．２２μｍ 混纤 MCE 针头滤器 25mm 过滤阿西酮",
  "top_k": 5,
  "explicit_solvents": [],
  "expected_config_hash": null
}
```
- 若传入过期 `expected_config_hash`，返回 `409 Conflict`。
- 正常返回 `200 OK`，包含 `tokens`、`compatibility`、`rewrites`、`swell_inhibition`、`ranking` 与 `trail_event_id`。

### `POST /api/v1/filter/dict/release`
请求体：
```json
{
  "version": "dict-2026.12.05-v2",
  "expected_revision": 1,
  "author": "lab_maintainer",
  "changelog": "add acetic anhydride rule",
  "payload": { "...": "..." }
}
```
- 乐观锁冲突返回 `409 Conflict`；结构校验失败或重复版本号返回 `400 Bad Request`；成功返回 `200 OK` 与 `receipt`。

### `POST /api/v1/filter/dict/rollback`
请求体：
```json
{
  "target_version": "dict-2026.12.01-v1",
  "expected_revision": 2
}
```
- 目标版本不存在返回 `404 Not Found`；乐观锁冲突返回 `409 Conflict`；成功返回 `200 OK`。

### `GET /api/v1/filter/trail/recent?limit=20`
返回 `summary`、`entries` 审计列表以及当前各模块 `module_hashes`。
