from sqlalchemy import text
from sqlalchemy.orm import Session
from sqlalchemy.exc import SQLAlchemyError
from app.db.session import engine
from app.services.meta_service import meta_service
from app.services.dal_service import dal_service
from typing import Dict, Any, List, Optional
import uuid
import logging
from datetime import datetime, timezone

logger = logging.getLogger(__name__)

class DataService:
    def _validate_data(self, db: Session, object_name: str, data: Dict[str, Any], is_create: bool = False):
        obj = meta_service.get_object_by_name(db, object_name)
        if not obj:
            raise ValueError(f"Object {object_name} not found")
        
        # Record Type Validation
        if obj.has_record_type:
            if is_create:
                if "record_type" not in data or not data["record_type"]:
                     raise ValueError("Record type is required.")
                
                # Check valid option
                valid_rts = [rt.name for rt in obj.record_types]
                if data["record_type"] not in valid_rts:
                    raise ValueError(f"Invalid record type '{data['record_type']}'. Valid options are: {', '.join(valid_rts)}")
            else:
                # Update: forbid changing record_type
                if "record_type" in data and data["record_type"] is not None:
                    raise ValueError("Record type cannot be modified after creation")

        for field in obj.fields:
            if field.data_type == 'Picklist' and field.name in data:
                val = data[field.name]
                if val is None or val == "":
                    continue
                
                options = field.options or []
                valid_names = [opt['name'] for opt in options]
                if val not in valid_names:
                    raise ValueError(f"Invalid value '{val}' for picklist field '{field.name}'. Valid options are: {', '.join(valid_names)}")
            
            # Validate Lookup
            if field.data_type == 'Lookup' and field.name in data:
                val = data[field.name]
                if val is None or val == "":
                    continue
                
                # Validate that val is an integer
                if not isinstance(val, int):
                    try:
                        val = int(val)
                        data[field.name] = val  # Update to integer
                    except (ValueError, TypeError):
                        raise ValueError(f"Lookup field '{field.name}' must be an integer ID. Got: {type(val).__name__}")
                
                # Check if target record exists
                target_obj_name = field.lookup_object
                if not target_obj_name:
                    # Should not happen if created correctly
                    continue

                target_table = f"data_{target_obj_name}"
                check_stmt = text(f"SELECT id FROM {target_table} WHERE id = :id")
                exists = db.execute(check_stmt, {"id": val}).scalar()
                if not exists:
                     raise ValueError(f"Referenced record {val} not found in object '{target_obj_name}'")

            # Validate Metadata
            if field.data_type == 'Metadata' and field.name in data:
                val = data[field.name]
                if val is None or val == "":
                    continue
                
                # Verify metadata exists
                # We fetch all options to validate. 
                # Optimization: In a real system, we might want a more targeted check or caching.
                options = meta_service.get_all_metadata_options(db)
                valid_values = {opt["value"] for opt in options}
                if val not in valid_values:
                     raise ValueError(f"Invalid metadata reference '{val}' for field '{field.name}'.")

    def _enrich_lookup_fields(self, db: Session, object_name: str, records: List[Dict[str, Any]]):
        if not records:
            return
        
        obj = meta_service.get_object_by_name(db, object_name)
        lookup_fields = [f for f in obj.fields if f.data_type == "Lookup" and f.lookup_object]
        
        if not lookup_fields:
            return

        # Prepare batch queries
        for field in lookup_fields:
            target_obj_name = field.lookup_object
            target_obj = meta_service.get_object_by_name(db, target_obj_name)
            if not target_obj:
                continue

            name_field = target_obj.name_field or "uid" # Fallback to uid
            
            # Collect IDs from records
            ids = set()
            for r in records:
                val = r.get(field.name)
                if val:
                    ids.add(val)
            
            if not ids:
                continue
                
            # Query target table
            target_table = f"data_{target_obj_name}"
            # Safety check column existence? name_field logic ensures valid field name or system field
            # Assuming schema is sync.
            
            placeholders = ",".join([f":id_{i}" for i in range(len(ids))])
            params = {f"id_{i}": id_val for i, id_val in enumerate(ids)}
            
            # Fetch id and display value
            stmt = text(f"SELECT id, {name_field} as label FROM {target_table} WHERE id IN ({placeholders})")
            
            try:
                rows = db.execute(stmt, params).mappings().all()
                lookup_map = {row['id']: row['label'] for row in rows}
                
                # Update records
                for r in records:
                    val = r.get(field.name)
                    if val in lookup_map:
                        r[f"{field.name}__label"] = lookup_map[val]
            except SQLAlchemyError as e:
                # Log SQL-related errors with context
                logger.error(
                    f"Failed to enrich lookup field '{field.name}' on object '{object_name}': "
                    f"target_object='{target_obj_name}', name_field='{name_field}', error={str(e)}"
                )
            except Exception as e:
                # Log unexpected errors
                logger.error(
                    f"Unexpected error enriching lookup field '{field.name}' on object '{object_name}': {str(e)}"
                )

    def _enrich_metadata_fields(self, db: Session, object_name: str, records: List[Dict[str, Any]]):
        if not records:
            return
            
        obj = meta_service.get_object_by_name(db, object_name)
        # Check if there are any Metadata fields
        metadata_fields = [f for f in obj.fields if f.data_type == "Metadata" and f.metadata_type]
        
        if not metadata_fields:
            return

        # Fetch metadata map
        options = meta_service.get_all_metadata_options(db)
        meta_map = {opt["value"]: opt["label"] for opt in options}
        
        for field in metadata_fields:
            for r in records:
                val = r.get(field.name)
                if val:
                    if val in meta_map:
                         r[f"{field.name}__label"] = meta_map[val]
                    else:
                         r[f"{field.name}__label"] = "已删除"

    def create_record(self, db: Session, object_name: str, data: Dict[str, Any], user_id: int = None) -> Dict[str, Any]:
        # Unwrap Pydantic model if passed
        if hasattr(data, 'model_dump'):
             data = data.model_dump(exclude_unset=True)
        
        self._validate_data(db, object_name, data, is_create=True)
        
        # Add owner if provided
        if user_id is not None:
             data["owner"] = user_id
             
        # Call DAL
        created_records = dal_service.create_records(db, object_name, [data])
        if not created_records:
             raise ValueError("Failed to create record")
             
        record = created_records[0].to_dict()
        
        # Enrich
        self._enrich_lookup_fields(db, object_name, [record])
        self._enrich_metadata_fields(db, object_name, [record])
            
        return record

    def get_record(self, db: Session, object_name: str, record_uid: str) -> Optional[Dict[str, Any]]:
        obj = meta_service.get_object_by_name(db, object_name)
        if not obj:
             return None
        
        fields = [f.name for f in obj.fields]
        if "id" not in fields:
             fields.append("id")
        select_clause = ", ".join(fields)
        dsl = f"SELECT {select_clause} FROM {object_name} WHERE uid = :uid"
        
        try:
            records = dal_service.query(db, dsl, {"uid": record_uid})
        except Exception as e:
            logger.error(f"Failed to get record: {e}")
            return None
        
        if records:
            record = records[0].to_dict()
            self._enrich_lookup_fields(db, object_name, [record])
            self._enrich_metadata_fields(db, object_name, [record])
            return record
        return None

    def list_records(self, db: Session, object_name: str, skip: int = 0, limit: int = 50, sort_field: str = None, sort_order: str = None) -> Dict[str, Any]:
        # Check object existence first to avoid SQL injection on table name
        obj = meta_service.get_object_by_name(db, object_name)
        if not obj:
            raise ValueError(f"Object {object_name} not found")

        table_name = f"data_{object_name}"
        
        # Count total records
        count_stmt = text(f"SELECT COUNT(*) FROM {table_name}")
        total = db.execute(count_stmt).scalar()
        
        # Build DSL
        fields = [f.name for f in obj.fields]
        if "id" not in fields:
             fields.append("id")
        select_clause = ", ".join(fields)
        dsl = f"SELECT {select_clause} FROM {object_name}"
        
        order_clause = "created_on DESC"
        
        if sort_field:
            if sort_field == 'id':
                 sort_field = 'created_on'
            
            # Security check: verify field exists in metadata or is a common system field
            if sort_field in fields or sort_field in ['created_on', 'modified_on', 'uid', 'owner']:
                direction = "ASC" if sort_order and sort_order.upper() == "ASC" else "DESC"
                order_clause = f"{sort_field} {direction}"

        dsl += f" ORDER BY {order_clause} LIMIT {limit} OFFSET {skip}"
        
        try:
            records = dal_service.query(db, dsl)
        except Exception as e:
            logger.error(f"Failed to list records: {e}")
            raise e
            
        items = [r.to_dict() for r in records]
        self._enrich_lookup_fields(db, object_name, items)
        self._enrich_metadata_fields(db, object_name, items)
            
        return {
            "items": items,
            "total": total
        }

    def update_record(self, db: Session, object_name: str, record_uid: str, data: Dict[str, Any]) -> Dict[str, Any]:
        # Unwrap Pydantic model if passed
        if hasattr(data, 'model_dump'):
             data = data.model_dump(exclude_unset=True)

        self._validate_data(db, object_name, data, is_create=False)
        
        # Get existing record as Record object
        obj = meta_service.get_object_by_name(db, object_name)
        if not obj:
             return None
             
        fields = [f.name for f in obj.fields]
        if "id" not in fields:
             fields.append("id")
        select_clause = ", ".join(fields)
        dsl = f"SELECT {select_clause} FROM {object_name} WHERE uid = :uid"
        
        try:
            records = dal_service.query(db, dsl, {"uid": record_uid})
        except Exception as e:
            logger.error(f"Failed to get record for update: {e}")
            return None
            
        if not records:
             return None

        record = records[0]
        
        # Remove protected fields
        data.pop("id", None)
        data.pop("uid", None)
        data.pop("created_on", None)
        data.pop("modified_on", None)
        keys_to_remove = [k for k in data.keys() if k.endswith("__label")]
        for k in keys_to_remove:
            del data[k]
        
        if not data:
            res = record.to_dict()
            self._enrich_lookup_fields(db, object_name, [res])
            self._enrich_metadata_fields(db, object_name, [res])
            return res

        for k, v in data.items():
            setattr(record, k, v)
            
        updated_records = dal_service.update_records(db, object_name, [record])
        if not updated_records:
             return None
             
        result = updated_records[0].to_dict()
        self._enrich_lookup_fields(db, object_name, [result])
        self._enrich_metadata_fields(db, object_name, [result])
        return result

    def delete_record(self, db: Session, object_name: str, record_uid: str) -> bool:
        count = dal_service.delete_records(db, object_name, [record_uid])
        return count > 0

    def migrate_picklist_values(self, db: Session, field_id: str, old_value: str, new_value: Optional[str]):
        field = meta_service.get_field(db, field_id)
        if not field:
            raise ValueError("Field not found")
        
        obj = meta_service.get_object(db, field.object_id)
        table_name = f"data_{obj.name}"
        column_name = field.name
        
        # Safely quote identifiers to prevent SQL injection
        preparer = engine.dialect.identifier_preparer
        safe_table_name = preparer.quote(table_name)
        safe_column_name = preparer.quote(column_name)

        stmt = text(f"UPDATE {safe_table_name} SET {safe_column_name} = :new_value WHERE {safe_column_name} = :old_value")
        with engine.begin() as conn:
            conn.execute(stmt, {"new_value": new_value, "old_value": old_value})

data_service = DataService()
dal_service.set_provider(meta_service)
