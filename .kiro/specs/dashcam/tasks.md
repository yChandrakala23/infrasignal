# Implementation Plan: Dashcam Road Damage Detection

## Overview

Implement the dashcam feature as a fully additive extension to InfraSignal. The feature introduces two new database tables, four Python modules, one FastAPI router, one frontend page, training scripts, tests, and documentation. No existing routes, models, or tests are modified.

Implementation order follows hard dependency chains: database schema first, then domain logic, then the API, then the frontend, then training scripts, then tests, then documentation.

## Tasks

- [x] 1. Add Alembic migration 0006 for dashcam tables
  - Create `backend/migrations/versions/0006_dashcam.py` with `revision = "0006"` and `down_revision = "0005"`
  - `upgrade()` creates `dashcam_sessions` and `dashcam_detections` tables with all columns specified in the design
  - `upgrade()` creates all indexes listed in the design (`ix_dashcam_sessions_status`, `ix_dashcam_det_source`, `ix_dashcam_det_ts`, `ix_dashcam_det_class`, `ix_dashcam_det_status`, `ix_dashcam_det_matched`, `ix_dashcam_det_latlon`, `ix_dashcam_det_status_ts`)
  - `upgrade()` wraps the PostGIS `geom` column creation and GiST index in `try/except` so it is a no-op on SQLite
  - `downgrade()` drops both tables in reverse dependency order
  - _Requirements: 9.1_

- [x] 2. Add SQLAlchemy ORM models for DashcamSession and DashcamDetection
  - Add `DashcamSession` class to `backend/app/models.py` exactly as specified in the design (all columns, `__tablename__ = "dashcam_sessions"`)
  - Add `DashcamDetection` class to `backend/app/models.py` exactly as specified in the design (all columns, compound `__table_args__` with two composite indexes)
  - Both classes use the existing `Base` and `now` from the same file; no other changes to `models.py`
  - _Requirements: 9.1, 9.2, 9.3_

- [x] 3. Implement GPS module — parsing and interpolation
  - Create `backend/app/dashcam_gps.py`
  - Define `TrackPoint` dataclass with fields `ts: datetime`, `lat: float`, `lon: float`, `interp_method: str`
  - Implement `parse_gpx(content: bytes) -> list[TrackPoint]` using `xml.etree.ElementTree` (stdlib only, no gpxpy); raise `ValueError` with a descriptive message on malformed input
  - Implement `parse_csv(content: bytes) -> list[TrackPoint]` using `pandas.read_csv`; required columns are `timestamp`, `lat`, `lon`; raise `ValueError` when any required column is missing
  - Implement `extract_exif_track(image_paths: list[Path]) -> list[TrackPoint]` using `Pillow` to read `GPSInfo` from EXIF; return an empty list (not an error) for images with no EXIF GPS
  - Implement `interpolate_position(track: list[TrackPoint], ts: datetime) -> TrackPoint`; raise `ValueError` if the track is empty; use `interp_method="linear"` for interior timestamps, `"clamp_start"` for before-first, `"clamp_end"` for after-last; log a warning (not an error) and set `interp_method="linear_gap_flagged"` when the surrounding gap exceeds 60 seconds
  - _Requirements: 3.1, 3.2, 3.3, 3.4, 23.1, 23.2, 24.1, 24.2_

- [x] 4. Implement GPS module — serializers (round-trip)
  - In `backend/app/dashcam_gps.py`, add `serialize_gpx(track: list[TrackPoint]) -> str` that emits a valid GPX 1.1 document
  - Add `serialize_csv(track: list[TrackPoint]) -> str` that emits a CSV with `timestamp`, `lat`, `lon` header row followed by one data row per point
  - Timestamps must be serialized with enough precision that parse → serialize → parse produces an equivalent track (same number of points, timestamps to the nearest second, coordinates within 1e-6 degrees)
  - _Requirements: 23.3, 23.4, 24.3, 24.4_

- [x] 5. Implement detection engine — lazy model load and frame extraction
  - Create `backend/app/dashcam_detector.py`
  - Define `Detection` dataclass with fields `damage_class: str`, `confidence: float`, `bbox_norm: list[float]`, `model_version: str`
  - Add module-level `_model: "YOLO | None" = None`
  - Implement `load_model() -> bool`: reads `DASHCAM_MODEL_PATH` and `DASHCAM_MODEL_VERSION` from the environment; if the path is absent or the file does not exist, logs `WARNING dashcam: model weights not found at {path}; detection disabled`, leaves `_model = None`, and returns `False`; on success sets `_model` and returns `True`
  - Implement `extract_frames(video_path: Path, fps: float = 1.0) -> Iterator[tuple[datetime, np.ndarray]]` using `cv2.VideoCapture`; derive the frame timestamp from the video start time plus `frame_index / fps`
  - _Requirements: 2.1, 4.3, 4.4, 14.4, 14.5, 18.1_

- [x] 6. Implement detection engine — inference and crop saving
  - In `backend/app/dashcam_detector.py`, implement `run_inference(frame: np.ndarray) -> list[Detection]`; return an empty list immediately if `_model is None`; map YOLO class indices to `D00/D10/D20/D40` via a fixed dict; apply confidence filtering against `DASHCAM_MIN_CONFIDENCE` (default 0.5)
  - Implement `save_crop(frame: np.ndarray, bbox_norm: list[float], dest_dir: Path, name: str) -> str` that crops the bounding-box region from the frame and saves it as a JPEG, returning the relative file path
  - _Requirements: 4.1, 4.2, 4.5, 6.1, 6.2, 16.1_

- [x] 7. Implement pipeline orchestrator — deduplication and report matching
  - Create `backend/app/dashcam_pipeline.py`
  - Implement the deduplication algorithm exactly as specified in the design: sort by `frame_timestamp`, group by `damage_class`, merge detections of the same class within `DASHCAM_DEDUPE_RADIUS_M` metres (default 10) and 10 seconds, keep the survivor with the highest confidence
  - Implement report matching using `spatial.reports_near(db, lat, lon, DASHCAM_MATCH_RADIUS_M)` (default 25 m); filter to reports created within the last 90 days; select the nearest when multiple reports qualify; set `matched_report_id` to the nearest report's `id` or leave it `None`
  - Read all three threshold env vars (`DASHCAM_DEDUPE_RADIUS_M`, `DASHCAM_MATCH_RADIUS_M`, `DASHCAM_MIN_CONFIDENCE`) with graceful fallback to defaults if the value is absent or not parseable as a float; log a `WARNING` on parse failure
  - _Requirements: 7.1, 7.2, 7.3, 8.1, 8.2, 8.3, 8.4, 14.1, 14.2, 14.3_

- [x] 8. Implement pipeline orchestrator — full pipeline and session lifecycle
  - In `backend/app/dashcam_pipeline.py`, implement `run_pipeline(session_id: int, db_session) -> dict`
  - Pipeline stages in order: (1) load session from DB, (2) parse GPS track using `dashcam_gps.parse_gpx` / `parse_csv` / `extract_exif_track`, (3) extract frames using `dashcam_detector.extract_frames` or use provided images directly, (4) for each frame call `interpolate_position` then `run_inference`, (5) filter by confidence, (6) deduplicate, (7) match reports, (8) persist `DashcamDetection` rows with `status="unverified"`, `is_demo` inherited from the session, and all required fields
  - Set `DashcamSession.status = "processing"` at start; set `"done"` with `frame_count` and `detection_count` on success; set `"failed"` and populate `error_message` on GPS parse failure or any critical error
  - Single bad frames during inference are logged at `WARNING` level and skipped, not halted
  - _Requirements: 2.1, 2.2, 2.3, 9.1, 9.2, 9.3, 18.1, 18.2_

- [x] 9. Implement API router — upload and session creation
  - Create `backend/app/routers/dashcam.py` with `router = APIRouter(prefix="/api/gov/dashcam", tags=["dashcam"])`
  - Implement `POST /sessions`: accepts multipart fields `video` (UploadFile, optional), `images` (list[UploadFile], optional), `track_file` (UploadFile, optional), `is_demo` (bool, default False); validates that at least one of video/images is present and at least one usable GPS source is available; saves uploaded files to the upload directory; creates a `DashcamSession` row; triggers `run_pipeline` in a `BackgroundTasks` thread; returns HTTP 202 with `{"session_id": ..., "status": "queued"}`
  - Return HTTP 400 with `{"detail": "No usable GPS data found"}` when GPS is absent
  - Return HTTP 503 with `{"detail": "Detection unavailable: model weights not loaded"}` when `_model is None`
  - All endpoints require the existing `officer` dependency from `deps.py`
  - _Requirements: 1.1, 1.2, 1.3, 1.4, 1.5, 18.2, 18.3_

- [x] 10. Implement API router — list, review, and stats endpoints
  - In `backend/app/routers/dashcam.py`, implement `GET /detections`: returns paginated `DashcamDetection` rows; supports query params `status`, `date_from`, `date_to`, `min_confidence`, `matched` (bool); each item includes all stored fields plus a URL to the frame crop
  - Implement `PATCH /detections/{id}/review`: accepts `action` field (`"confirm"` or `"reject"`); sets `status`, `reviewed_by`, `reviewed_at`; returns HTTP 409 if the detection is already confirmed or rejected; enforces `officer` role (HTTP 403 otherwise)
  - Implement `GET /stats`: returns `{"by_status": {...}, "by_class": {...}, "confirmation_rate": float | null}`; confirmation rate is `confirmed / (confirmed + rejected)` when at least one reviewed detection exists, otherwise `null`
  - _Requirements: 10.1, 10.2, 10.3, 10.4, 10.5, 11.1, 11.2, 11.3, 12.1, 12.2, 12.3_

- [x] 11. Wire dashcam router into main.py
  - In `backend/app/main.py`, add `from .routers import dashcam` to the existing import line
  - Add `dashcam.router` to the `for r in (...)` loop in the existing router registration block
  - Add a call to `dashcam_detector.load_model()` inside the `startup()` function, after `init_db()`
  - No other changes to `main.py`
  - _Requirements: 4.3, 18.1, 18.3_

- [x] 12. Checkpoint — existing tests and new smoke test
  - Run the existing test suite (`pytest backend/tests/ -q --ignore=backend/tests/test_dashcam_gps.py --ignore=backend/tests/test_dashcam_pipeline.py --ignore=backend/tests/test_dashcam_api.py`) and confirm all tests still pass
  - Confirm the FastAPI app starts (health endpoint returns 200) with `DASHCAM_MODEL_PATH` unset (graceful degradation)
  - Ensure all tests pass, ask the user if questions arise.

- [x] 13. Implement frontend detection review page
  - Create `static/gov/dashcam.html`
  - Page contains a filter bar (status dropdown, date range inputs, confidence slider, matched toggle), a detection list panel, and a Leaflet map panel
  - Each list item shows: status badge, damage class, confidence score, frame timestamp, frame thumbnail (`<img>` pointing to the crop URL), "Demo/synthetic" label when `is_demo=true`, "AI-suggested, unverified" label when `status="unverified"`, a link to the matched citizen report when `matched_report_id` is set, and Confirm / Reject buttons when `status="unverified"`
  - Map markers use distinct styling per status (unverified = yellow, confirmed = green, rejected = grey)
  - Page fetches from `GET /api/gov/dashcam/detections` with the current filters; Confirm/Reject call `PATCH /api/gov/dashcam/detections/{id}/review` and refresh the item in place
  - _Requirements: 13.1, 13.2, 13.3, 13.4, 13.5, 13.6, 13.7, 15.1, 15.2_

- [x] 14. Add dependencies file and environment variable documentation
  - Create `backend/requirements-dashcam.txt` listing `ultralytics`, `opencv-python-headless`, and `hypothesis` (test-only)
  - Add the following lines to `.env.example` under a `# --- dashcam detection` section: `DASHCAM_MODEL_PATH`, `DASHCAM_MODEL_VERSION`, `DASHCAM_MIN_CONFIDENCE`, `DASHCAM_DEDUPE_RADIUS_M`, `DASHCAM_MATCH_RADIUS_M`, each with a comment showing the default value and what it controls
  - _Requirements: 14.1, 14.2, 14.3, 14.4, 14.5_

- [x] 15. Write tests for the GPS module
  - Create `backend/tests/test_dashcam_gps.py`
  - [x] 15.1 Write unit tests for GPS parsing edge cases
    - Test `parse_csv` raises `ValueError` on a CSV with missing `lat` column
    - Test `parse_csv` raises `ValueError` on a CSV with missing `timestamp` column
    - Test `parse_gpx` raises `ValueError` on malformed XML
    - Test `parse_gpx` returns a correct list from a minimal valid GPX document
    - Test `extract_exif_track` returns an empty list for a JPEG with no GPS EXIF
    - _Requirements: 19.6, 23.2, 24.2_

  - [ ]* 15.2 Write property test: GPS interpolation lies on segment (Property 3)
    - **Property 3: GPS interpolation lies on the segment**
    - **Validates: Requirements 3.1**
    - Use Hypothesis: generate a track with ≥2 points and a timestamp between the first and last points; assert interpolated coordinates equal the weighted linear combination within 1e-6 degrees; run ≥100 examples

  - [ ]* 15.3 Write property test: GPS clamp at start and end (Properties 4, 5)
    - **Property 4: GPS clamp at track start**
    - **Property 5: GPS clamp at track end**
    - **Validates: Requirements 3.2, 3.3**
    - Use Hypothesis: test that querying before the first point returns exactly the first point's coordinates; test that querying after the last point returns exactly the last point's coordinates

  - [ ]* 15.4 Write property test: GPX round-trip equivalence (Property 13)
    - **Property 13: GPX round-trip equivalence**
    - **Validates: Requirements 23.4**
    - Use Hypothesis: generate a valid list of TrackPoints; call `serialize_gpx` then `parse_gpx`; assert same point count, timestamps within 1 second, coordinates within 1e-6 degrees

  - [ ]* 15.5 Write property test: CSV round-trip equivalence (Property 14)
    - **Property 14: CSV round-trip equivalence**
    - **Validates: Requirements 24.4**
    - Use Hypothesis: generate a valid list of TrackPoints; call `serialize_csv` then `parse_csv`; assert same point count, timestamps within 1 second, coordinates within 1e-6 degrees

- [x] 16. Write tests for the pipeline logic
  - Create `backend/tests/test_dashcam_pipeline.py`
  - [x] 16.1 Write unit tests for pipeline example cases
    - Test that two detections of the same class within radius and 10 s are merged into one
    - Test that two detections of different classes within radius are NOT merged
    - Test that two detections of the same class outside the dedup radius are NOT merged
    - Test that a detection near a seeded report gets `matched_report_id` set
    - Test that a detection far from any report gets `matched_report_id = None`
    - Test that every new detection created by the pipeline has `status = "unverified"` and `reviewed_by = None` and `reviewed_at = None`
    - _Requirements: 7.1, 7.2, 7.3, 8.1, 8.2, 9.2, 19.2, 19.3, 19.4_

  - [ ]* 16.2 Write property test: confidence filter (Property 6)
    - **Property 6: Confidence filter admits only qualifying detections**
    - **Validates: Requirements 6.1**
    - Use Hypothesis: generate a list of detections with varied confidences and a threshold T; assert every output detection has `confidence >= T` and every detection with `confidence < T` is absent

  - [ ]* 16.3 Write property test: deduplication never inflates count (Property 7)
    - **Property 7: Deduplication never inflates detection count**
    - **Validates: Requirements 7.1**
    - Use Hypothesis: generate any non-empty list of detections; assert `len(output) <= len(input)` and every output detection appeared in the input

  - [ ]* 16.4 Write property test: deduplication retains max confidence (Property 8)
    - **Property 8: Deduplication retains maximum confidence**
    - **Validates: Requirements 7.2**
    - Use Hypothesis: generate a group of same-class detections all within the dedup radius and within 10 s; assert the surviving detection's confidence equals the max confidence in the group

  - [ ]* 16.5 Write property test: new detections start unverified (Property 9)
    - **Property 9: New detections start unverified**
    - **Validates: Requirements 9.2**
    - Use Hypothesis: generate arbitrary detection parameters and persist them through the pipeline; assert every created `DashcamDetection` row has `status = "unverified"`, `reviewed_by = None`, `reviewed_at = None`

- [x] 17. Write API-level tests
  - Create `backend/tests/test_dashcam_api.py`
  - [x] 17.1 Write authentication and authorization tests
    - Test `POST /api/gov/dashcam/sessions` with no token → HTTP 401
    - Test `POST /api/gov/dashcam/sessions` with a citizen (public) token → HTTP 403
    - Test `PATCH /api/gov/dashcam/detections/{id}/review` with no token → HTTP 401
    - Test `PATCH /api/gov/dashcam/detections/{id}/review` with a citizen token → HTTP 403
    - _Requirements: 11.3, 19.5_

  - [x] 17.2 Write upload and model-missing tests
    - Test `POST /api/gov/dashcam/sessions` when `_model is None` returns HTTP 503 with the expected detail message
    - Test `POST /api/gov/dashcam/sessions` with a valid video + GPS track (using a mocked pipeline) returns HTTP 202
    - Test `POST /api/gov/dashcam/sessions` with no GPS data returns HTTP 400 with `{"detail": "No usable GPS data found"}`
    - _Requirements: 1.4, 18.2, 18.3, 19.7_

  - [x] 17.3 Write review endpoint and status transition tests
    - Seed a detection with `status="unverified"`; confirm it → assert `status="confirmed"`, `reviewed_by` set, `reviewed_at` set
    - Reject a detection with `status="unverified"` → assert `status="rejected"`
    - Attempt to confirm an already-confirmed detection → assert HTTP 409
    - _Requirements: 11.1, 11.2, 19.4_

  - [ ]* 17.4 Write property test: status filter returns only matching records (Property 10)
    - **Property 10: Status filter returns only matching records**
    - **Validates: Requirements 10.2**
    - Use Hypothesis: seed detections with mixed statuses; for each valid status S in `{unverified, confirmed, rejected}`, call `GET /api/gov/dashcam/detections?status=S`; assert every returned item has `status == S`

  - [ ]* 17.5 Write property test: date range filter returns only in-range records (Property 11)
    - **Property 11: Date range filter returns only in-range records**
    - **Validates: Requirements 10.3**
    - Use Hypothesis: seed detections across a date range; query with `date_from` and `date_to`; assert every returned item has `d1 <= frame_timestamp <= d2`

  - [ ]* 17.6 Write property test: stats counts are consistent (Property 12)
    - **Property 12: Statistics counts are consistent**
    - **Validates: Requirements 12.1, 12.3**
    - Use Hypothesis: seed a varied set of detections; call `GET /api/gov/dashcam/stats`; assert the sum of `by_status` counts equals the total; assert `confirmation_rate == confirmed / (confirmed + rejected)` when reviewed detections exist, else `null`

- [x] 18. Checkpoint — full test suite
  - Run the complete test suite including the new dashcam tests: `pytest backend/tests/ -q`
  - Confirm all existing tests still pass and all new tests pass
  - Ensure all tests pass, ask the user if questions arise.

- [x] 19. Create training scripts
  - [x] 19.1 Create dataset preparation script
    - Create `scripts/dashcam/prepare_dataset.py`
    - Script downloads the RDD2022 India subset and converts it to YOLO format with classes D00, D10, D20, D40
    - Produces clean train/val/test splits with no frame leakage from the same video sequence
    - Writes a `dataset.yaml` file for YOLO training
    - _Requirements: 5.5, 5.8, 17.1_

  - [x] 19.2 Create training script with checkpoint resume
    - Create `scripts/dashcam/train.py`
    - Trains YOLOv8n on the prepared dataset; supports `--resume` flag to continue from the last checkpoint
    - On completion saves model weights as a downloadable `.pt` file
    - _Requirements: 5.1, 5.3, 5.4_

  - [x] 19.3 Create evaluation script
    - Create `scripts/dashcam/evaluate.py`
    - Reports per-class precision, recall, and mAP@0.5 on the test set
    - Outputs a confusion matrix
    - Saves example images of failure cases
    - _Requirements: 5.6, 5.7, 22.1, 22.2, 22.3_

  - [ ]* 19.4 Create Colab/Kaggle training notebook
    - Create `scripts/dashcam/train_colab.ipynb`
    - Notebook runs end-to-end on Google Colab (install deps, download data, train, evaluate, download weights)
    - Notebook is documented so it also works on Kaggle with minor environment adjustments
    - _Requirements: 5.1, 5.2_

- [x] 20. Write documentation
  - Create `docs/dashcam.md`
  - Document the architecture overview and how the dashcam pipeline fits into InfraSignal
  - Document how to train the model on Google Colab
  - Document how to train the model on Kaggle
  - Document how to run inference with the trained weights
  - Document all five configuration environment variables and their defaults
  - Document the RDD2022 dataset source and license; note any other datasets used
  - Document model evaluation metrics with placeholder tables for per-class precision, recall, and mAP@0.5
  - Document known limitations: transfer learning gaps (India-specific road appearance), privacy (faces and plates not blurred), and weak damage classes (cracks typically underperform potholes)
  - _Requirements: 16.2, 17.1, 17.2, 21.1, 21.2, 21.3, 21.4, 21.5, 21.6, 21.7, 21.8, 22.4, 22.5_

- [-] 21. Final checkpoint — full suite and integration
  - Run the complete test suite: `pytest backend/tests/ -q`
  - Verify that `GET /api/health` still returns HTTP 200 after wiring in the dashcam router
  - Verify `docs/dashcam.md` exists and covers all required sections
  - Ensure all tests pass, ask the user if questions arise.

## Notes

- Tasks marked with `*` are optional and can be skipped for a faster MVP; they cover property-based tests and the Colab notebook
- All property tests use the Hypothesis library (`hypothesis` in `requirements-dashcam.txt`); each runs ≥100 examples
- The dashcam router and detector are gated behind the existing `officer` dependency — no new auth code is needed
- When `DASHCAM_MODEL_PATH` is unset or the file is missing, the app starts normally and returns HTTP 503 on upload; all other routes continue to work
- Frame crops (not full video) are stored in `UPLOAD_DIR/dashcam_crops/<session_id>/`; this satisfies the data minimization requirement
- The `is_demo` flag on every `DashcamDetection` is inherited from its parent `DashcamSession`

## Task Dependency Graph

```json
{
  "waves": [
    { "id": 0, "tasks": ["1"] },
    { "id": 1, "tasks": ["2"] },
    { "id": 2, "tasks": ["3"] },
    { "id": 3, "tasks": ["4"] },
    { "id": 4, "tasks": ["5", "15.1"] },
    { "id": 5, "tasks": ["6", "15.2", "15.3", "15.4", "15.5"] },
    { "id": 6, "tasks": ["7"] },
    { "id": 7, "tasks": ["8", "16.1", "16.2", "16.3", "16.4", "16.5"] },
    { "id": 8, "tasks": ["9"] },
    { "id": 9, "tasks": ["10"] },
    { "id": 10, "tasks": ["11"] },
    { "id": 11, "tasks": ["13", "14", "17.1", "17.2", "17.3", "17.4", "17.5", "17.6"] },
    { "id": 12, "tasks": ["19.1"] },
    { "id": 13, "tasks": ["19.2"] },
    { "id": 14, "tasks": ["19.3", "19.4"] },
    { "id": 15, "tasks": ["20"] }
  ]
}
```
