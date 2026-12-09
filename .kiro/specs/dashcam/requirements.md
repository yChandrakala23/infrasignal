# Requirements Document

## Introduction

The Dashcam feature is an AI-powered road damage detection system for InfraSignal that processes dashcam video footage and frame sequences to automatically identify road infrastructure issues. This feature supplements the existing citizen reporting system by detecting unreported road damage from dashcam footage, creating unverified detections for officer review, and linking detections to existing citizen reports when they overlap spatially.

The system accepts video or image batches with GPS tracks, performs frame sampling and damage detection using a YOLO-based model, geotags detections, deduplicates consecutive frames, matches against existing reports, and provides a review interface for officers to confirm or reject AI suggestions. All detections are explicitly marked as unverified until human confirmation, maintaining data honesty and avoiding false attribution of negligence.

## Glossary

- **Dashcam_System**: The complete dashcam feature including upload, processing, detection, matching, and review components
- **Detection_Engine**: The YOLO-based model inference component that identifies road damage in frames
- **Training_Pipeline**: The model training workflow that runs on Google Colab or Kaggle
- **GPS_Interpolator**: The component that assigns geographic coordinates to video frames based on timestamp interpolation
- **Deduplicator**: The component that merges consecutive detections of the same damage instance
- **Report_Matcher**: The component that links detections to existing citizen reports within a spatial radius
- **Review_Interface**: The officer-facing UI for confirming or rejecting detections
- **Detection_Record**: A database entry representing one identified damage instance with location, confidence, status, and metadata
- **Dashcam_Session**: An upload consisting of video/images plus GPS track data
- **Officer**: A user with the officer, authority, or admin role who can review detections
- **Frame**: A single image extracted from video or provided as part of an image batch
- **Damage_Class**: One of D00 (longitudinal crack), D10 (transverse crack), D20 (alligator crack), or D40 (pothole)
- **Confidence_Score**: A float between 0 and 1 indicating model certainty
- **Status**: One of unverified, confirmed, rejected, or demo
- **Synthetic_Data**: Detections generated from test footage or labeled examples, marked with is_demo=true

## Requirements

### Requirement 1: Upload Dashcam Sessions

**User Story:** As an officer, I want to upload dashcam footage with GPS data, so that the system can process it for road damage detection.

#### Acceptance Criteria

1. WHEN a user uploads a video file with a GPX track file, THE Dashcam_System SHALL accept both files and create a Dashcam_Session
2. WHEN a user uploads a video file with a CSV track file containing timestamp, lat, lon columns, THE Dashcam_System SHALL accept both files and create a Dashcam_Session
3. WHEN a user uploads image files with EXIF GPS data, THE Dashcam_System SHALL extract GPS coordinates from EXIF and create a Dashcam_Session
4. WHEN a user uploads footage without usable GPS data, THE Dashcam_System SHALL reject the upload with a descriptive error message
5. WHERE synthetic test data is uploaded, THE Dashcam_System SHALL mark the resulting Dashcam_Session with is_demo=true

### Requirement 2: Frame Sampling

**User Story:** As a system component, I want to sample frames from video at regular intervals, so that detection can run efficiently without processing every frame.

#### Acceptance Criteria

1. WHEN a Dashcam_Session contains video, THE Dashcam_System SHALL extract frames at a rate of 1 frame per second
2. WHEN a Dashcam_Session contains images, THE Dashcam_System SHALL use all provided images as frames
3. FOR ALL extracted frames, THE Dashcam_System SHALL preserve the original timestamp metadata

### Requirement 3: GPS Position Interpolation

**User Story:** As a system component, I want to assign GPS coordinates to each frame, so that detections can be geotagged accurately.

#### Acceptance Criteria

1. WHEN a Frame has a timestamp between two GPS track points, THE GPS_Interpolator SHALL calculate the frame position by linear interpolation
2. WHEN a Frame timestamp is before the first GPS track point, THE GPS_Interpolator SHALL use the first track point coordinates
3. WHEN a Frame timestamp is after the last GPS track point, THE GPS_Interpolator SHALL use the last track point coordinates
4. FOR ALL frames with interpolated positions, THE GPS_Interpolator SHALL record the interpolation method in metadata

### Requirement 4: Road Damage Detection Model

**User Story:** As a system component, I want to detect road damage in frames using a trained YOLO model, so that potential issues can be identified automatically.

#### Acceptance Criteria

1. WHEN a Frame is processed, THE Detection_Engine SHALL run YOLOv8n inference and return bounding boxes with class and confidence
2. THE Detection_Engine SHALL detect damage classes D00, D10, D20, and D40 as defined in the Glossary
3. WHEN the model weights file is missing, THE Detection_Engine SHALL fail gracefully with a descriptive error message
4. THE Detection_Engine SHALL run inference on CPU without requiring GPU
5. FOR ALL detections, THE Detection_Engine SHALL record the model_version identifier

### Requirement 5: Model Training Pipeline

**User Story:** As a developer, I want to train the detection model on Google Colab or Kaggle, so that I can create model weights without local GPU infrastructure.

#### Acceptance Criteria

1. THE Training_Pipeline SHALL provide a notebook or script that runs on Google Colab
2. THE Training_Pipeline SHALL provide a notebook or script that runs on Kaggle
3. WHEN training is interrupted, THE Training_Pipeline SHALL support resuming from the last checkpoint
4. WHEN training completes, THE Training_Pipeline SHALL save model weights as a downloadable .pt file
5. THE Training_Pipeline SHALL train on the RDD2022 India subset including classes D00, D10, D20, and D40
6. THE Training_Pipeline SHALL output per-class precision, recall, and mAP@0.5 metrics
7. THE Training_Pipeline SHALL output a confusion matrix
8. THE Training_Pipeline SHALL use clean train/val/test splits with no frame leakage from the same video

### Requirement 6: Detection Confidence Filtering

**User Story:** As an officer, I want to filter out low-confidence detections, so that I only review plausible damage candidates.

#### Acceptance Criteria

1. WHEN the Detection_Engine produces a detection with confidence below DASHCAM_MIN_CONFIDENCE, THE Dashcam_System SHALL discard the detection
2. WHERE DASHCAM_MIN_CONFIDENCE is not set, THE Dashcam_System SHALL use a default threshold of 0.5

### Requirement 7: Detection Deduplication

**User Story:** As a system component, I want to merge detections from consecutive frames showing the same damage, so that one physical pothole does not create multiple detection records.

#### Acceptance Criteria

1. WHEN two detections of the same Damage_Class are within DASHCAM_DEDUPE_RADIUS_M metres and within 10 seconds, THE Deduplicator SHALL merge them into one Detection_Record
2. WHEN merging detections, THE Deduplicator SHALL keep the frame with the highest Confidence_Score
3. WHERE DASHCAM_DEDUPE_RADIUS_M is not set, THE Deduplicator SHALL use a default radius of 10 metres

### Requirement 8: Match Detections to Existing Reports

**User Story:** As an officer, I want detections linked to existing citizen reports, so that I can distinguish new issues from already-reported ones.

#### Acceptance Criteria

1. WHEN a Detection_Record is within DASHCAM_MATCH_RADIUS_M metres of an existing citizen report, THE Report_Matcher SHALL link the detection to that report
2. WHEN a Detection_Record is not within DASHCAM_MATCH_RADIUS_M metres of any citizen report, THE Report_Matcher SHALL mark the detection as a new unreported issue
3. WHERE DASHCAM_MATCH_RADIUS_M is not set, THE Report_Matcher SHALL use a default radius of 25 metres
4. FOR ALL matched detections, THE Report_Matcher SHALL record the matched_report_id

### Requirement 9: Store Detection Records

**User Story:** As a system component, I want to persist detection data, so that officers can review and query detections.

#### Acceptance Criteria

1. FOR ALL detections, THE Dashcam_System SHALL store source_id, frame timestamp, lat, lon, Damage_Class, Confidence_Score, bounding box, frame image path, model_version, is_demo, Status, reviewed_by, reviewed_at, and matched_report_id
2. THE Dashcam_System SHALL initialize new Detection_Records with Status set to unverified
3. WHERE a detection originates from synthetic data, THE Dashcam_System SHALL set is_demo to true

### Requirement 10: List Detections API

**User Story:** As an officer, I want to query detections with filters, so that I can find relevant unverified or confirmed issues.

#### Acceptance Criteria

1. WHEN an Officer requests detections, THE Dashcam_System SHALL return a list of Detection_Records
2. WHERE the request includes a Status filter, THE Dashcam_System SHALL return only detections matching that Status
3. WHERE the request includes a date range filter, THE Dashcam_System SHALL return only detections within that range
4. WHERE the request includes a confidence threshold filter, THE Dashcam_System SHALL return only detections above that threshold
5. WHERE the request includes a matched filter, THE Dashcam_System SHALL return only detections with or without matched_report_id as specified

### Requirement 11: Review Detections

**User Story:** As an officer, I want to confirm or reject AI detections, so that only validated issues are marked as confirmed.

#### Acceptance Criteria

1. WHEN an Officer confirms a detection, THE Dashcam_System SHALL set Status to confirmed, record reviewed_by as the officer user id, and record reviewed_at as the current timestamp
2. WHEN an Officer rejects a detection, THE Dashcam_System SHALL set Status to rejected, record reviewed_by as the officer user id, and record reviewed_at as the current timestamp
3. IF a user without officer, authority, or admin role attempts to review a detection, THEN THE Dashcam_System SHALL reject the request with an authorization error

### Requirement 12: Detection Statistics API

**User Story:** As an officer, I want to view detection counts and accuracy metrics, so that I can assess system performance.

#### Acceptance Criteria

1. WHEN an Officer requests statistics, THE Dashcam_System SHALL return total detection counts grouped by Status
2. WHEN an Officer requests statistics, THE Dashcam_System SHALL return total detection counts grouped by Damage_Class
3. WHEN an Officer requests statistics, THE Dashcam_System SHALL return the confirmation rate as the ratio of confirmed detections to total reviewed detections

### Requirement 13: Review Interface Display

**User Story:** As an officer, I want to see detections on a map and in a list, so that I can review them visually and contextually.

#### Acceptance Criteria

1. THE Review_Interface SHALL display Detection_Records in a list view with Status, Damage_Class, Confidence_Score, and timestamp
2. THE Review_Interface SHALL display Detection_Records as markers on a map with distinct styling for each Status
3. THE Review_Interface SHALL display frame thumbnails for each Detection_Record
4. WHERE a Detection_Record has is_demo=true, THE Review_Interface SHALL display a "Demo/synthetic" label
5. WHERE a Detection_Record has Status=unverified, THE Review_Interface SHALL display "AI-suggested, unverified" text
6. THE Review_Interface SHALL provide confirm and reject buttons for each Detection_Record
7. WHERE a Detection_Record has a matched_report_id, THE Review_Interface SHALL display a link to the matched citizen report

### Requirement 14: Configuration via Environment Variables

**User Story:** As a system administrator, I want to configure detection thresholds via environment variables, so that I can tune the system without code changes.

#### Acceptance Criteria

1. THE Dashcam_System SHALL read DASHCAM_DEDUPE_RADIUS_M from the environment and use it for deduplication
2. THE Dashcam_System SHALL read DASHCAM_MATCH_RADIUS_M from the environment and use it for report matching
3. THE Dashcam_System SHALL read DASHCAM_MIN_CONFIDENCE from the environment and use it for confidence filtering
4. THE Dashcam_System SHALL read DASHCAM_MODEL_PATH from the environment and use it to load model weights
5. THE Dashcam_System SHALL read DASHCAM_MODEL_VERSION from the environment and use it to tag detections

### Requirement 15: Data Honesty and Labeling

**User Story:** As a user, I want synthetic and real data clearly distinguished, so that I do not misinterpret AI suggestions as verified facts.

#### Acceptance Criteria

1. FOR ALL detections with is_demo=true, THE Review_Interface SHALL display "Demo/synthetic" text
2. FOR ALL detections with Status=unverified, THE Review_Interface SHALL display "AI-suggested, unverified" text
3. THE Dashcam_System SHALL never describe detections as proof of negligence
4. THE Dashcam_System SHALL never describe detections as proof of work completion or incompletion

### Requirement 16: Privacy and Data Minimization

**User Story:** As a system administrator, I want to avoid storing identifiable personal information, so that the system respects privacy.

#### Acceptance Criteria

1. THE Dashcam_System SHALL store only frame crops containing the detected damage area, not full video files
2. THE Dashcam_System SHALL document the limitation that faces and number plates are not blurred

### Requirement 17: Model Dataset and License Documentation

**User Story:** As a developer, I want to know which datasets and licenses apply, so that I can comply with legal requirements.

#### Acceptance Criteria

1. THE Training_Pipeline SHALL document the RDD2022 dataset source and license in docs/dashcam.md
2. WHERE additional datasets are used, THE Training_Pipeline SHALL document their sources and licenses in docs/dashcam.md

### Requirement 18: Graceful Degradation When Model Missing

**User Story:** As a system operator, I want the application to start even if model weights are missing, so that other features remain available.

#### Acceptance Criteria

1. WHEN the DASHCAM_MODEL_PATH file does not exist, THE Dashcam_System SHALL log a warning and disable detection processing
2. WHEN detection processing is disabled, THE Dashcam_System SHALL return a descriptive error for dashcam upload requests
3. WHEN detection processing is disabled, THE Dashcam_System SHALL allow the FastAPI application to start successfully

### Requirement 19: Automated Testing

**User Story:** As a developer, I want automated tests for core logic, so that I can verify correctness and prevent regressions.

#### Acceptance Criteria

1. THE Dashcam_System SHALL include pytest tests for GPS interpolation logic
2. THE Dashcam_System SHALL include pytest tests for detection deduplication logic
3. THE Dashcam_System SHALL include pytest tests for report matching logic
4. THE Dashcam_System SHALL include pytest tests for status transitions (unverified to confirmed/rejected)
5. THE Dashcam_System SHALL include pytest tests for authentication and authorization on review endpoints
6. THE Dashcam_System SHALL include pytest tests for missing GPS data handling
7. THE Dashcam_System SHALL include pytest tests for missing model handling

### Requirement 20: End-to-End Verification

**User Story:** As a developer, I want an end-to-end test, so that I can verify the full pipeline from upload to database storage.

#### Acceptance Criteria

1. THE Dashcam_System SHALL provide a test script or pytest test that uploads a sample video with a GPX track
2. THE end-to-end test SHALL verify that Detection_Records appear in the database
3. THE end-to-end test SHALL verify that detections are accessible via the API

### Requirement 21: Documentation

**User Story:** As a developer or operator, I want comprehensive documentation, so that I can understand, deploy, and maintain the dashcam feature.

#### Acceptance Criteria

1. THE Dashcam_System SHALL provide docs/dashcam.md documenting the architecture overview
2. THE docs/dashcam.md file SHALL document how to train the model on Google Colab
3. THE docs/dashcam.md file SHALL document how to train the model on Kaggle
4. THE docs/dashcam.md file SHALL document how to run inference
5. THE docs/dashcam.md file SHALL document all configuration thresholds
6. THE docs/dashcam.md file SHALL document datasets used and their licenses
7. THE docs/dashcam.md file SHALL document model evaluation metrics including per-class precision, recall, and mAP@0.5
8. THE docs/dashcam.md file SHALL document known limitations including transfer learning gaps, privacy concerns, and weak damage classes

### Requirement 22: Model Evaluation and Honest Metrics

**User Story:** As a developer, I want to evaluate the trained model with honest metrics, so that I understand its real-world performance and limitations.

#### Acceptance Criteria

1. THE Training_Pipeline SHALL report per-class precision, recall, and mAP@0.5 on the test set
2. THE Training_Pipeline SHALL output a confusion matrix showing classification errors
3. THE Training_Pipeline SHALL provide example images of failure cases
4. THE Training_Pipeline SHALL document weak damage classes (typically cracks perform worse than potholes)
5. WHERE Bengaluru-specific footage is available for evaluation, THE Training_Pipeline SHALL report transfer learning performance gaps

### Requirement 23: Parser and Pretty Printer for GPX

**User Story:** As a developer, I want to parse GPX track files and format them back, so that I can validate GPS data handling.

#### Acceptance Criteria

1. WHEN a valid GPX file is provided, THE GPS_Interpolator SHALL parse it into a list of timestamp, lat, lon tuples
2. WHEN an invalid GPX file is provided, THE GPS_Interpolator SHALL return a descriptive error
3. THE GPS_Interpolator SHALL provide a pretty printer that formats track data back into valid GPX format
4. FOR ALL valid GPX track objects, parsing then printing then parsing SHALL produce an equivalent track object (round-trip property)

### Requirement 24: Parser and Pretty Printer for CSV Tracks

**User Story:** As a developer, I want to parse CSV track files and format them back, so that I can support simple GPS log formats.

#### Acceptance Criteria

1. WHEN a valid CSV file with timestamp, lat, lon columns is provided, THE GPS_Interpolator SHALL parse it into a list of timestamp, lat, lon tuples
2. WHEN a CSV file is missing required columns, THE GPS_Interpolator SHALL return a descriptive error
3. THE GPS_Interpolator SHALL provide a pretty printer that formats track data back into valid CSV format
4. FOR ALL valid CSV track objects, parsing then printing then parsing SHALL produce an equivalent track object (round-trip property)
