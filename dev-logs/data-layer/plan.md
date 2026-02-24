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
- **详见**: [Record Design Specification](./record.md)
- **核心**: 简单的 Python 对象，支持属性访问、Dirty Checking（Top-Level Only）、Pydantic 序列化兼容。
- **限制**: 不支持嵌套对象的变更追踪；无上下文（Context-Free），需通过 DAL 保存。

### 2.4 写入流程与级联
- **DataService**：依旧执行 `_validate_data`、系统字段保护、record_type 规则等。
- **DAL 接口**：
  - `create_records(object_name, records: List[Dict])`：批量插入，自动生成 UUID/时间戳。
  - `update_records(object_name, records: List[Dict])`：仅更新 Dirty 字段，自动刷新 `modified_on`。
  - `delete_records(object_name, uids: List[str])`：按 UID 批量删除（单表事务）。
- **级联删除**：**暂不支持**（Wait），后续迭代根据 Master-Detail 元数据补充。
- **一致性**：严格模式，未知字段直接抛错。

### 2.5 异常与一致性
- **MetadataProvider**：实时查询（无缓存）。
- **异常**：`DataLayerError`（基类）及 `QueryParseError`、`DataWriteError` 等。

### 3. 任务拆解
1. **基础组件**
   - **重构系统字段元数据**: 将 `MetaService` 及 `seeds.py` 中的系统字段 `owner_id` 重命名为 `owner` (类型 Lookup)，确保与自定义 Lookup 字段模型一致。
   - 定义 `MetadataProvider` 接口与 `Record` 类（参考 `record.md`）。
   - 初始化 `DataAccessLayer` 骨架。

2. **DSL 解析与查询**
   - 引入 `sqlglot`。
   - 实现 `QueryParser` 与 `QueryBuilder`（参考 `test-cases.md` Case 2.x）。
   - 实现 `dal.query`。

3. **写操作 DAL**
   - 实现 `create_records` / `update_records` (Strict Mode)。
   - 实现 `delete_records` (Single Table Transaction)。
   - 参考 `test-cases.md` Case 3.x。

4. **集成与测试**
   - 修改 `DataService` 使用新 DAL。
   - 编写单元测试（覆盖 `test-cases.md` 所有 Case）。
