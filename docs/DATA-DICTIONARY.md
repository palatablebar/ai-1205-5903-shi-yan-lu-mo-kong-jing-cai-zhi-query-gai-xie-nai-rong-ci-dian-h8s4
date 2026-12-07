# 数据字典与核心表结构 (DATA-DICTIONARY)

## 1. 核心领域字段

| 字段 | 类型 | 说明 | 示例 |
| --- | --- | --- | --- |
| `pore_um` | `float` | 归一化孔径（微米），`0.22`/`0.1` 属除菌级 | `0.22`, `0.45`, `38.0` |
| `diameter_mm` | `float` | 针头滤器或圆片滤膜直径（毫米） | `13.0`, `25.0`, `33.0`, `47.0` |
| `polymer` | `str` | 规范化膜材质代码 | `PTFE`, `PVDF`, `NYLON66`, `PES`, `MCE`, `CA`, `PP` |
| `solvent_code` | `str` | 规范化化学溶剂编码 | `ACETONE`, `DMSO`, `ETHYL_ACETATE`, `HCL_CONC` |
| `solvent_class` | `str` | 溶剂化学类别 | `KETONE`, `STRONG_ACID`, `POLAR_APROTIC`, `ESTER`, `AQUEOUS` |
| `verdict` | `str` | 材质耐受裁决结论 | `COMPATIBLE`, `CONDITIONAL`, `FORBIDDEN` |
| `severity` | `str` | 溶胀禁配严重等级 | `DISSOLVE`, `DEGRADE`, `SWELL` |
| `config_hash` | `str` | 词典版本号与内容规范化 JSON 的 SHA-256 前 24 位摘要 | `a94e8c...` |
| `raw_byte_start` / `raw_byte_end` | `int` | 原始查询 UTF-8 字节序列切片起止偏移 | `0`, `17` |

## 2. SQLite WAL 表结构

### `filter_dict_revisions`
| 列名 | 类型 | 约束 | 说明 |
| --- | --- | --- | --- |
| `revision` | `INTEGER` | `PRIMARY KEY AUTOINCREMENT` | 单调递增修订号 |
| `version` | `TEXT` | `UNIQUE NOT NULL` | 业务词典版本号 |
| `config_hash` | `TEXT` | `NOT NULL` | SHA-256 摘要 |
| `payload_json` | `TEXT` | `NOT NULL` | 完整词典 JSON 快照 |
| `author` | `TEXT` | `NOT NULL` | 发布人标识 |
| `changelog` | `TEXT` | `NOT NULL` | 变更说明 |
| `created_at` | `TEXT` | `NOT NULL` | UTC ISO-8601 时间戳 |

### `filter_dict_state`
| 列名 | 类型 | 约束 | 说明 |
| --- | --- | --- | --- |
| `singleton_id` | `INTEGER` | `PRIMARY KEY CHECK (singleton_id = 1)` | 单行激活指针锁 |
| `active_revision` | `INTEGER` | `NOT NULL REFERENCES filter_dict_revisions(revision)` | 当前激活修订号（CAS 比较字段） |
| `active_version` | `TEXT` | `NOT NULL` | 当前激活版本号 |
| `config_hash` | `TEXT` | `NOT NULL` | 当前广播哈希 |
| `updated_at` | `TEXT` | `NOT NULL` | 最近切换时间 |

### `filter_query_events`
| 列名 | 类型 | 约束 | 说明 |
| --- | --- | --- | --- |
| `event_id` | `INTEGER` | `PRIMARY KEY AUTOINCREMENT` | 审计事件流水号 |
| `query_hash` | `TEXT` | `NOT NULL` | 检索词 SHA-256 前 16 位 |
| `raw_query` | `TEXT` | `NOT NULL` | 原始检索词 |
| `dict_version` | `TEXT` | `NOT NULL` | 执行时词典版本 |
| `config_hash` | `TEXT` | `NOT NULL` | 执行时绑定哈希 |
| `blocked_count` | `INTEGER` | `NOT NULL` | 触发溶胀禁配条数 |
| `is_ood` | `INTEGER` | `NOT NULL` | 是否被能量门控拒识 (`0`/`1`) |
| `result_json` | `TEXT` | `NOT NULL` | 完整结构化响应快照 |
| `created_at` | `TEXT` | `NOT NULL` | UTC ISO-8601 时间戳 |
