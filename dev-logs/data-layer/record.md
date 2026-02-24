# Record Design Specification

## 1. 核心目标
- **Uniform Data Object**: 提供统一的数据对象 `Record`，作为 DSL 查询结果与 DAL 写操作的输入。
- **Developer Experience**: 支持 Pythonic 的属性访问（`record.name`），同时兼顾字典操作（`record['name']`）。
- **Change Tracking**: 自动追踪字段变更（Dirty Checking），支持仅提交修改部分，优化 Update 性能。
- **Validation Ready**: 能够无缝集成 Pydantic 模型（`BaseModel`）进行序列化与校验。

## 2. 类设计方案
### 2.1 基础特性
- **类名**: `Record`
- **继承**: 不直接继承 Pydantic `BaseModel`（避免元类冲突与字段污染），而是手动实现 Pydantic 协议。
- **存储**: 内部使用 `_data: Dict[str, Any]` 存储字段值。
- **访问**:
  - `__getattr__`: 代理到 `_data`，支持点号访问（`record.status`）。
  - `__getitem__`: 代理到 `_data`，支持字典访问（`record['status']`）。
  - `__setattr__`: 拦截赋值操作，触发变更检测。
  - `__setitem__`: 拦截字典赋值，触发变更检测。

### 2.2 变更追踪 (Dirty Checking)
- **机制**:
  - 维护 `_original_data: Dict[str, Any]`（快照）或 `_changes: Set[str]`。
  - 当属性被赋值时（`__setattr__` / `__setitem__`），对比新旧值：
    - 若值不同（`!=`），标记字段为 Dirty，加入 `_changes`。
    - 若值相同，忽略。
- **深度检查**:
  - 仅支持 **Top-Level Value Check**。
  - 对于嵌套对象（如 `List` / `Dict` / JSON），用户必须重新赋值整个对象（`record.config = new_config`）才能触发变更，不支持 `record.config['key'] = val` 的追踪。
- **API**:
  - `is_dirty() -> bool`: 是否有变更。
  - `get_changes() -> Dict[str, Any]`: 获取变更字段的新值字典（用于 Update）。
  - `to_dict() -> Dict[str, Any]`: 获取当前完整数据字典。

### 2.3 Pydantic 集成
- **序列化**:
  - 实现 `__get_pydantic_core_schema__`，定义序列化逻辑（视为 `Dict`）。
  - 在 FastAPI 中作为响应模型时，自动转换为 JSON 对象。
- **校验**:
  - 支持将 `Record` 实例传递给 Pydantic 模型（如 `UserSchema(record)`），通过 `model_validate` 进行校验。

### 2.4 上下文无关 (Context Free)
- `Record` 仅持有数据，不包含 Metadata 引用（如 `object_name`）或数据库 Session。
- 不提供 `.save()` / `.delete()` 方法（Active Record 模式被显式拒绝）。
- 持久化需调用 `dal.update_records(obj_name, [record])`。

## 3. 代码示例 (Draft)

```python
from typing import Any, Dict, Optional
from pydantic_core import core_schema

class Record:
    __slots__ = ('_data', '_changes')

    def __init__(self, data: Dict[str, Any] = None):
        object.__setattr__(self, '_data', data or {})
        object.__setattr__(self, '_changes', set())

    def __getattr__(self, name: str) -> Any:
        try:
            return self._data[name]
        except KeyError:
            raise AttributeError(f"'Record' object has no attribute '{name}'")

    def __setattr__(self, name: str, value: Any):
        if name in self.__slots__:
            object.__setattr__(self, name, value)
            return
            
        current = self._data.get(name)
        if current != value:
            self._data[name] = value
            self._changes.add(name)

    def __getitem__(self, key: str) -> Any:
        return self._data[key]

    def __setitem__(self, key: str, value: Any):
        if self._data.get(key) != value:
            self._data[key] = value
            self._changes.add(key)

    def get_changes(self) -> Dict[str, Any]:
        return {k: self._data[k] for k in self._changes}

    def to_dict(self) -> Dict[str, Any]:
        return self._data.copy()

    @classmethod
    def __get_pydantic_core_schema__(cls, _source_type: Any, _handler: Any) -> core_schema.CoreSchema:
        return core_schema.dict_schema()
```

## 4. 任务清单
- [ ] 实现 `Record` 类及其单元测试（覆盖属性访问、Dirty Checking、Pydantic 序列化）。
- [ ] 在 DAL 查询结果中返回 `Record` 实例列表。
- [ ] 在 DAL Update 接口中接收 `Record` 列表，并调用 `get_changes()` 生成 SQL。
