"""Pure-function tests for the Entry Agent calibration report (no DB, no LLM)."""

from scripts.analyze_ai_calibration import bucketize, correlation
from app.automation.entry_agent import deterministic_entry_size_multiplier


def test_bucketize_groups_by_confidence_band():
    rows = [(72.0, 1.0), (72.0, -1.0), (81.0, 2.0), (90.0, -0.5)]
    out = {b["bucket"]: b for b in bucketize(rows)}
    assert out["70-75"]["n"] == 2 and out["70-75"]["win_rate_pct"] == 50.0 and out["70-75"]["avg_r"] == 0.0
    assert out["80-85"]["n"] == 1 and out["80-85"]["win_rate_pct"] == 100.0
    assert out["85-100"]["n"] == 1 and out["85-100"]["avg_r"] == -0.5
    assert out["0-70"]["n"] == 0 and out["0-70"]["avg_r"] is None


def test_correlation_handles_degenerate_inputs():
    assert correlation([(70.0, 1.0), (80.0, -1.0)]) is None  # fewer than 3 rows
    assert correlation([(70.0, 1.0), (70.0, -1.0), (70.0, 0.5)]) is None  # zero variance in confidence
    assert correlation([(70.0, -1.0), (80.0, 0.0), (90.0, 1.0)]) == 1.0


def test_deterministic_size_only_reduces_when_streak_threshold_reached():
    # Feature off or multiplier 1.0 -> full size regardless of losses
    assert deterministic_entry_size_multiplier(10, 0, 0.6) == 1.0
    assert deterministic_entry_size_multiplier(10, 3, 1.0) == 1.0
    # Below threshold -> full size
    assert deterministic_entry_size_multiplier(2, 3, 0.6) == 1.0
    # At/above threshold -> configured multiplier, clamped to [0.5, 1.0]
    assert deterministic_entry_size_multiplier(3, 3, 0.6) == 0.6
    assert deterministic_entry_size_multiplier(5, 3, 0.2) == 0.5
