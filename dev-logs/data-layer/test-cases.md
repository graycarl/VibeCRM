# Test Cases for Data Access Layer (DAL)

## 1. Record 行为测试 (TestRecordBehavior)

### Case 1.1: 属性访问与初始化
- **Input**: `record = Record({"name": "Test", "age": 10})`
- **Actions**:
  - Access via attribute: `record.name`
  - Access via dict key: `record["age"]`
  - Access unknown attribute: `record.unknown`
- **Expected**:
  - `record.name` == "Test"
  - `record["age"]` == 10
  - `record.unknown` raises `AttributeError`

### Case 1.2: Dirty Checking (Top-Level Only)
- **Input**: `record = Record({"status": "active", "config": {"a": 1}})`
- **Actions**:
  - `record.status = "active"` (Same value)
  - `record.status = "inactive"` (New value)
  - `record.config["a"] = 2` (Nested change)
  - `record.config = {"a": 2}` (Top-level reassignment)
- **Expected**:
  - `is_dirty()` is False after same value assignment.
  - `is_dirty()` is True after new value assignment; `get_changes()` returns `{"status": "inactive"}`.
  - `is_dirty()` remains False after nested change (limitation by design).
  - `is_dirty()` becomes True after top-level reassignment.

### Case 1.3: Pydantic Compatibility
- **Input**: `record = Record({"name": "Test"})`
- **Actions**:
  - `record.model_dump()` (if implementing Pydantic protocol) or `json.dumps(record, default=pydantic_encoder)`
- **Expected**:
  - Serializes to `{"name": "Test"}` without error.

## 2. DSL 解析与查询测试 (TestDALQuery)

### Case 2.1: 基础查询
- **DSL**: `SELECT name, status FROM account WHERE status = :status`
- **Params**: `{"status": "active"}`
- **Expected**:
  - SQL generated: `SELECT ... FROM data_account WHERE status = ?`
  - Returns `List[Record]` containing `name`, `status`.

### Case 2.2: 复杂条件 (AND/OR/Parens)
- **DSL**: `SELECT name FROM account WHERE (status = 'active' OR type = 'vip') AND created_on > '2023-01-01'`
- **Expected**:
  - SQL generated correctly handles precedence (parentheses).

### Case 2.3: 参数绑定
- **DSL**: `SELECT name FROM account WHERE status = :status AND type IN (:types)`
- **Params**: `{"status": "active", "types": ["vip", "gold"]}`
- **Expected**:
  - SQL handles `IN` clause expansion (`type IN (?, ?)`).

### Case 2.4: 安全校验 (Security)
- **DSL 1**: `SELECT secret_col FROM account` (Field not in metadata)
- **DSL 2**: `SELECT * FROM account` (Wildcard)
- **DSL 3**: `SELECT name FROM unknown_table`
- **Expected**:
  - DSL 1 raises `DataLayerError` (Field not found).
  - DSL 2 raises `DataLayerError` (Wildcard not supported).
  - DSL 3 raises `DataLayerError` (Object not found).

### Case 2.5: 分页与排序
- **DSL**: `SELECT name FROM account ORDER BY created_on DESC, name ASC LIMIT 10 OFFSET 5`
- **Expected**:
  - SQL contains correct `ORDER BY`, `LIMIT`, `OFFSET` clauses.

## 3. DAL 写入测试 (TestDALWrite)

### Case 3.1: 批量创建 (Create)
- **Input**: `[{"name": "A"}, {"name": "B"}]`
- **Expected**:
  - Automatically populates `uid`, `created_on`, `modified_on`, `owner_id`.
  - Returns 2 Records with valid `uid`.
  - DB contains 2 new rows.

### Case 3.2: 批量更新 (Update)
- **Input**: `[record_a, record_b]` where `record_a` is dirty, `record_b` is clean.
- **Expected**:
  - Executes UPDATE only for `record_a`.
  - Updates `modified_on` for `record_a`.
  - No DB operation for `record_b`.

### Case 3.3: 批量删除 (Delete)
- **Action**: `dal.delete_records("account", ["uid1", "uid2"])`
- **Expected**:
  - Deletes rows with specified UIDs.
  - Operations wrapped in a single transaction.

### Case 3.4: 严格模式校验
- **Input**: `create_records("account", [{"unknown_field": 1}])`
- **Expected**:
  - Raises `DataLayerError` (Field 'unknown_field' not found).

## 4. DataService 集成测试 (TestDataServiceIntegration)

### Case 4.1: Lookup/Metadata Label Enrichment
- **Context**: `Account` object has `owner_id` (Lookup User) and `meta_field` (Metadata).
- **Action**: `data_service.query_records("SELECT name, owner_id, meta_field FROM account")`
- **Expected**:
  - DAL returns raw `Record`.
  - DataService enriches result with `owner_id__label` and `meta_field__label`.
  - Final output contains labels.
