# Design Document

## Overview

The Dashcam feature adds an AI-powered road damage detection pipeline to InfraSignal. Officers upload dashcam footage with GPS track data; the backend samples frames, runs YOLOv8n inference, geotags detections, deduplicates consecutive hits from the same physical defect, and cross-references results against existing citizen reports. Every detection starts life as `status=unverified` and must be explicitly confirmed or rejected by a human officer before it carries any weight in reporting.

The feature is **fully additive**: it introduces two new database tables, one new router, four new Python modules, and a static page under `/gov`. No existing routes, models, or tests are modified.

### How it fits alongside the existing system

```
Citizen app (/citizen)              Officer portal (/gov)
  │                                   │
  │  POST /api/public/reports          │  POST /api/gov/dashcam/sessions  ◄─── Officer uploads
  │                                   │        │
  ▼                                   │        ▼
Report (lat/lon, photo, category)     │  DashcamSession (video/images + GPS track)
  │                                   │        │
  │  clustering.py (DBSCAN)           │  dashcam_pipeline.py
  │                                   │   ├─ frame extraction (cv2)
  ▼                                   │   ├─ GPS interpolation (dashcam_gps.py)
Cluster → Alert                       │   ├─ YOLOv8n inference (dashcam_detector.py)
                                      │   ├─ confidence filter
                                      │   ├─ deduplication
                                      │   └─ report matching → DashcamDetection
                                      │
                                      │  GET  /api/gov/dashcam/detections
                                      │  PATCH /api/gov/dashcam/detections/{id}/review
                                      │  GET  /api/gov/dashcam/stats
```

The report matcher reuses `spatial.haversine_m` and `spatial.reports_near` from the existing spatial module, keeping spatial logic in one place.

---

## Architecture

### Component diagram

```
┌─────────────────────────────────────────────────────────────────┐
│  POST /api/gov/dashcam/sessions                                 │
│  (multipart: video|images, track_file, is_demo)                 │
└───────────────────────┬─────────────────────────────────────────┘
                        │
                        ▼
              ┌──────────────────┐
              │  routers/        │  validates auth (officer dep),
              │  dashcam.py      │  saves upload, creates Session,
              │                  │  spawns background thread
              └────────┬─────────┘
                       │
                       ▼
              ┌──────────────────────────────────────────────────┐
              │  dashcam_pipeline.py  (orchestrator)             │
              │                                                  │
              │  1. dashcam_gps.py ──► parse_gpx / parse_csv    │
              │                        / extract_exif            │
              │  2. dashcam_detector.py ► extract_frames (cv2)  │
              │  3. dashcam_gps.py ──► interpolate_position      │
              │  4. dashcam_detector.py ► run_inference (YOLO)  │
              │  5. confidence_filter                            │
              │  6. deduplicate                                  │
              │  7. match_reports (spatial.reports_near)        │
              │  8. persist DashcamDetection rows               │
              └──────────────────────────────────────────────────┘
```

### File / module layout

```
backend/
  app/
    dashcam_gps.py          ← GPX/CSV/EXIF parsing, interpolation, serializers
    dashcam_detector.py     ← lazy model load, frame extraction, inference
    dashcam_pipeline.py     ← pipeline orchestrator, dedup, match, persist
    routers/
      dashcam.py            ← FastAPI router (upload, list, review, stats)
  migrations/
    versions/
      0006_dashcam.py       ← Alembic migration for two new tables

static/
  gov/
    dashcam.html            ← Detection list + Leaflet map

scripts/
  dashcam/
    prepare_dataset.py      ← download RDD2022 India subset, YOLO format
    train.py                ← training with checkpoint resume
    evaluate.py             ← P/R/mAP, confusion matrix, failure images
    train_colab.ipynb       ← Colab/Kaggle notebook

tests/
  test_dashcam_gps.py
  test_dashcam_pipeline.py
  test_dashcam_api.py

docs/
  dashcam.md
```

---

## Components and Interfaces

### dashcam_gps.py

```python
@dataclass
class TrackPoint:
    ts: datetime           # UTC, timezone-aware
    lat: float
    lon: float
    interp_method: str     # "gpx_waypoint", "csv_row", "exif", "linear", "clamp_start", "clamp_end"

def parse_gpx(content: bytes) -> list[TrackPoint]
def parse_csv(content: bytes) -> list[TrackPoint]
def extract_exif_track(image_paths: list[Path]) -> list[TrackPoint]
def interpolate_position(track: list[TrackPoint], ts: datetime) -> TrackPoint
def serialize_gpx(track: list[TrackPoint]) -> str    # round-trip counterpart
def serialize_csv(track: list[TrackPoint]) -> str    # round-trip counterpart
```

`parse_gpx` uses `xml.etree.ElementTree` (stdlib only, no gpxpy).
`parse_csv` uses `pandas.read_csv`; required columns are `timestamp`, `lat`, `lon`.
`extract_exif_track` uses `Pillow` to read `GPSInfo` from EXIF.

`interpolate_position` raises `ValueError` if the track has fewer than 1 point; it logs a warning (but does not raise) if the nearest surrounding gap exceeds 60 seconds, recording `interp_method="linear_gap_flagged"`.

### dashcam_detector.py

```python
_model: "YOLO | None" = None   # module-level, populated lazily

def load_model() -> bool          # returns True if model loaded, False if path missing
def extract_frames(video_path: Path, fps: float = 1.0) -> Iterator[tuple[datetime, np.ndarray]]
def run_inference(frame: np.ndarray) -> list[Detection]

@dataclass
class Detection:
    damage_class: str              # D00 | D10 | D20 | D40
    confidence: float              # 0.0 – 1.0
    bbox_norm: list[float]         # [x1, y1, x2, y2] normalized 0-1
    model_version: str
```

`load_model` is called once at startup from `main.py`. If `DASHCAM_MODEL_PATH` is absent or the file does not exist, it logs `WARNING dashcam: model weights not found at {path}; detection disabled` and leaves `_model = None`.

`extract_frames` uses OpenCV (`cv2.VideoCapture`). It yields `(timestamp, frame_array)` where the timestamp is derived from the video's start time (read from filename or metadata) plus `frame_index / fps`.

`run_inference` returns an empty list if `_model is None`. Class labels are mapped from YOLO class indices to `D00/D10/D20/D40` via a fixed dict.

### dashcam_pipeline.py

```python
def run_pipeline(session_id: int, db_session) -> dict   # returns summary stats
```

The pipeline is designed so each stage logs its own errors and sets `DashcamSession.status` to `"failed"` if a critical error occurs (e.g. GPS parse failure). Partial failures during inference (a single bad frame) are logged at `WARNING` level and skipped, not halted.

**Deduplication algorithm:**

1. Sort all detections by `frame_timestamp` ascending.
2. Group by `damage_class`.
3. Within each group, iterate forward. For each unmerged detection `d`, collect all subsequent detections `d'` where `haversine_m(d.lat, d.lon, d'.lat, d'.lon) <= DASHCAM_DEDUPE_RADIUS_M` AND `abs((d'.frame_timestamp - d.frame_timestamp).total_seconds()) <= 10`.
4. The survivor is the detection with the highest `confidence` in the group. All others are dropped.

**Report matching algorithm:**

Uses `spatial.reports_near(db, lat, lon, DASHCAM_MATCH_RADIUS_M)` which handles the PostGIS/Shapely dual-backend pattern already established in the codebase. Additionally filters to reports created within the last 90 days. If multiple reports qualify, the nearest is selected.

### routers/dashcam.py

```python
router = APIRouter(prefix="/api/gov/dashcam", tags=["dashcam"])

POST   /sessions          # upload, create session, trigger pipeline in background thread
GET    /detections        # paginated list with filters
PATCH  /detections/{id}/review   # confirm or reject
GET    /stats             # aggregated statistics
```

All endpoints require the existing `officer` dependency from `deps.py` (accepts officer, authority, admin roles). Upload uses `BackgroundTasks` so the response (HTTP 202) is returned immediately while processing runs asynchronously.

The router is registered in `main.py` alongside existing routers:

```python
from .routers import auth, public, gov, authority, admin, collection, dashcam
# ...
for r in (auth.router, public.router, gov.router, collection.router,
          authority.router, admin.router, dashcam.router):
    app.include_router(r)
```

---

## Data Models

### DashcamSession

```python
class DashcamSession(Base):
    __tablename__ = "dashcam_sessions"
    id              = Column(Integer, primary_key=True)
    uploaded_by     = Column(Integer, ForeignKey("users.id"), nullable=False)
    created_at      = Column(DateTime, default=now)
    status          = Column(String(20), default="queued", index=True)
    # queued | processing | done | failed
    is_demo         = Column(Boolean, default=False)
    track_format    = Column(String(10))          # gpx | csv | exif
    video_filename  = Column(String(300))         # original filename; None for image batch
    frame_count     = Column(Integer)             # populated after extraction
    detection_count = Column(Integer)             # populated after pipeline
    error_message   = Column(Text)                # set on failure
    stored_path     = Column(String(500))         # directory holding frame crops
```

### DashcamDetection

```python
class DashcamDetection(Base):
    __tablename__ = "dashcam_detections"
    id              = Column(Integer, primary_key=True)
    source_id       = Column(Integer, ForeignKey("dashcam_sessions.id"),
                             nullable=False, index=True)
    frame_timestamp = Column(DateTime, nullable=False, index=True)
    lat             = Column(Float, nullable=False)
    lon             = Column(Float, nullable=False)
    damage_class    = Column(String(4), nullable=False, index=True)
    # D00 | D10 | D20 | D40
    confidence      = Column(Float, nullable=False)
    bbox            = Column(JSON, nullable=False)
    # [x1, y1, x2, y2] normalized 0-1 from YOLO output
    frame_crop_path = Column(String(500))
    model_version   = Column(String(80), nullable=False)
    is_demo         = Column(Boolean, default=False, nullable=False)
    status          = Column(String(20), default="unverified", nullable=False, index=True)
    # unverified | confirmed | rejected
    reviewed_by     = Column(Integer, ForeignKey("users.id"))
    reviewed_at     = Column(DateTime)
    matched_report_id = Column(Integer, ForeignKey("reports.id"), index=True)
    __table_args__  = (
        Index("ix_dashcam_det_latlon", "lat", "lon"),
        Index("ix_dashcam_det_status_ts", "status", "frame_timestamp"),
    )
```

### Alembic migration 0006

```python
# migrations/versions/0006_dashcam.py
revision = "0006"
down_revision = "0005"

def upgrade():
    op.create_table(
        "dashcam_sessions",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("uploaded_by", sa.Integer, sa.ForeignKey("users.id"), nullable=False),
        sa.Column("created_at", sa.DateTime),
        sa.Column("status", sa.String(20), default="queued"),
        sa.Column("is_demo", sa.Boolean, default=False),
        sa.Column("track_format", sa.String(10)),
        sa.Column("video_filename", sa.String(300)),
        sa.Column("frame_count", sa.Integer),
        sa.Column("detection_count", sa.Integer),
        sa.Column("error_message", sa.Text),
        sa.Column("stored_path", sa.String(500)),
    )
    op.create_table(
        "dashcam_detections",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("source_id", sa.Integer, sa.ForeignKey("dashcam_sessions.id"),
                  nullable=False),
        sa.Column("frame_timestamp", sa.DateTime, nullable=False),
        sa.Column("lat", sa.Float, nullable=False),
        sa.Column("lon", sa.Float, nullable=False),
        sa.Column("damage_class", sa.String(4), nullable=False),
        sa.Column("confidence", sa.Float, nullable=False),
        sa.Column("bbox", sa.JSON, nullable=False),
        sa.Column("frame_crop_path", sa.String(500)),
        sa.Column("model_version", sa.String(80), nullable=False),
        sa.Column("is_demo", sa.Boolean, default=False, nullable=False),
        sa.Column("status", sa.String(20), default="unverified", nullable=False),
        sa.Column("reviewed_by", sa.Integer, sa.ForeignKey("users.id")),
        sa.Column("reviewed_at", sa.DateTime),
        sa.Column("matched_report_id", sa.Integer, sa.ForeignKey("reports.id")),
    )
    op.create_index("ix_dashcam_sessions_status", "dashcam_sessions", ["status"])
    op.create_index("ix_dashcam_det_source", "dashcam_detections", ["source_id"])
    op.create_index("ix_dashcam_det_ts", "dashcam_detections", ["frame_timestamp"])
    op.create_index("ix_dashcam_det_class", "dashcam_detections", ["damage_class"])
    op.create_index("ix_dashcam_det_status", "dashcam_detections", ["status"])
    op.create_index("ix_dashcam_det_matched", "dashcam_detections", ["matched_report_id"])
    op.create_index("ix_dashcam_det_latlon", "dashcam_detections", ["lat", "lon"])
    op.create_index("ix_dashcam_det_status_ts", "dashcam_detections",
                    ["status", "frame_timestamp"])
    # PostGIS geometry column (no-op on SQLite via try/except in migration)
    try:
        op.execute("""
            ALTER TABLE dashcam_detections
            ADD COLUMN geom geometry(Point, 4326)
        """)
        op.execute("""
            UPDATE dashcam_detections
            SET geom = ST_SetSRID(ST_MakePoint(lon, lat), 4326)
        """)
        op.execute("""
            CREATE INDEX ix_dashcam_det_geom
            ON dashcam_detections USING GIST (geom)
        """)
    except Exception:
        pass


def downgrade():
    op.drop_table("dashcam_detections")
    op.drop_table("dashcam_sessions")
```

### Relationships to Report

`DashcamDetection.matched_report_id` is a nullable FK to `reports.id`. It is set by the report matcher; `NULL` means the detection is a new unreported issue. The `Report` model is **not modified** — the relationship is one-directional (Detection → Report) to avoid touching tested code.

---

## Correctness Properties

*A property is a characteristic or behavior that should hold true across all valid executions of a system — essentially, a formal statement about what the system should do. Properties serve as the bridge between human-readable specifications and machine-verifiable correctness guarantees.*

### Property 1: Frame extraction count for image batches

*For any* batch of N images provided to the frame extractor, the extractor shall produce exactly N frames with no additions or omissions.

**Validates: Requirements 2.2**

### Property 2: Frame timestamp preservation

*For any* extracted frame, the frame's timestamp shall equal the source timestamp from which it was extracted, with no loss or mutation.

**Validates: Requirements 2.3**

### Property 3: GPS interpolation lies on the segment

*For any* GPS track with two or more points and any query timestamp T that falls between two consecutive track points P1 (time t1) and P2 (time t2), the interpolated latitude and longitude shall be the weighted linear combination `P1 + (T - t1) / (t2 - t1) * (P2 - P1)`, within floating-point tolerance of 1e-6 degrees.

**Validates: Requirements 3.1**

### Property 4: GPS clamp at track start

*For any* GPS track and any query timestamp strictly before the first track point's timestamp, the returned position shall equal the first track point's latitude and longitude exactly.

**Validates: Requirements 3.2**

### Property 5: GPS clamp at track end

*For any* GPS track and any query timestamp strictly after the last track point's timestamp, the returned position shall equal the last track point's latitude and longitude exactly.

**Validates: Requirements 3.3**

### Property 6: Confidence filter admits only qualifying detections

*For any* set of raw detections and any confidence threshold T (0 ≤ T ≤ 1), every detection in the filtered output shall have `confidence >= T`, and every detection with `confidence < T` shall be absent from the output.

**Validates: Requirements 6.1**

### Property 7: Deduplication never inflates detection count

*For any* non-empty list of input detections, the deduplicated output list shall have length ≤ the input list length, and every detection in the output shall have appeared in the input.

**Validates: Requirements 7.1**

### Property 8: Deduplication retains maximum confidence

*For any* group of same-class detections that the deduplicator merges (i.e., all pairwise within DASHCAM_DEDUPE_RADIUS_M and 10 seconds), the single surviving detection's confidence shall equal the maximum confidence among all detections in the merged group.

**Validates: Requirements 7.2**

### Property 9: New detections start unverified

*For any* detection created by the pipeline, the initial `status` field shall be `"unverified"` with `reviewed_by` and `reviewed_at` both null.

**Validates: Requirements 9.2**

### Property 10: Status filter returns only matching records

*For any* set of persisted detections and any valid status value S in `{unverified, confirmed, rejected}`, the list API with `status=S` shall return only detections whose `status` field equals S, with no detections of a different status included.

**Validates: Requirements 10.2**

### Property 11: Date range filter returns only in-range records

*For any* set of persisted detections and any date range [d1, d2], the list API with that range filter applied shall return only detections whose `frame_timestamp` satisfies `d1 <= frame_timestamp <= d2`.

**Validates: Requirements 10.3**

### Property 12: Statistics counts are consistent

*For any* set of persisted detections, the sum of detection counts across all status groups returned by the stats endpoint shall equal the total detection count, and the confirmation rate shall equal `confirmed / (confirmed + rejected)` when at least one reviewed detection exists (and 0 or null otherwise).

**Validates: Requirements 12.1, 12.3**

### Property 13: GPX round-trip equivalence

*For any* valid GPX track object (list of TrackPoints parsed from a GPX document), serializing it with `serialize_gpx` and then parsing the result with `parse_gpx` shall produce an equivalent track: same number of points, same timestamps (to the nearest second), and same latitude/longitude (to within 1e-6 degrees).

**Validates: Requirements 23.4**

### Property 14: CSV round-trip equivalence

*For any* valid CSV track object (list of TrackPoints parsed from a CSV document), serializing it with `serialize_csv` and then parsing the result with `parse_csv` shall produce an equivalent track: same number of points, same timestamps (to the nearest second), and same latitude/longitude (to within 1e-6 degrees).

**Validates: Requirements 24.4**

---

## Error Handling

| Scenario | Behavior |
|---|---|
| Model weights file missing at startup | `load_model()` logs WARNING, sets `_model = None`, app starts normally |
| Upload with no usable GPS | Router returns HTTP 400 with `{"detail": "No usable GPS data found"}` |
| GPS track parse failure | `DashcamSession.status = "failed"`, `error_message` set, 0 detections created |
| Single bad frame during inference | Frame skipped, warning logged, pipeline continues |
| `_model is None` at upload time | Router returns HTTP 503 with `{"detail": "Detection unavailable: model weights not loaded"}` |
| DB write failure during persist | Transaction rolled back; session marked `failed` |
| Video file too large (> 2 GB) | Multipart upload is rejected at the router with HTTP 413 before processing |
| Confidence threshold env var invalid | `float()` parse; falls back to default 0.5 with a WARNING log |

All errors are appended to `DashcamSession.error_message` as a newline-separated log so an officer can read why a session failed.

---

## Testing Strategy

### Dependencies to mock

- `ultralytics.YOLO` — replace with a mock that returns fixed `Results` objects; this allows all tests to run without model weights.
- `cv2.VideoCapture` — mock for video-based tests; real JPEG/PNG bytes for image-batch tests.

### Test files

**tests/test_dashcam_gps.py** — unit + property tests for the GPS module:
- Property tests (Hypothesis): interpolation lies on segment, clamp behavior, round-trip equivalence for GPX and CSV.
- Example tests: missing columns in CSV, malformed GPX, EXIF extraction from a synthetic JPEG.

**tests/test_dashcam_pipeline.py** — unit tests for pipeline logic:
- Property tests (Hypothesis): dedup count invariant, dedup max-confidence invariant, confidence filter.
- Example tests: two detections of different classes within radius are NOT merged; two of the same class outside radius are NOT merged; matched report ID is set when a seeded report is nearby.

**tests/test_dashcam_api.py** — API-level tests using `TestClient`:
- Auth: 401 without token, 403 with citizen token, 200 with officer token.
- Upload with `_model = None` → 503.
- Review endpoint: confirm transitions `unverified → confirmed`; attempt to re-confirm an already-confirmed detection → 409.
- Stats endpoint: counts sum to total.

### Property-based testing library

Use **Hypothesis** (already a natural fit for Python/pytest, no new heavy dependency).

Each property test runs a minimum of 100 examples. Tests are tagged as follows:

```python
# Feature: dashcam, Property 3: GPS interpolation lies on the segment
@given(track=gpx_track_strategy(), ts=st.floats(...))
@settings(max_examples=100)
def test_gps_interpolation_on_segment(track, ts):
    ...
```

### Unit testing balance

Property tests cover the pure logic (GPS math, dedup math, filter math). Unit tests cover integration points, auth, and the specific API contract. No duplication between the two.

### New dependencies

| Package | Use | Weight |
|---|---|---|
| `ultralytics` | YOLOv8 inference and training | Heavy (GPU-optional) |
| `opencv-python-headless` | Frame extraction from video | Medium |
| `hypothesis` | Property-based testing | Light (test-only) |
| `Pillow` | EXIF GPS extraction | Already indirectly present via other deps |

`ultralytics` and `opencv-python-headless` should be in a `requirements-dashcam.txt` separate from the core `requirements.txt` so the base image does not grow. The Docker Compose `api` service installs them only when `DASHCAM_ENABLED=1`.
