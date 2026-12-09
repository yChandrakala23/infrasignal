"""Unit tests for dashcam pipeline logic — deduplication and report matching.

Task 16.1: example-based unit tests (no Hypothesis; property tests are 16.2–16.5).
Requirements: 7.1, 7.2, 7.3, 8.1, 8.2, 9.2, 19.2, 19.3, 19.4
"""

from datetime import datetime, timezone, timedelta
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from app.dashcam_pipeline import RawDetection, deduplicate, match_reports


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_BASE_TS = datetime(2024, 6, 1, 12, 0, 0, tzinfo=timezone.utc)

# Bangalore city-centre anchor used by all spatial tests
_LAT = 12.971598
_LON = 77.594562


def _ts(second: int = 0) -> datetime:
    return _BASE_TS + timedelta(seconds=second)


def _det(
    damage_class: str = "D00",
    confidence: float = 0.8,
    lat: float = _LAT,
    lon: float = _LON,
    ts_offset_s: int = 0,
    is_demo: bool = False,
    bbox_norm: list = None,
    model_version: str = "v1",
) -> RawDetection:
    """Build a RawDetection with convenient defaults."""
    return RawDetection(
        damage_class=damage_class,
        confidence=confidence,
        bbox_norm=bbox_norm or [0.1, 0.1, 0.4, 0.4],
        model_version=model_version,
        lat=lat,
        lon=lon,
        frame_timestamp=_ts(ts_offset_s),
        is_demo=is_demo,
    )


def _mock_report(id: int, lat: float, lon: float):
    """Lightweight stand-in for a Report ORM row."""
    return SimpleNamespace(id=id, lat=lat, lon=lon)


# ---------------------------------------------------------------------------
# Deduplication tests
# ---------------------------------------------------------------------------


class TestDeduplicate:
    def test_same_class_within_radius_and_time_merged(self):
        """Two same-class detections within 10 m and 5 s merge into one."""
        d1 = _det(damage_class="D00", confidence=0.7, ts_offset_s=0)
        # Place d2 ~5 m north (~0.000045 degrees latitude ≈ 5 m)
        d2 = _det(damage_class="D00", confidence=0.9, lat=_LAT + 0.000045, ts_offset_s=5)

        result = deduplicate([d1, d2])

        assert len(result) == 1

    def test_different_classes_not_merged(self):
        """Two detections of different classes at the same location and time are both kept."""
        d1 = _det(damage_class="D00", confidence=0.8, ts_offset_s=0)
        d2 = _det(damage_class="D10", confidence=0.8, ts_offset_s=0)

        result = deduplicate([d1, d2])

        assert len(result) == 2
        classes = {d.damage_class for d in result}
        assert classes == {"D00", "D10"}

    def test_same_class_outside_radius_not_merged(self):
        """Two same-class detections more than DEDUPE_RADIUS_M apart are both kept."""
        # ~20 m north: 0.000180 degrees latitude ≈ 20 m
        d1 = _det(damage_class="D20", confidence=0.8, ts_offset_s=0)
        d2 = _det(damage_class="D20", confidence=0.8, lat=_LAT + 0.000180, ts_offset_s=0)

        result = deduplicate([d1, d2])

        assert len(result) == 2

    def test_merge_survivor_has_max_confidence(self):
        """When two detections merge, the survivor has the higher confidence value."""
        # Lower-confidence detection arrives first
        low_conf = _det(damage_class="D40", confidence=0.55, ts_offset_s=0)
        high_conf = _det(damage_class="D40", confidence=0.95, lat=_LAT + 0.000045, ts_offset_s=3)

        result = deduplicate([low_conf, high_conf])

        assert len(result) == 1
        assert result[0].confidence == pytest.approx(0.95)

    def test_three_detections_partial_merge(self):
        """First two detections merge; the third (different class) survives independently."""
        d1 = _det(damage_class="D00", confidence=0.7, ts_offset_s=0)
        d2 = _det(damage_class="D00", confidence=0.9, lat=_LAT + 0.000045, ts_offset_s=4)
        d3 = _det(damage_class="D10", confidence=0.6, ts_offset_s=1)  # different class

        result = deduplicate([d1, d2, d3])

        assert len(result) == 2
        classes = {d.damage_class for d in result}
        assert classes == {"D00", "D10"}

    def test_empty_input_returns_empty(self):
        """deduplicate([]) returns an empty list."""
        assert deduplicate([]) == []

    def test_same_class_outside_time_window_not_merged(self):
        """Two same-class detections within radius but > 10 s apart are not merged."""
        d1 = _det(damage_class="D00", confidence=0.8, ts_offset_s=0)
        d2 = _det(damage_class="D00", confidence=0.9, lat=_LAT + 0.000045, ts_offset_s=15)

        result = deduplicate([d1, d2])

        assert len(result) == 2

    def test_single_detection_unchanged(self):
        """A single-element list passes through unchanged."""
        d = _det(confidence=0.75)
        result = deduplicate([d])

        assert len(result) == 1
        assert result[0].confidence == pytest.approx(0.75)

    def test_output_length_never_exceeds_input(self):
        """Output length is always <= input length for a mixed list."""
        detections = [
            _det(damage_class="D00", confidence=0.7, ts_offset_s=0),
            _det(damage_class="D00", confidence=0.9, lat=_LAT + 0.000045, ts_offset_s=3),
            _det(damage_class="D10", confidence=0.6, ts_offset_s=0),
            _det(damage_class="D20", confidence=0.5, ts_offset_s=0),
        ]
        result = deduplicate(detections)
        assert len(result) <= len(detections)


# ---------------------------------------------------------------------------
# Report matching tests
# ---------------------------------------------------------------------------


class TestMatchReports:
    """Tests for match_reports() — these mock `spatial.reports_near` to avoid
    a real database."""

    def test_detection_near_report_gets_matched(self):
        """A detection within 25 m of a report gets matched_report_id set."""
        nearby = _mock_report(id=42, lat=_LAT + 0.000045, lon=_LON)  # ~5 m away

        det = _det()
        with patch("app.dashcam_pipeline.reports_near", return_value=[nearby]):
            match_reports(db=None, detections=[det])

        assert det.matched_report_id == 42

    def test_detection_far_from_reports_unmatched(self):
        """A detection with no nearby reports keeps matched_report_id = None."""
        det = _det()
        with patch("app.dashcam_pipeline.reports_near", return_value=[]):
            match_reports(db=None, detections=[det])

        assert det.matched_report_id is None

    def test_matched_to_nearest_of_two_reports(self):
        """When two reports qualify, the detection is matched to the closer one."""
        near = _mock_report(id=10, lat=_LAT + 0.000045, lon=_LON)   # ~5 m
        far  = _mock_report(id=20, lat=_LAT + 0.000180, lon=_LON)   # ~20 m

        det = _det()
        # Both within the radius — reports_near would return both
        with patch("app.dashcam_pipeline.reports_near", return_value=[far, near]):
            match_reports(db=None, detections=[det])

        assert det.matched_report_id == 10  # nearer report wins

    def test_multiple_detections_matched_independently(self):
        """Each detection is matched to its own closest report independently."""
        report_a = _mock_report(id=1, lat=_LAT,              lon=_LON)
        report_b = _mock_report(id=2, lat=_LAT + 0.001,     lon=_LON)

        det_a = _det(lat=_LAT,          lon=_LON)
        det_b = _det(lat=_LAT + 0.001, lon=_LON)

        def _side_effect(db, lat, lon, radius_m, since=None):
            # Return the geographically appropriate report for each call
            if abs(lat - _LAT) < 0.0005:
                return [report_a]
            return [report_b]

        with patch("app.dashcam_pipeline.reports_near", side_effect=_side_effect):
            match_reports(db=None, detections=[det_a, det_b])

        assert det_a.matched_report_id == 1
        assert det_b.matched_report_id == 2

    def test_match_returns_same_list(self):
        """match_reports returns the same list object it received."""
        det = _det()
        detections = [det]
        with patch("app.dashcam_pipeline.reports_near", return_value=[]):
            returned = match_reports(db=None, detections=detections)

        assert returned is detections


# ---------------------------------------------------------------------------
# Status invariant tests
# ---------------------------------------------------------------------------


class TestStatusInvariants:
    def test_raw_detection_is_demo_defaults_false(self):
        """RawDetection created without is_demo=True has is_demo=False."""
        det = _det()
        assert det.is_demo is False

    def test_raw_detection_reviewed_fields_absent(self):
        """RawDetection has no reviewed_by or reviewed_at attributes (those live on the ORM row)."""
        det = _det()
        assert not hasattr(det, "reviewed_by")
        assert not hasattr(det, "reviewed_at")

    def test_raw_detection_initial_matched_report_id_none(self):
        """A freshly built RawDetection has matched_report_id = None."""
        det = _det()
        assert det.matched_report_id is None

    def test_dedup_survivor_confidence_is_max_of_group(self):
        """The survivor from a merged group has confidence == max(group confidences)."""
        confidences = [0.55, 0.72, 0.91, 0.63]
        # All at essentially the same location and within 5 s of each other
        detections = [
            _det(damage_class="D00", confidence=c, lat=_LAT + i * 0.000010, ts_offset_s=i)
            for i, c in enumerate(confidences)
        ]

        result = deduplicate(detections)

        # All four should merge (each is within 10 m of the anchor and within 10 s)
        assert len(result) == 1
        assert result[0].confidence == pytest.approx(max(confidences))

    def test_dedup_does_not_create_new_detections(self):
        """Every object in the output of deduplicate was present in the input."""
        detections = [
            _det(damage_class="D00", confidence=0.7, ts_offset_s=0),
            _det(damage_class="D10", confidence=0.8, ts_offset_s=0),
        ]
        result = deduplicate(detections)
        for d in result:
            assert d in detections
