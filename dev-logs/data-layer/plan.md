# Metadata-Driven Data Layer Plan

## 1. 需求描述
- 在后端实现独立的 Data Access Layer（DAL），提供 metadata 驱动的对象级读写接口，上层业务不再直接访问物理表。
- 保留现有 `DataService` 作为适配层，继续负责元数据校验、Lookup/Metadata 富化、API 兼容，并改为调用 DAL。
- 读取接口使用接近 SQL 的字符串 DSL，支持单对象、显式字段列表、`=`/`IN` 条件、排序、分页；使用 `:param` 风格的参数绑定；自动提取对象名；返回 Plain Python Object (`Record`) 列表。
- 写入接口以“批量为默认”方式提供 `create` / `update` / `delete`，DAL 内部自动管理事务（原子性）。
- **级联删除**：DAL 需根据元数据中的 Lookup 类型（Master-Detail）自动执行应用层级联删除，且必须在同一事务中完成。
- **元数据解耦**：DAL 依赖只读 `MetadataProvider` 接口获取元数据，不直接依赖 `MetaService`，且内部暂不缓存元数据（实时获取）。
- **严格模式**：字段不存在或物理表缺失均直接抛出异常（Fail Fast）。

## 2. 方案设计
### 2.1 模块结构
- 新增 `backend/app/services/dal_service.py`：
  - `MetadataProvider` (Interface): 定义 `get_object(name)`, `get_field(obj, name)` 等方法。由 `MetaService` 实现并注入。
  - `DataAccessLayer`: 核心类，接受 `MetadataProvider` 实例。
  - `Record`: 简单的 Python 类，用于承载查询结果，支持属性访问与变更追踪。
  - `QueryParser`: 解析 DSL，提取 `object_name`，校验字段有效性（通过 Provider）。
  - `QueryBuilder`: 构建 SQLAlchemy `text()` 查询。
- 调整 `DataService`：实现 `MetadataProvider` 接口逻辑（或单独类），注入给 DAL；重构 CRUD 调用 DAL。

### 2.2 DSL 规范
- 接口：`dal.query(dsl: str, params: dict = None) -> List[Record]`。
- 语法：基于标准 SQL 子集。
  - 支持 `SELECT ... FROM ... WHERE ... ORDER BY ... LIMIT ... OFFSET ...`。
  - **条件逻辑**：支持 `AND` / `OR` 及括号 `()` 嵌套优先级。
  - **操作符**：`=`、`!=`、`IN`、`NOT IN`、`>`、`>=`、`<`、`<=`、`LIKE`、`IS NULL`、`IS NOT NULL`。
  - **参数绑定**：使用 `:param_name` 语法。
- 限制：
  - 必须显式 `FROM <object>`。
  - 必须显式列出字段（不支持 `*`）。
  - 暂不支持跨对象字段引用（如 `owner.name`，遇点号报错）。
  - 分页 `LIMIT/OFFSET` 仅裁切数据，不返回 Total Count。
- **解析引擎**：引入 `sqlglot` 库将 DSL 解析为 AST，再转译为 SQLAlchemy 查询。
- **安全校验**：AST 遍历阶段严格校验所有对象名与字段名是否在 Metadata 白名单中。

### 2.3 Record 对象设计
- **动态访问**：支持 `record.field` 和 `record['field']` 访问。
- **严格字段控制 (Strict Partial Loading)**：仅允许访问和修改 DSL 中显式 `SELECT` 的字段。访问或写入未加载的字段将抛出 `AttributeError/KeyError`。
- **变更追踪 (Dirty Tracking)**：内部维护初始值与当前值。
  - 变更获取：通过模块级函数 `dal.get_changes(record) -> Dict[str, Tuple[Any, Any]]` 获取，返回 `{field: (old_val, new_val)}`。
- **序列化与显示**：
  - `__repr__`：仅显示摘要（`uid` + Name Field）。
  - API 响应：提供 `RecordJSONEncoder` 以支持 FastAPI 直接序列化。

### 2.4 写入流程与级联
- `create_records`: 批量插入，严格校验字段存在性。
- `update_records`: 按 UID 批量更新。
- `delete_records(object_name, uids)`:
  1. 开启事务。
  2. 通过 `MetadataProvider` 检查该对象是否作为其他对象的 `Master-Detail` Lookup 目标。
  3. 若有级联子对象，先递归查找并调用 `delete_records` 删除子记录（深度优先）。
  4. 删除当前对象记录。
  5. 提交事务。

### 2.5 异常与一致性
- `MetadataProvider` 每次调用均实时查询 DB（无 DAL 层缓存）。
- 遇到物理表缺列、字段未知、SQL 执行错误，直接抛出 `DataLayerError` 及其子类。

### 3. 任务拆解
1. **基础组件**
   - **重构系统字段元数据**: 将 `MetaService` 及 `seeds.py` 中的系统字段 `owner_id` 重命名为 `owner` (类型 Lookup)，确保与自定义 Lookup 字段模型一致。
   - 定义 `MetadataProvider` 接口与 `Record` 类。
   - 实现 `TypeConverter` 组件。
   - 在 `MetaService` 中实现该接口适配。
   - 初始化 `DataAccessLayer` 骨架。

2. **DSL 解析与查询**
   - 引入 `sqlglot` 依赖。
   - 实现 `QueryBuilder`: 遍历 `sqlglot` 生成的 AST。
     - 节点访问器：处理 `Select`, `Table`, `Column`, `Where`, `Order`, `Limit`, `Offset`。
     - 转译逻辑：将 AST 节点转为 SQLAlchemy 表达式（`and_`, `or_`, `column == value` 等）。
     - 白名单校验：在访问 Column/Table 节点时校验 Metadata。
   - 实现 `dal.query`: 执行并返回 `List[Record]`。

3. **写操作与级联**
   - 实现 `create_records` / `update_records` (Strict Mode)。
   - 实现 `delete_records`: 重点实现递归级联删除逻辑与单一大事务管理。

4. **集成与测试**
   - 修改 `DataService` 使用新 DAL。
   - 编写单元测试覆盖 DSL 解析、级联删除、事务回滚。
