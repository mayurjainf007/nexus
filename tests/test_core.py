from nexus.core import extract_requirements

def test_requirements():
    result = extract_requirements('1. Authenticate users\n\n- Record audit events')
    assert [(r.id,r.text) for r in result] == [('REQ-001','Authenticate users'),('REQ-002','Record audit events')]

def test_empty():
    assert extract_requirements(' \n') == []
