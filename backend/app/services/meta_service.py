from sqlalchemy.orm import Session
from sqlalchemy import text, func
from typing import Optional, List, Dict
from app.models.metadata import MetaObject, MetaField, MetaRole, MetaObjectRecordType
from app.models.layout import MetaPageLayout, MetaListView
from app.schemas.metadata import (
    MetaObjectCreate, MetaObjectUpdate, MetaFieldCreate, MetaRoleCreate, MetaRoleUpdate,
    MetaObjectRecordTypeCreate, MetaObjectRecordTypeUpdate
)
from app.services.schema_service import schema_service
import re

# Custom metadata prefix constant
CUSTOM_PREFIX = "cs_"

def validate_custom_name(name: str, source: str, entity_type: str) -> None:
    """Validate that custom metadata name starts with cs_ prefix."""
    if source == "custom" and not name.startswith(CUSTOM_PREFIX):
        raise ValueError(
            f"{entity_type} with source='custom' must have name starting with '{CUSTOM_PREFIX}'. "
            f"Got: '{name}'"
        )

def validate_identifier_format(name: str, entity_type: str) -> None:
    """Validate that identifier follows safe SQL naming pattern to prevent injection."""
    if not re.match(r'^[a-z_][a-z0-9_]*$', name):
        raise ValueError(
            f"{entity_type} name must contain only lowercase letters, numbers, and underscores, "
            f"and cannot start with a number. Got: '{name}'"
        )

class MetaService:
        # System fields definition template
    SYSTEM_FIELDS = [
        {"name": "uid", "label": "UID", "data_type": "Text", "is_required": True},
        {"name": "created_on", "label": "Created On", "data_type": "Datetime", "is_required": True},
        {"name": "modified_on", "label": "Modified On", "data_type": "Datetime", "is_required": True},
        {"name": "owner", "label": "Owner", "data_type": "Lookup", "is_required": True, "lookup_object": "user"},
    ]

    def create_object(self, db: Session, obj_in: MetaObjectCreate) -> MetaObject:
        # Validate custom prefix
        validate_custom_name(obj_in.name, obj_in.source, "Object")
        
        # Validate identifier format for SQL safety
        validate_identifier_format(obj_in.name, "Object")
        
        # Check if name exists
        existing = db.query(MetaObject).filter(MetaObject.name == obj_in.name).first()
        if existing:
            raise ValueError(f"Object with name '{obj_in.name}' already exists.")

        # If name_field is provided during creation, validate identifier and prevent restricted system fields
        if obj_in.name_field:
            validate_identifier_format(obj_in.name_field, "name_field")
            system_field_names = {f["name"] for f in self.SYSTEM_FIELDS}
            if obj_in.name_field in system_field_names and obj_in.name_field != "uid":
                raise ValueError(
                    "System managed fields cannot be used as name_field during object creation. "
                    "Only 'uid' is allowed among system fields."
                )
        
        db_obj = MetaObject(
            name=obj_in.name,
            label=obj_in.label,
            description=obj_in.description,
            source=obj_in.source,
            has_record_type=obj_in.has_record_type,
            name_field=obj_in.name_field
        )
        db.add(db_obj)
        db.commit()
        db.refresh(db_obj)
        
        # Create physical table
        try:
            schema_service.create_object_table(db_obj.name)
            # Ensure record type column if enabled
            if db_obj.has_record_type:
                 schema_service.ensure_record_type_column(db_obj.name)

            # Create system fields metadata
            # We skip schema_service.add_column because physical columns are already created by create_object_table
            for field_def in self.SYSTEM_FIELDS:
                sys_field = MetaField(
                    object_id=db_obj.id,
                    name=field_def["name"],
                    label=field_def["label"],
                    data_type=field_def["data_type"],
                    is_required=field_def["is_required"],
                    source="system",
                    options=field_def.get("options"),
                    lookup_object=field_def.get("lookup_object")
                )
                db.add(sys_field)
            
            # Conditionally add record_type field metadata
            if db_obj.has_record_type:
                rt_field = MetaField(
                    object_id=db_obj.id,
                    name="record_type",
                    label="Record Type",
                    data_type="Text",
                    is_required=False,
                    source="system"
                )
                db.add(rt_field)

            db.commit()
            
        except Exception as e:
            # Rollback metadata if DDL fails
            db.delete(db_obj)
            db.commit()
            raise e
        
        return db_obj

    def update_object(self, db: Session, object_id: str, obj_in: MetaObjectUpdate, allow_system_override: bool = False) -> MetaObject:
        obj = self.get_object(db, object_id)
        if not obj:
            raise ValueError("Object not found")

        # Handle name_field update
        if obj_in.name_field is not None:
            validate_identifier_format(obj_in.name_field, "name_field")
            # Verify field exists
            field = db.query(MetaField).filter(
                MetaField.object_id == object_id,
                MetaField.name == obj_in.name_field
            ).first()
            if not field:
                raise ValueError(f"Field '{obj_in.name_field}' does not exist on object '{obj.name}'")

            # Additional validation to ensure the field is appropriate for use as a name/display field
            # 1) Disallow system-managed fields (except uid which is safe)
            system_field_names = {f["name"] for f in self.SYSTEM_FIELDS}
            if field.name in system_field_names and field.name != "uid":
                raise ValueError(
                    f"Field '{obj_in.name_field}' is a system-managed field and cannot be used as the name field. "
                    f"Only 'uid' is allowed among system fields."
                )

            # 2) Ensure the data_type is suitable for display
            # Allow only simple display-friendly types (e.g., Text, Picklist)
            allowed_name_field_types = {"Text", "Picklist"}
            field_data_type = getattr(field, "data_type", None)
            if field_data_type is None:
                raise ValueError(
                    f"Field '{obj_in.name_field}' does not have a valid data_type and cannot be used as the name field."
                )

            # Disallow lookup fields explicitly to avoid circular dependencies in label resolution
            if field_data_type == "Lookup":
                raise ValueError(
                    f"Field '{obj_in.name_field}' is a Lookup field and cannot be used as the name field."
                )

            if field_data_type not in allowed_name_field_types and field.name != "uid":
                raise ValueError(
                    f"Field '{obj_in.name_field}' has data_type '{field_data_type}' and cannot be used as the name field. "
                    f"Allowed types: {', '.join(sorted(allowed_name_field_types))}."
                )
            
            obj.name_field = obj_in.name_field

        # Handle has_record_type change logic
        if obj_in.has_record_type is not None and obj_in.has_record_type != obj.has_record_type:
             if obj.source == "system" and not allow_system_override:
                 raise ValueError("Cannot change 'has_record_type' for system objects")
             
             if obj.has_record_type:
                 # Disabling record type
                 # Check if any data exists for this object
                 count_stmt = text(f"SELECT COUNT(*) FROM data_{obj.name}")
                 count = db.execute(count_stmt).scalar()
                 if count > 0:
                     raise ValueError("Cannot disable record type when object has existing data records")
             
             obj.has_record_type = obj_in.has_record_type
             # If enabling, ensure physical column exists (though create_object_table adds it by default, 
             # older tables or during toggle we ensure it exists)
             if obj.has_record_type:
                 schema_service.ensure_record_type_column(obj.name)

        # Apply permissions logic
        if obj.source == "system":
            # System objects: only label is editable
            if obj_in.label is not None:
                obj.label = obj_in.label
            # Raise error if attempting to modify description
            if obj_in.description is not None:
                raise ValueError("Cannot modify description of a system object")
        else:
            # Custom objects: label and description are editable
            if obj_in.label is not None:
                obj.label = obj_in.label
            if obj_in.description is not None:
                obj.description = obj_in.description

        db.add(obj)
        db.commit()
        db.refresh(obj)
        
        return obj

    def get_objects(self, db: Session, skip: int = 0, limit: int = 100):
        return db.query(MetaObject).offset(skip).limit(limit).all()

    def get_object(self, db: Session, object_id: str):
        return db.query(MetaObject).filter(MetaObject.id == object_id).first()
        
    def get_object_by_name(self, db: Session, name: str):
        return db.query(MetaObject).filter(MetaObject.name == name).first()

    # Record Type Options Management
    def get_record_type_option(self, db: Session, rt_id: str) -> MetaObjectRecordType:
        return db.query(MetaObjectRecordType).filter(MetaObjectRecordType.id == rt_id).first()

    def add_record_type_option(self, db: Session, object_id: str, rt_in: MetaObjectRecordTypeCreate, allow_system_override: bool = False) -> MetaObjectRecordType:
        obj = self.get_object(db, object_id)
        if not obj:
            raise ValueError("Object not found")
        
        # Permissions: system object options cannot be added
        if obj.source == "system" and not allow_system_override:
             raise ValueError("Cannot add record types to system objects")

        # Name validation: lowercase letters, numbers, underscores
        if not re.match(r'^[a-z_][a-z0-9_]*$', rt_in.name):
            raise ValueError("Record type name must be lowercase letters, numbers, and underscores.")

        # Check uniqueness
        existing = db.query(MetaObjectRecordType).filter(
            MetaObjectRecordType.object_id == object_id,
            MetaObjectRecordType.name == rt_in.name
        ).first()
        if existing:
            raise ValueError(f"Record type with name '{rt_in.name}' already exists for this object.")

        # Determine order
        max_order = db.query(func.max(MetaObjectRecordType.order)).filter(MetaObjectRecordType.object_id == object_id).scalar()
        next_order = (max_order or 0) + 1

        db_rt = MetaObjectRecordType(
            object_id=object_id,
            name=rt_in.name,
            label=rt_in.label,
            description=rt_in.description,
            source=rt_in.source,
            order=next_order
        )
        db.add(db_rt)
        db.commit()
        db.refresh(db_rt)
        return db_rt

    def update_record_type_option(self, db: Session, rt_id: str, rt_in: MetaObjectRecordTypeUpdate) -> MetaObjectRecordType:
        rt = self.get_record_type_option(db, rt_id)
        if not rt:
            raise ValueError("Record type not found")
        
        obj = self.get_object(db, rt.object_id)
        
        # Permission logic
        if rt.source == "system" and obj.source == "system":
            if rt_in.label is not None:
                rt.label = rt_in.label
            # Description changes are ignored for locked system record types
        else:
            if rt_in.label is not None:
                rt.label = rt_in.label
            if rt_in.description is not None:
                rt.description = rt_in.description
        
        db.add(rt)
        db.commit()
        db.refresh(rt)
        return rt

    def delete_record_type_option(self, db: Session, rt_id: str) -> bool:
        rt = self.get_record_type_option(db, rt_id)
        if not rt:
            return False
            
        obj = self.get_object(db, rt.object_id)
        
        if obj.source == "system" or rt.source == "system":
            raise ValueError("Cannot delete system record types")
            
        # Check for data usage
        count_stmt = text(f"SELECT COUNT(*) FROM data_{obj.name} WHERE record_type = :rt_name")
        count = db.execute(count_stmt, {"rt_name": rt.name}).scalar()
        if count > 0:
            raise ValueError(f"Cannot delete record type '{rt.name}' because it is used by {count} records.")
            
        db.delete(rt)
        db.commit()
        return True

    def reorder_record_type_options(self, db: Session, object_id: str, id_list: List[str]) -> List[MetaObjectRecordType]:
        obj = self.get_object(db, object_id)
        if not obj:
             raise ValueError("Object not found")
        
        # System objects usually don't allow reordering if completely locked, but let's allow reorder for custom at least.
        # If system object, maybe allow reorder? Spec says "config uneditable". Let's block for system.
        if obj.source == "system":
             raise ValueError("Cannot reorder record types on system object")

        rts = db.query(MetaObjectRecordType).filter(MetaObjectRecordType.object_id == object_id).all()
        rt_map = {rt.id: rt for rt in rts}
        
        if len(id_list) != len(rts):
             raise ValueError("Must provide all record type IDs for reordering")
             
        for i, rt_id in enumerate(id_list):
            if rt_id in rt_map:
                rt_map[rt_id].order = i
                db.add(rt_map[rt_id])
                
        db.commit()
        return db.query(MetaObjectRecordType).filter(MetaObjectRecordType.object_id == object_id).order_by(MetaObjectRecordType.order).all()


    def get_field(self, db: Session, field_id: str) -> MetaField:
        return db.query(MetaField).filter(MetaField.id == field_id).first()

    def create_field(self, db: Session, object_id: str, field_in: MetaFieldCreate) -> MetaField:
        # Get object to check existence and name
        obj = self.get_object(db, object_id)
        if not obj:
            raise ValueError("Object not found")
        
        # Validate custom prefix
        validate_custom_name(field_in.name, field_in.source, "Field")
        
        # Validate identifier format for SQL safety
        validate_identifier_format(field_in.name, "Field")
            
        options = field_in.options
        if options:
            options = [opt.model_dump() if hasattr(opt, 'model_dump') else opt for opt in options]
            # FR-012: Name format validation for initial options
            for opt in options:
                if not re.match(r'^[a-z_][a-z0-9_]*$', opt['name']):
                    raise ValueError(f"Option name '{opt['name']}' must be lowercase letters, numbers, and underscores, and cannot start with a number.")

        # Validate lookup_object
        if field_in.data_type == "Lookup":
            if not field_in.lookup_object:
                raise ValueError("Lookup field must have a lookup_object specified.")
            # Verify target object exists
            target_obj = self.get_object_by_name(db, field_in.lookup_object)
            if not target_obj:
                raise ValueError(f"Lookup target object '{field_in.lookup_object}' not found.")
        elif field_in.lookup_object:
            raise ValueError("lookup_object can only be set for Lookup fields.")

        # Validate metadata_type
        if field_in.data_type == "Metadata":
            if not field_in.metadata_type:
                raise ValueError("Metadata field must have a metadata_type specified.")
            # We allow creating a metadata field even if the target metadata doesn't exist yet? 
            # Or should we validate it against the current available metadata?
            # The prompt implies a selector, so it should exist. 
            # However, for simplicity and circular dependency avoidance, we might just check format or rely on the fact that it came from the selector.
            # But strictly speaking, we should probably validate it.
            # For now, let's at least enforce the field presence.
            pass
        elif field_in.metadata_type:
            raise ValueError("metadata_type can only be set for Metadata fields.")

        db_field = MetaField(
            object_id=object_id,
            name=field_in.name,
            label=field_in.label,
            description=field_in.description,
            data_type=field_in.data_type,
            options=options,
            lookup_object=field_in.lookup_object,
            metadata_type=field_in.metadata_type,
            is_required=field_in.is_required,
            source=field_in.source
        )
        db.add(db_field)
        db.commit()
        db.refresh(db_field)
        
        # Add column to physical table
        try:
            schema_service.add_column(obj.name, db_field.name, db_field.data_type)
        except Exception as e:
            # Rollback metadata if DDL fails
            db.delete(db_field)
            db.commit()
            raise e
        
        return db_field

    def add_option(self, db: Session, field_id: str, name: str, label: str) -> MetaField:
        field = self.get_field(db, field_id)
        if not field:
            raise ValueError("Field not found")
        if field.data_type != "Picklist":
            raise ValueError("Field is not a Picklist")
        
        if field.source == "system":
            raise ValueError("Cannot modify options of a system field")
        
        # FR-012: Name format validation
        if not re.match(r'^[a-z_][a-z0-9_]*$', name):
            raise ValueError("Option name must be lowercase letters, numbers, and underscores, and cannot start with a number.")

        options = field.options or []
        if any(opt['name'] == name for opt in options):
            raise ValueError(f"Option with name '{name}' already exists.")
        
        # Create a new list to ensure SQLAlchemy detects the change
        new_options = [dict(opt) for opt in options]
        new_options.append({"name": name, "label": label})
        field.options = new_options
        db.add(field)
        db.commit()
        db.refresh(field)
        return field

    def update_option(self, db: Session, field_id: str, name: str, label: str) -> MetaField:
        field = self.get_field(db, field_id)
        if not field:
            raise ValueError("Field not found")
        
        if field.source == "system":
            raise ValueError("Cannot modify options of a system field")
        
        options = field.options or []
        # Create a new list to ensure SQLAlchemy detects the change
        new_options = [dict(opt) for opt in options]
        found = False
        for opt in new_options:
            if opt['name'] == name:
                opt['label'] = label
                found = True
                break
        
        if not found:
            raise ValueError(f"Option with name '{name}' not found.")
        
        field.options = new_options
        db.add(field)
        db.commit()
        db.refresh(field)
        return field

    def delete_option(self, db: Session, field_id: str, name: str) -> MetaField:
        field = self.get_field(db, field_id)
        if not field:
            raise ValueError("Field not found")
        
        if field.source == "system":
            raise ValueError("Cannot modify options of a system field")
        
        options = field.options or []
        new_options = [opt for opt in options if opt['name'] != name]
        
        if len(new_options) == len(options):
            raise ValueError(f"Option with name '{name}' not found.")
        
        field.options = new_options
        db.add(field)
        db.commit()
        db.refresh(field)
        return field

    def reorder_options(self, db: Session, field_id: str, names: List[str]) -> MetaField:
        field = self.get_field(db, field_id)
        if not field:
            raise ValueError("Field not found")
        if field.data_type != "Picklist":
            raise ValueError("Field is not a Picklist")
        
        if field.source == "system":
            raise ValueError("Cannot modify options of a system field")
        
        current_options = field.options or []
        if len(names) != len(current_options):
            raise ValueError("Provided names list must have the same length as current options.")
            
        # Create a map for quick lookup
        options_map = {opt['name']: opt for opt in current_options}
        
        new_options = []
        for name in names:
            if name not in options_map:
                raise ValueError(f"Option with name '{name}' not found in current options.")
            new_options.append(options_map[name])
            
        field.options = new_options
        db.add(field)
        db.commit()
        db.refresh(field)
        return field

    def update_field(self, db: Session, field_id: str, label: Optional[str] = None, is_required: Optional[bool] = None, description: Optional[str] = None) -> MetaField:
        field = self.get_field(db, field_id)
        if not field:
            raise ValueError("Field not found")
        
        # Apply permissions logic
        if field.source == "system":
            # System fields: only label is editable
            if label is not None:
                field.label = label
            # Raise error if attempting to modify restricted fields
            if is_required is not None:
                raise ValueError("Cannot modify 'is_required' of a system field")
            if description is not None:
                raise ValueError("Cannot modify 'description' of a system field")
        else:
            # Custom fields: label, description, is_required are editable
            if label is not None:
                field.label = label
            if is_required is not None:
                field.is_required = is_required
            if description is not None:
                field.description = description
            
        db.add(field)
        db.commit()
        db.refresh(field)
        return field
        
    def delete_object(self, db: Session, object_id: str):
        obj = self.get_object(db, object_id)
        if obj:
            # Drop physical table first
            schema_service.delete_object_table(obj.name)
            db.delete(obj)
            db.commit()
            return True
        return False

    # Role Methods
    def create_role(self, db: Session, role_in: MetaRoleCreate) -> MetaRole:
        # Validate custom prefix
        validate_custom_name(role_in.name, role_in.source, "Role")
        
        existing = db.query(MetaRole).filter(MetaRole.name == role_in.name).first()
        if existing:
            raise ValueError(f"Role with name '{role_in.name}' already exists.")
            
        db_role = MetaRole(
            name=role_in.name,
            label=role_in.label,
            description=role_in.description,
            permissions=role_in.permissions,
            source=role_in.source
        )
        db.add(db_role)
        db.commit()
        db.refresh(db_role)
        return db_role

    def get_roles(self, db: Session, skip: int = 0, limit: int = 100):
        return db.query(MetaRole).offset(skip).limit(limit).all()

    def get_role(self, db: Session, role_id: str):
        return db.query(MetaRole).filter(MetaRole.id == role_id).first()

    def update_role(self, db: Session, role_id: str, role_in: MetaRoleUpdate) -> MetaRole:
        db_role = self.get_role(db, role_id)
        if not db_role:
            return None
        
        update_data = role_in.model_dump(exclude_unset=True)
        for field, value in update_data.items():
            setattr(db_role, field, value)
            
        db.add(db_role)
        db.commit()
        db.refresh(db_role)
        return db_role

    def delete_role(self, db: Session, role_id: str) -> bool:
        db_role = self.get_role(db, role_id)
        if not db_role:
            return False
            
        if db_role.source == "system":
            raise ValueError("Cannot delete system role")
            
        db.delete(db_role)
        db.commit()
        return True

    def get_field_by_name(self, db: Session, object_name: str, field_name: str) -> Optional[MetaField]:
        return db.query(MetaField).join(MetaObject).filter(
            MetaObject.name == object_name,
            MetaField.name == field_name
        ).first()

    def get_metadata_scopes(self) -> List[Dict[str, str]]:
        return [
            {"value": "object", "label": "Object"},
            {"value": "field", "label": "Field"},
            {"value": "role", "label": "Role"},
            {"value": "record_type", "label": "Record Type"},
            {"value": "layout", "label": "Layout"},
            {"value": "list_view", "label": "List View"},
        ]

    def get_all_metadata_options(self, db: Session, metadata_type: Optional[str] = None) -> List[Dict[str, str]]:
        options = []
        
        # Determine scope based on metadata_type
        # Supported scopes: 'object', 'field', 'role', 'layout', 'list_view', 'record_type'
        # Also supports 'role' directly to fetch roles
        
        scope = metadata_type
        
        # 1. Objects
        if not scope or scope == 'object':
            objects = db.query(MetaObject).all()
            for obj in objects:
                options.append({"value": obj.name, "label": obj.label})

        # 2. Fields
        if not scope or scope == 'field':
            if scope == 'field': # Fetch only fields
                 # This might be heavy if not filtered by object, but keeping it simple for now
                 # Optimally we join
                 fields = db.query(MetaField).join(MetaObject).all()
                 for field in fields:
                     options.append({
                        "value": f"{field.object.name}.{field.name}",
                        "label": f"{field.object.label}.{field.label}"
                    })
            elif not scope: # Fetch as part of all
                # Reuse objects query if possible, but here we iterate objects
                # We already fetched objects above if not scope... but let's be careful not to duplicate
                # If scope is None, we iterate everything.
                # To avoid re-querying objects, we can query objects with fields eagerly
                pass # Logic below handles it if we restructure
        
        # To avoid complexity, let's keep it simple and explicit
        
        if not scope:
             # Fetch everything logic (existing)
            objects = db.query(MetaObject).all()
            for obj in objects:
                options.append({"value": obj.name, "label": obj.label})
                for field in obj.fields:
                    options.append({
                        "value": f"{obj.name}.{field.name}",
                        "label": f"{obj.label}.{field.label}"
                    })
                for rt in obj.record_types:
                    options.append({
                        "value": f"{obj.name}.{rt.name}",
                        "label": f"{obj.label}.{rt.label}"
                    })
            
            roles = db.query(MetaRole).all()
            for role in roles:
                 options.append({"value": role.name, "label": role.label})
                 
            layouts = db.query(MetaPageLayout).filter(MetaPageLayout.name.isnot(None)).all()
            for layout in layouts:
                 options.append({"value": layout.name, "label": layout.name}) 
                 
            list_views = db.query(MetaListView).filter(MetaListView.name.isnot(None)).all()
            for lv in list_views:
                 options.append({"value": lv.name, "label": lv.name}) 
                 
            return options

        # Filtered logic
        if scope == 'role':
            roles = db.query(MetaRole).all()
            for role in roles:
                 options.append({"value": role.name, "label": role.label})
        
        elif scope == 'object':
            # Already handled above partly, but let's be explicit
            objects = db.query(MetaObject).all()
            for obj in objects:
                options.append({"value": obj.name, "label": obj.label})
        
        elif scope == 'field':
             fields = db.query(MetaField).join(MetaObject).all()
             for field in fields:
                 options.append({
                    "value": f"{field.object.name}.{field.name}",
                    "label": f"{field.object.label}.{field.label}"
                })
        
        elif scope == 'record_type':
             rts = db.query(MetaObjectRecordType).join(MetaObject).all()
             for rt in rts:
                options.append({
                    "value": f"{rt.object.name}.{rt.name}",
                    "label": f"{rt.object.label}.{rt.label}"
                })
                
        elif scope == 'layout':
            layouts = db.query(MetaPageLayout).filter(MetaPageLayout.name.isnot(None)).all()
            for layout in layouts:
                 options.append({"value": layout.name, "label": layout.name})
                 
        elif scope == 'list_view':
            list_views = db.query(MetaListView).filter(MetaListView.name.isnot(None)).all()
            for lv in list_views:
                 options.append({"value": lv.name, "label": lv.name}) 
             
        return options

meta_service = MetaService()