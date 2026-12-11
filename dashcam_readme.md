# Dashcam Road Damage Detection - Demo Guide

InfraSignal dashcam: citizens upload dashcam footage, YOLOv8n detects road damage, officers review.

---

## What This Feature Does

1. Citizen uploads dashcam video + GPS track at /citizen -> Upload dashcam tab
2. YOLOv8n AI scans frames for road damage (potholes, cracks)
3. Detections appear as orange markers on the public map (AI-suggested, unverified)
4. Officers review at /gov/dashcam -> confirm (green) or reject (grey)
5. Confirmed detections stay on public map as verified issues

---

## Prerequisites

- Python 3.10, virtualenv activated
- pip install -r backend/requirements.txt
- pip install -r backend/requirements-dashcam.txt
- YOLOv8n weights file (see Setup step 2)
- .env file created from .env.example

---

## One-time Setup

### 1. Install dependencies

    cd backend
    pip install -r requirements.txt
    pip install -r requirements-dashcam.txt
    pip install huggingface_hub

### 2. Download the road damage model

    from huggingface_hub import hf_hub_download
    import shutil, os
    path = hf_hub_download('dronefreak/rdd2022-yolov8n', 'best.pt')
    os.makedirs('C:/Users/Kartik/dashcam_weights', exist_ok=True)
    shutil.copy(path, 'C:/Users/Kartik/dashcam_weights/yolov8n-rdd2022.pt')

### 3. Create .env

    python -m scripts.make_env

Note the officer password printed - you need it to log in.

### 4. Add dashcam config to .env

    DASHCAM_MODEL_PATH=C:\Users\Kartik\dashcam_weights\yolov8n-rdd2022.pt
    DASHCAM_MODEL_VERSION=yolov8n-rdd2022-dronefreak
    DASHCAM_MIN_CONFIDENCE=0.01
    DASHCAM_DEDUPE_RADIUS_M=10
    DASHCAM_MATCH_RADIUS_M=25

---

## Start the Server

Run these in PowerShell before starting uvicorn:

    $env:DASHCAM_MODEL_PATH = "C:\Users\Kartik\dashcam_weights\yolov8n-rdd2022.pt"
    $env:DASHCAM_MIN_CONFIDENCE = "0.01"
    python -m uvicorn app.main:app --reload

Expected startup line:
    INFO     dashcam: loaded model weights from ...yolov8n-rdd2022.pt

---

## Demo Steps

### Step A - Citizen uploads footage

1. Open http://localhost:8000/citizen
2. Click the Upload dashcam tab
3. Select an MP4 video (10-30 seconds of road with potholes)
4. Select a GPX track file (download sample from the page, or use the XML below)
5. Click Upload and scan
6. Note the Session ID in the success message

### Sample GPX file (save as sample_track.gpx)

    <?xml version="1.0" encoding="UTF-8"?>
    <gpx version="1.1" xmlns="http://www.topografix.com/GPX/1/1">
      <trk><trkseg>
        <trkpt lat="12.9716" lon="77.5946"><time>2026-12-09T10:00:00Z</time></trkpt>
        <trkpt lat="12.9720" lon="77.5950"><time>2026-12-09T10:00:10Z</time></trkpt>
        <trkpt lat="12.9725" lon="77.5955"><time>2026-12-09T10:00:20Z</time></trkpt>
        <trkpt lat="12.9730" lon="77.5960"><time>2026-12-09T10:00:30Z</time></trkpt>
        <trkpt lat="12.9735" lon="77.5965"><time>2026-12-09T10:00:40Z</time></trkpt>
      </trkseg></trk>
    </gpx>

Note: timestamps from Dec 2026 are fine - GPS coordinates are clamped to the nearest track point.

### Step B - Wait for processing

Watch the server log for:
    WARNI [dashcam] BG: pipeline done: {'status': 'done', 'frame_count': 30, 'detection_count': 5}

Processing takes 1-3 minutes on CPU.

### Step C - View detections on public map

1. Go to http://localhost:8000/citizen
2. Click Road map tab
3. Hard refresh: Ctrl+Shift+R
4. Look for orange circle markers near Bengaluru city centre (12.97 N, 77.59 E)
5. Click a marker to see: damage class, confidence, AI-suggested status

### Step D - Officer reviews detections

1. Go to http://localhost:8000/gov and log in with officer credentials
2. Navigate to http://localhost:8000/gov/dashcam
3. See detection list on the left, map on the right
4. Click Confirm on genuine detections -> marker turns green on citizen map
5. Click Reject on false positives -> marker removed from citizen map

---

## Reset All Detections (Fresh Map)

    cd backend
    python reset_dashcam.py

Or run inline:

    from app.db import SessionLocal; from app import models as m
    db = SessionLocal()
    db.query(m.DashcamDetection).delete()
    db.query(m.DashcamSession).delete()
    db.commit(); db.close()

---

## Insert Demo Detections (if model finds nothing in test video)

    from app.db import SessionLocal; from app import models as m; from datetime import datetime
    db = SessionLocal()
    s = m.DashcamSession(uploaded_by=None, status='done', is_demo=True, track_format='gpx', frame_count=5, detection_count=2)
    db.add(s); db.flush()
    for lat, lon, cls in [(12.9716, 77.5946, 'D40'), (12.9725, 77.5955, 'D20')]:
        db.add(m.DashcamDetection(source_id=s.id, frame_timestamp=datetime.utcnow(), lat=lat, lon=lon,
            damage_class=cls, confidence=0.78, bbox=[0.1,0.1,0.5,0.5], model_version='demo', is_demo=True, status='unverified'))
    db.commit(); db.close(); print('2 demo detections created')

Then hard refresh the citizen Road map to see orange markers at Bengaluru city centre.

---

## Damage Classes

| Code | Name              | Description                        |
|------|-------------------|------------------------------------|
| D00  | Longitudinal crack| Crack running along road direction |
| D10  | Transverse crack  | Crack running across the road      |
| D20  | Alligator crack   | Network of interconnected cracks   |
| D40  | Pothole           | Depression or hole in road surface |

---

## Data Honesty

- All detections start as AI-suggested, unverified -- not proof of road damage
- Citizen uploads are marked Demo/synthetic (is_demo=true)
- Confirming a detection does NOT create a citizen complaint report
- Confirmed detections are not evidence of negligence or incomplete work
- Model trained on RDD2022 India subset -- accuracy on Bengaluru urban roads varies

---

## Branch and Repo

- Branch: feature/dashcam
- Repo: https://github.com/yChandrakala23/infrasignal
- Full technical docs: docs/dashcam.md
