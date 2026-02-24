import uuid
import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Set, Protocol
from pydantic_core import core_schema
from sqlalchemy import text
from app.db.session import engine
import sqlglot
from sqlglot import exp

logger = logging.getLogger(__name__)

class DataLayerError(Exception):
    """Base exception for Data Access Layer errors."""
    pass

class QueryParseError(DataLayerError):
    """Raised when DSL parsing fails."""
    pass

class DataWriteError(DataLayerError):
    """Raised when data write operation fails."""
    pass

class MetadataProvider(Protocol):
    def get_object_by_name(self, db: Any, name: str) -> Optional[Any]: ...
    def get_field_by_name(self, db: Any, object_name: str, field_name: str) -> Optional[Any]: ...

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

    def is_dirty(self) -> bool:
        return len(self._changes) > 0

    def get_changes(self) -> Dict[str, Any]:
        return {k: self._data[k] for k in self._changes}

    def to_dict(self) -> Dict[str, Any]:
        return self._data.copy()

    def __repr__(self) -> str:
        uid = self._data.get('uid', 'new')
        return f"<Record uid={uid} changes={len(self._changes)}>"

    @classmethod
    def __get_pydantic_core_schema__(cls, _source_type: Any, _handler: Any) -> core_schema.CoreSchema:
        return core_schema.dict_schema()

class QueryParser:
    def __init__(self, metadata_provider: MetadataProvider):
        self.metadata_provider = metadata_provider

    def parse(self, db: Any, dsl: str, params: Dict[str, Any] = None) -> Any:
        try:
            # Use generic dialect for parsing
            ast = sqlglot.parse_one(dsl)
        except Exception as e:
            raise QueryParseError(f"Invalid DSL syntax: {str(e)}")

        if not isinstance(ast, exp.Select):
             raise QueryParseError("Only SELECT statements are supported")

        # Extract table
        table = ast.find(exp.Table)
        if not table:
             raise QueryParseError("FROM clause is required")
        
        object_name = table.name
        # Validate object
        meta_obj = self.metadata_provider.get_object_by_name(db, object_name)
        if not meta_obj:
             raise DataLayerError(f"Object '{object_name}' not found")
        
        # Global Validation: Check for Wildcards
        if ast.find(exp.Star):
             raise QueryParseError("Wildcard '*' is not supported")

        # Global Validation: Check all columns
        # This ensures every column referenced (Select, Where, Order By) exists in metadata
        for col in ast.find_all(exp.Column):
            col_name = col.name
            if not self._validate_field(db, object_name, col_name):
                 raise QueryParseError(f"Field '{col_name}' not found in object '{object_name}'")

        # Transform Table Name
        def transform(node):
            if isinstance(node, exp.Table):
                # Quote table name to be safe
                return exp.Table(this=exp.Identifier(this=f"data_{node.name}", quoted=False))
            return node

        transformed_ast = ast.transform(transform)
        # Generate SQLite compatible SQL
        sql = transformed_ast.sql(dialect="sqlite")
        
        return sql, object_name

    def _validate_field(self, db: Any, object_name: str, field_name: str) -> bool:
        if field_name == 'id':
            return True
        # System fields are explicitly allowed if they are in metadata
        field = self.metadata_provider.get_field_by_name(db, object_name, field_name)
        return field is not None

class DataAccessLayer:
    def __init__(self, metadata_provider: MetadataProvider):
        self.metadata_provider = metadata_provider
        self.parser = QueryParser(metadata_provider) if metadata_provider else None

    def set_provider(self, provider: MetadataProvider):
        self.metadata_provider = provider
        self.parser = QueryParser(provider)

    def query(self, db: Any, dsl: str, params: Dict[str, Any] = None) -> List[Record]:
        if not self.metadata_provider:
            raise DataLayerError("MetadataProvider not configured")

        try:
            sql, object_name = self.parser.parse(db, dsl, params)
            stmt = text(sql)
            result = db.execute(stmt, params or {}).mappings().all()
            return [Record(dict(row)) for row in result]
        except DataLayerError:
            raise
        except Exception as e:
            logger.error(f"Query execution failed: {e}")
            raise DataLayerError(f"Query execution failed: {str(e)}")

    def create_records(self, db: Any, object_name: str, records: List[Dict[str, Any]]) -> List[Record]:
        if not self.metadata_provider:
            raise DataLayerError("MetadataProvider not configured")
        if not records:
            return []
            
        obj = self.metadata_provider.get_object_by_name(db, object_name)
        if not obj:
            raise DataLayerError(f"Object '{object_name}' not found")
            
        table_name = f"data_{object_name}"
        created_records = []
        now = datetime.now(timezone.utc).isoformat()
        
        # Validate keys union
        all_keys = set().union(*(d.keys() for d in records))
        for key in all_keys:
             if key in ('uid', 'created_on', 'modified_on', 'owner', 'id'):
                 continue
             if not self.parser._validate_field(db, object_name, key):
                 raise DataWriteError(f"Field '{key}' not found in object '{object_name}'")

        with engine.begin() as conn:
            for data in records:
                rec_uid = str(uuid.uuid4())
                # Use **data first so system fields overwrite it
                row = {
                    **data,
                    "uid": rec_uid,
                    "created_on": now,
                    "modified_on": now,
                }
                # Default owner to None if not present
                if "owner" not in row:
                     row["owner"] = None
                
                row.pop('id', None)
                
                keys = list(row.keys())
                cols = ", ".join(keys)
                vals = ", ".join([f":{k}" for k in keys])
                
                # Use RETURNING id to get the ID
                stmt = text(f"INSERT INTO {table_name} ({cols}) VALUES ({vals}) RETURNING id")
                result = conn.execute(stmt, row).fetchone()
                if result:
                    row['id'] = result[0]
                    
                created_records.append(Record(row))
                
        return created_records

    def update_records(self, db: Any, object_name: str, records: List[Record]) -> List[Record]:
        if not self.metadata_provider:
            raise DataLayerError("MetadataProvider not configured")
        if not records:
            return []
            
        obj = self.metadata_provider.get_object_by_name(db, object_name)
        if not obj:
            raise DataLayerError(f"Object '{object_name}' not found")
            
        table_name = f"data_{object_name}"
        updated_records = []
        now = datetime.now(timezone.utc).isoformat()
        
        with engine.begin() as conn:
            for record in records:
                if not record.is_dirty():
                    continue
                
                changes = record.get_changes()
                uid = record.uid
                
                for key in changes.keys():
                     if not self.parser._validate_field(db, object_name, key):
                         raise DataWriteError(f"Field '{key}' not found in object '{object_name}'")

                changes['modified_on'] = now
                
                set_clauses = ", ".join([f"{k} = :{k}" for k in changes.keys()])
                stmt = text(f"UPDATE {table_name} SET {set_clauses} WHERE uid = :uid")
                
                params = changes.copy()
                params['uid'] = uid
                
                conn.execute(stmt, params)
                
                # Update record instance
                record._data['modified_on'] = now
                for k, v in changes.items():
                    record._data[k] = v
                record._changes.clear()
                
                updated_records.append(record)
                
        return updated_records

    def delete_records(self, db: Any, object_name: str, uids: List[str]) -> int:
        if not self.metadata_provider:
            raise DataLayerError("MetadataProvider not configured")
        if not uids:
            return 0
            
        obj = self.metadata_provider.get_object_by_name(db, object_name)
        if not obj:
            raise DataLayerError(f"Object '{object_name}' not found")
            
        table_name = f"data_{object_name}"
        
        with engine.begin() as conn:
            placeholders = ", ".join([f":uid_{i}" for i in range(len(uids))])
            params = {f"uid_{i}": uid for i, uid in enumerate(uids)}
            
            stmt = text(f"DELETE FROM {table_name} WHERE uid IN ({placeholders})")
            result = conn.execute(stmt, params)
            return result.rowcount

dal_service = DataAccessLayer(None)
