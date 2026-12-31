import pytest
from engine.ci_insights import inspect


def test_invalid_lane_rejected_before_reading_results(tmp_path):
    (tmp_path / "ci-evidence.json").write_text('{"lane":"personal","mode":"full"}')
    with pytest.raises(ValueError, match="invalid_ci_evidence"):
        inspect(tmp_path)
