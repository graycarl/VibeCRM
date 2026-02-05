# DSL Detailed Design Specification

## 1. 语法概览
DSL 采用 **Standard SQL (Dialect: Default/Postgres)** 的严格子集。解析器将使用 `sqlglot.parse_one(dsl)` 生成 AST，然后由 `QueryBuilder` 进行遍历和转译。

## 2. 支持的子句 (Clauses)

| 子句 | 必选/可选 | 示例 | 限制说明 |
| :--- | :--- | :--- | :--- |
| **SELECT** | **必选** | `SELECT name, status` | 必须显式列出字段名。**不支持 `SELECT *`**。 |
| **FROM** | **必选** | `FROM account` | 仅支持单表（单对象）。不支持 JOIN。 |
| **WHERE** | 可选 | `WHERE status = 'active'` | 支持复杂逻辑组合（见下文）。 |
| **ORDER BY** | 可选 | `ORDER BY created_on DESC` | 支持多字段排序。 |
| **LIMIT** | 可选 | `LIMIT 50` | 必须为非负整数。 |
| **OFFSET** | 可选 | `OFFSET 0` | 必须为非负整数。 |

## 3. WHERE 子句详解

### 3.1 逻辑运算符
支持任意深度的嵌套。
- `AND`
- `OR`
- `NOT` (例如 `NOT (status = 'active')`)
- `()` 括号优先级控制

### 3.2 比较运算符
- **相等性**: `=`, `!=` (或 `<>`)
- **范围**: `>`, `>=`, `<`, `<=`
- **集合**: `IN`, `NOT IN`
- **模糊匹配**: `LIKE`, `NOT LIKE` (仅支持 `%` 通配符)
- **空值检查**: `IS NULL`, `IS NOT NULL`

### 3.3 值类型 (Literals)
- **String**: 单引号 `'text'` (推荐) 或双引号 `"text"`
- **Number**: `123`, `12.34`
- **Boolean**: `TRUE`, `FALSE` (不区分大小写)。生成 SQL 时转换为 `1`/`0` 或 `TRUE`/`FALSE`。
- **Null**: `NULL`
- **Date/Datetime**: 视为字符串字面量（ISO 8601 格式），例如 `'2023-10-01'`。底层直接作为字符串比较。
- **Lookup ID**: 视为字符串字面量（UID），例如 `'u-123'`。

### 3.4 参数绑定 (Parameter Binding)
这是**推荐**的值传递方式，防止注入并提升复用性。
- **语法**: `:param_name` (冒号 + 变量名)
- **绑定规则**:
  - `query("... = :uid", {"uid": "123"})` -> 生成 SQL `:uid`
  - `query("... IN :status_list", {"status_list": ["A", "B"]})` -> **自动展开** 为 `IN (:status_list_1, :status_list_2)`

## 4. 字段解析与 Lookup 处理 (Identifier Resolution)

### 4.1 命名规则
- 必须匹配正则表达式 `^[a-zA-Z_][a-zA-Z0-9_]*$`。
- 必须存在于 Metadata 定义中（白名单校验）。

### 4.2 Lookup 字段特殊规则
为了支持未来 `SELECT owner.name` 的对象引用语法，Lookup 字段的 ID 访问采用以下 **Suffix Mapping 策略**：

假设 Metadata 定义字段 `manager` 类型为 `Lookup`，物理列名为 `manager`（存储 UID）。

1.  **直接引用 (`manager`)**:
    - DSL: `SELECT manager`
    - 行为: **非法**。直接引用 Lookup 字段意味着获取关联对象，当前 DAL 不支持。
    - 报错: `QueryParseError: Lookup field 'manager' cannot be selected directly. Use 'manager_id' for ID.`

2.  **ID 引用 (`manager_id`)**:
    - DSL: `SELECT manager_id`
    - 行为: **合法**。
    - 解析逻辑:
        1. 检查是否存在名为 `manager_id` 的字段 -> 否。
        2. 检测 `_id` 后缀 -> 提取词根 `manager`。
        3. 检查是否存在名为 `manager` 的 Lookup 字段 -> 是。
        4. **映射到物理列 `manager`**。

3.  **冲突消解**:
    - 如果 Metadata 中真的有一个 Text 字段名为 `order_id`：
    - DSL `SELECT order_id` -> 优先匹配完整字段名 -> 找到 Text 字段 `order_id` -> 映射到物理列 `order_id`。

## 5. 转译逻辑 (Translation Architecture)

QueryBuilder 采用 **AST Transformation + SQL Generation** 模式，解耦 SQLAlchemy 表达式树。

### 5.1 流程
1.  **Parse**: `ast = sqlglot.parse_one(dsl)`
2.  **Transform (Metadata Mapping)**:
    - 遍历 AST。
    - **Table Name 替换**: 逻辑名 `account` -> 物理名 `data_account`。
    - **Column Verification & Mapping**: 执行上述 Identifier Resolution 逻辑，将逻辑字段名替换为物理列名。
    - **Security Check**: 确保无非法操作（如 Wildcard, Unknown Field）。
3.  **Generate SQL**: 调用 `ast.sql(dialect="sqlite")` 生成物理 SQL 字符串。
4.  **Execute**: `session.execute(text(final_sql), params)`。

## 7. 执行与实例化细节 (Execution & Instantiation)

### 7.1 查询执行流程
1. **SQL 生成**: QueryBuilder 生成物理 SQL 字符串。
2. **执行**: `session.execute(text(sql), params)` 获取 `ResultProxy`。
3. **行遍历 (Iterative Construction)**:
   - 遍历每一行结果 (`Row`).
   - 将 Row 转换为原始字典。
   - **类型转换 (Type Casting)**: 调用 `TypeConverter` 组件，根据 Metadata 将原始值转换为 Python 强类型。
   - **实例化**: 创建 `Record` 对象，传入处理后的字典。

### 7.2 类型转换 (TypeConverter)
由于 SQLite 类型系统较弱，DAL 必须在读取时进行显式转换（Strict Type 策略）：

| MetaField 类型 | SQLite 原始值 | Python 目标类型 |
| :--- | :--- | :--- |
| **Boolean** | `0` / `1` | `bool` |
| **Date** | ISO String | `datetime.date` |
| **Datetime** | ISO String | `datetime.datetime` (TimeZone aware if possible) |
| **JSON** | JSON String | `dict` / `list` |
| **Number** | `int` / `float` | `int` / `float` |
| **Lookup/Text** | `str` | `str` |

### 7.3 Record 键名映射
- **Physical Column**: 保持与 DSL SELECT 子句一致。
  - DSL `SELECT manager_id` -> Record key `manager_id`.
  - DSL `SELECT name` -> Record key `name`.
- **Logical Field Reservation**:
  - `record.manager` (无后缀) 预留给未来关联对象引用。如果 DSL 未显式 SELECT (目前不支持)，访问该属性抛错。
