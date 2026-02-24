from app.services.dal_service import Record
import pytest
from pydantic import BaseModel

def test_record_attribute_access():
    record = Record({"name": "Test", "val": 123})
    assert record.name == "Test"
    assert record["val"] == 123
    
    with pytest.raises(AttributeError):
        _ = record.missing
    
    with pytest.raises(KeyError):
        _ = record["missing"]

def test_record_dirty_checking():
    record = Record({"name": "Original", "nested": {"a": 1}})
    assert not record.is_dirty()
    
    # No change
    record.name = "Original"
    assert not record.is_dirty()
    
    # Change
    record.name = "Changed"
    assert record.is_dirty()
    assert record.get_changes() == {"name": "Changed"}
    
    # Nested change (ignored in tracking, but modifies data)
    record.nested["a"] = 2
    assert record.get_changes() == {"name": "Changed"} 
    
    # Top level change to DIFFERENT value
    record.nested = {"a": 3}
    changes = record.get_changes()
    assert "nested" in changes
    assert changes["nested"] == {"a": 3}

def test_record_serialization():
    from pydantic import ConfigDict
    record = Record({"name": "Test"})
    assert record.to_dict() == {"name": "Test"}
    
    class Model(BaseModel):
        model_config = ConfigDict(from_attributes=True)
        name: str
        
    m = Model.model_validate(record)
    assert m.name == "Test"
