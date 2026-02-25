import pytest
from unittest.mock import MagicMock
from app.services.dal_service import dal_service, QueryParseError, DataLayerError, Record

# Mock Provider
class MockProvider:
    def get_object_by_name(self, db, name):
        if name == "account":
            return MagicMock(name="account")
        return None

    def get_field_by_name(self, db, object_name, field_name):
        if object_name == "account":
            valid_fields = ["name", "status", "type", "created_on", "owner", "uid", "id"]
            if field_name in valid_fields:
                return MagicMock(name=field_name)
        return None

@pytest.fixture
def setup_dal():
    original_provider = dal_service.metadata_provider
    dal_service.set_provider(MockProvider())
    yield dal_service
    dal_service.set_provider(original_provider)

def test_dsl_complex_conditions(setup_dal):
    # Just verify parsing doesn't crash and generates SQL (mock db execute)
    db = MagicMock()
    # Mock result
    db.execute.return_value.mappings.return_value.all.return_value = [{"name": "A"}]
    
    dsl = "SELECT name FROM account WHERE (status = 'active' OR type = 'vip') AND created_on > '2023-01-01'"
    dal_service.query(db, dsl)
    
    # Check generated SQL in call args
    call_args = db.execute.call_args
    sql = str(call_args[0][0])
    assert "SELECT" in sql
    assert "FROM data_account" in sql
    assert "OR" in sql
    assert "AND" in sql

def test_dsl_security_wildcard(setup_dal):
    db = MagicMock()
    dsl = "SELECT * FROM account"
    with pytest.raises(QueryParseError, match=r"Wildcard '\*' is not supported"):
        dal_service.query(db, dsl)

def test_dsl_security_invalid_field_select(setup_dal):
    db = MagicMock()
    dsl = "SELECT secret FROM account"
    with pytest.raises(QueryParseError, match="Field 'secret' not found"):
        dal_service.query(db, dsl)

def test_dsl_security_invalid_field_where(setup_dal):
    db = MagicMock()
    dsl = "SELECT name FROM account WHERE secret = '1'"
    with pytest.raises(QueryParseError, match="Field 'secret' not found"):
        dal_service.query(db, dsl)

def test_dsl_security_invalid_field_order(setup_dal):
    db = MagicMock()
    dsl = "SELECT name FROM account ORDER BY secret"
    with pytest.raises(QueryParseError, match="Field 'secret' not found"):
        dal_service.query(db, dsl)

def test_dsl_security_invalid_object(setup_dal):
    db = MagicMock()
    dsl = "SELECT name FROM unknown_table"
    with pytest.raises(DataLayerError, match="Object 'unknown_table' not found"):
        dal_service.query(db, dsl)

def test_dsl_parameter_binding(setup_dal):
    db = MagicMock()
    db.execute.return_value.mappings.return_value.all.return_value = []
    
    dsl = "SELECT name FROM account WHERE status = :status"
    params = {"status": "active"}
    dal_service.query(db, dsl, params)
    
    # Check params passed to db.execute
    call_args = db.execute.call_args
    assert call_args[0][1] == params
