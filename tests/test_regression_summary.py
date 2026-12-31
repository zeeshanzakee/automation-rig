import pytest
from engine.reporting import canonical_report_json


def test_unstructured_text_is_not_a_report():
    with pytest.raises(ValueError, match="execution_report_invalid"):
        canonical_report_json({"notes": "unknown"})
