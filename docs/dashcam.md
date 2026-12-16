# Dashcam Road Damage Detection

This document covers the dashcam feature added to InfraSignal: what it does, how to run it, how to train a model for it, and what it cannot do.

---

## 0. Status in the completed project (read this first)

| Item | State |
|---|---|
| Model | `models/yolov8n-rdd2022-pretrained.pt` ships with the project: a YOLOv8n trained on RDD2022 (4 classes: longitudinal crack D00, transverse crack D10, alligator crack D20, pothole D40; ultralytics 8.4.153, 50 epochs, 640 px). `.env.example` already points at it. A relative `DASHCAM_MODEL_PATH` is resolved against the working folder, `backend/` and the project root. The old `best.pt` in Downloads is a PlantVillage crop-disease classifier and is not used. |
| Confidence threshold | `DASHCAM_MIN_CONFIDENCE` is now passed to the model as `conf=`. Before, YOLO applied its own 0.25 floor and the setting was ignored. Default **0.35** (see section 7 for the evidence). |
| No invented detections | The pipeline never creates detections on its own. If the model is not loaded the upload returns HTTP 503. `scripts/seed_dashcam_demo.py` still exists for clearly labelled demo rows (`is_demo`, shown as SAMPLE). |
| Upload security | Size caps (video 300 MB, track 5 MB, image 15 MB, 60 images), content signature checks (an `.mp4` name on other bytes is rejected), server-chosen file names, a per-address rate limit and a cap on a resident's pending uploads. All limits are environment variables (section 5). |
| Citizen uploads | New tab "Upload dashcam" on the public portal posts to `POST /api/public/dashcam/upload` (switch: `DASHCAM_PUBLIC_UPLOAD`). Sessions are stored with `origin = "citizen"`, `is_demo = false`. **Every detection starts "unverified" and reaches the public map only after an officer confirms it** (`GET /api/public/dashcam` lists confirmed rows only). Officers see a "Citizen upload" badge. |
| Disclosure | The tab says in plain words that results are AI-suggested and unverified, that faces and number plates are not blurred and are visible to officers only. |
| Database | Migration `0010` adds `dashcam_sessions.origin` and makes `uploaded_by` nullable (a resident has no account). Migration `0008` was left as it was. |
| Tested | 13 security tests plus the original dashcam tests; and a real run: a 63-frame video built from 25 RDD2022 photographs plus a GPX track was uploaded through the browser, scanned by the real model (5 detections, lowest confidence 0.46, all `unverified`, `origin = citizen`), kept off the public map, then confirmed by an officer and listed on `/api/public/dashcam`. |
| **Not verified** | Accuracy on real Bengaluru dashcam footage (none was supplied), speed on a CPU-only laptop for long videos, and a held-out evaluation (see section 7). |

---

## 1. Architecture Overview

The dashcam feature sits alongside the existing citizen reporting system — it supplements it, it does not replace it. Citizens report potholes and cracks manually via the `/citizen` portal; officers drive routes with a dashcam and upload footage to have the system scan for unreported damage automatically. Both flows feed into the same underlying data store, and when a dashcam detection overlaps spatially with an existing citizen report the two are linked.

**Pipeline:**

```
Video file + GPS track (GPX / CSV / EXIF)
        │
        ▼
Frame sampling (1 fps for video; all images for a batch)
        │
        ▼
GPS interpolation  ──────────────────────────────────────────┐
(linear between track points; clamp at start/end)            │
        │                                                     │
        ▼                                                     │
YOLOv8n inference                                            │
(damage classes D00, D10, D20, D40)                          │ lat/lon
        │                                                     │ per frame
        ▼                                                     │
Confidence filter (< DASHCAM_MIN_CONFIDENCE → discard)  ◄────┘
        │
        ▼
Deduplication (same class + ≤ DASHCAM_DEDUPE_RADIUS_M + ≤ 10 s → keep highest confidence)
        │
        ▼
Report matching (citizen report within DASHCAM_MATCH_RADIUS_M → linked; otherwise new issue)
        │
        ▼
Stored as DashcamDetection rows with status = "unverified"
        │
        ▼
Officer review (/gov/dashcam): confirm or reject each detection
```

**File layout (new code only):**

```
backend/
  app/
    dashcam_gps.py          GPS parsing (GPX, CSV, EXIF), interpolation, serializers
    dashcam_detector.py     Lazy model load, frame extraction, YOLOv8n inference
    dashcam_pipeline.py     Pipeline orchestrator, deduplication, report matching, persist
    routers/
      dashcam.py            FastAPI router: upload, list detections, review, stats
  migrations/
    versions/
      0006_dashcam.py       Alembic migration creating dashcam_sessions and dashcam_detections

static/
  gov/
    dashcam.html            Detection list + Leaflet map, filter bar, confirm/reject buttons

scripts/
  dashcam/
    prepare_dataset.py      Download RDD2022 India subset, convert to YOLO format
    train.py                Train YOLOv8n with checkpoint resume
    evaluate.py             Per-class P/R/mAP, confusion matrix, failure images
    train_colab.ipynb       End-to-end notebook for Colab and Kaggle

tests/
  test_dashcam_gps.py
  test_dashcam_pipeline.py
  test_dashcam_api.py
```

---

## 2. How to Use (Running Inference)

### Prerequisites

You need trained model weights (a `.pt` file). See sections 3 and 4 for how to produce one. Without weights the app still starts, but dashcam upload returns HTTP 503.

### Setup

1. Set `DASHCAM_MODEL_PATH` in your `.env` file to the absolute path of your `.pt` weights file:

   ```
   DASHCAM_MODEL_PATH=/home/user/weights/yolov8n-rdd2022-v1.pt
   DASHCAM_MODEL_VERSION=yolov8n-rdd2022-v1
   ```

2. Start the application as usual (`docker compose up` or `uvicorn app.main:app`). The startup log will confirm whether the model loaded:

   ```
   INFO     dashcam: model loaded from /home/user/weights/yolov8n-rdd2022-v1.pt
   ```

   If the path is wrong or the file is missing:

   ```
   WARNING  dashcam: model weights not found at /home/user/weights/yolov8n-rdd2022-v1.pt; detection disabled
   ```

3. Navigate to `/gov/dashcam` in a browser (officer login required).

### Uploading a Session

Use the web UI at `/gov/dashcam` or POST directly to the API:

```
POST /api/gov/dashcam/sessions
Authorization: Bearer <officer_token>
Content-Type: multipart/form-data

video=@footage.mp4         # video file, OR
images=@frame001.jpg       # one or more image files
images=@frame002.jpg
track_file=@track.gpx      # GPX or CSV; omit if using EXIF-GPS images
is_demo=false
```

The endpoint returns HTTP 202 immediately — processing runs in the background:

```json
{"session_id": 42, "status": "queued"}
```

Poll or refresh the page; session status moves from `queued` → `processing` → `done` (or `failed`).

### Listing Detections

```
GET /api/gov/dashcam/detections?status=unverified&date_from=2026-01-01&date_to=2026-12-31
Authorization: Bearer <officer_token>
```

Supported query parameters: `status`, `date_from`, `date_to`, `min_confidence`, `matched` (true/false).

### Reviewing a Detection

```
PATCH /api/gov/dashcam/detections/{id}/review
Authorization: Bearer <officer_token>
Content-Type: application/json

{"action": "confirm"}   # or "reject"
```

Returns 409 if the detection is already confirmed or rejected.

### Statistics

```
GET /api/gov/dashcam/stats
Authorization: Bearer <officer_token>
```

Returns counts by status and by damage class, plus a confirmation rate.

### What "Unverified" Means

Every detection starts with `status = "unverified"`. This means:

- The model flagged it as probable road damage.
- No human has checked it yet.
- It should not be quoted in any report or decision.

Confirming a detection records that an officer agreed with the AI's assessment. It does **not** create a citizen report, does not constitute evidence of a defect, and does not imply anything about work quality or completion status. These are AI suggestions, nothing more.

---

## 3. How to Train on Google Colab

### Prerequisites

- A Kaggle account (needed to download RDD2022).
- A Google account (for Colab).

### Steps

1. **Open the notebook.** In Google Colab, go to File → Open notebook → GitHub and enter the path, or upload `scripts/dashcam/train_colab.ipynb` directly.

2. **Connect to a GPU runtime.** Runtime → Change runtime type → Hardware accelerator: GPU (T4 is free and sufficient).

3. **Run the first cell** to install dependencies (`ultralytics`, `roboflow` or direct Kaggle API download).

4. **Configure your Kaggle credentials** when prompted (the cell will ask for `KAGGLE_USERNAME` and `KAGGLE_KEY`, or you can upload `~/.kaggle/kaggle.json`).

5. **Run all cells.** The notebook handles dataset download, format conversion (YOLO format), train/val/test splitting, training, and evaluation in sequence.

6. **Expected time:** approximately 2 hours for YOLOv8n at 640 px input, 50 epochs on a free T4 GPU.

7. **Download weights.** After training completes, the final weights appear at `runs/detect/train/weights/best.pt` in the Colab file browser. Right-click → Download. This is the file you set as `DASHCAM_MODEL_PATH`.

### Resuming from a Checkpoint

If the Colab session times out mid-training:

1. Download `runs/detect/train/weights/last.pt` before the session ends (or check Colab's auto-save if you configured Google Drive mounting).
2. In a new session, upload `last.pt` to the runtime.
3. In the training cell, change the `resume=False` argument to `resume=True` and set `model` to the path of `last.pt`.
4. Run the training cell again. YOLO will pick up from the last saved epoch.

---

## 4. How to Train on Kaggle

The same `train_colab.ipynb` notebook runs on Kaggle with minor differences in environment.

1. Create a new Kaggle notebook and upload `scripts/dashcam/train_colab.ipynb`, or paste the cells manually.

2. **Enable GPU.** In the notebook's Settings panel on the right, set Accelerator to GPU (P100 or T4).

3. The RDD2022 dataset is available directly on Kaggle as a Kaggle dataset — search for "Road Damage Detection 2022". Add it to your notebook via the "Add data" button. Update the dataset path cell in the notebook accordingly.

4. Run all cells. Training time is similar to Colab (~2 h for 50 epochs on a P100).

5. **Output weights.** On Kaggle, output files are saved to `/kaggle/working/`. After training, `best.pt` appears at `/kaggle/working/runs/detect/train/weights/best.pt`. Download it from the Output tab of your notebook.

6. **Resuming from checkpoint** works the same way as on Colab: upload `last.pt` as a dataset or via the data panel, set `resume=True` and point `model` to it.

---

## 5. Configuration Reference

The model variables are read at startup. Invalid values (not parseable as float) fall back to the default and log a `WARNING`.

| Variable | Default | Description |
|---|---|---|
| `DASHCAM_MODEL_PATH` | `models/yolov8n-rdd2022-pretrained.pt` (the weights shipped with the project) | Path to the `.pt` weights file (absolute, or relative to the working folder, `backend/` or the project root). When unset or the file does not exist, detection is disabled and dashcam upload returns HTTP 503. The app still starts and all other routes continue to work. |
| `DASHCAM_MODEL_VERSION` | the weights file name |  Human-readable label stored on every `DashcamDetection` row. Set this to something meaningful (e.g. `yolov8n-rdd2022-v1`) so you can tell which model version produced a detection. |
| `DASHCAM_MIN_CONFIDENCE` | `0.35` | Passed to the model as its `conf` threshold, so nothing below it is produced. Detections below it are discarded before deduplication. Range: 0.0–1.0. Lower values recover more detections at the cost of more false positives. |
| `DASHCAM_DEDUPE_RADIUS_M` | `10` | Two detections of the same damage class within this many metres and within 10 seconds are merged into one, keeping the higher-confidence detection. Increase if the same pothole produces many detections across a slow drive-past. |
| `DASHCAM_MAX_VIDEO_MB` / `DASHCAM_MAX_TRACK_MB` / `DASHCAM_MAX_IMAGE_MB` / `DASHCAM_MAX_IMAGES` | `300` / `5` / `15` / `60` | Upload size and count caps (HTTP 413 above them). |
| `DASHCAM_PUBLIC_UPLOAD` | `1` | `0` switches the resident upload endpoint off (HTTP 403). |
| `DASHCAM_UPLOAD_RATE_PER_MIN` | `3` | Uploads per address per minute (HTTP 429 above). |
| `DASHCAM_MAX_PENDING_CITIZEN` | `5` | Resident uploads waiting for processing before new ones are refused (HTTP 429). |
| `DASHCAM_MATCH_RADIUS_M` | `25` | A detection is linked to an existing citizen report if one falls within this many metres. Reports older than 90 days are excluded from matching. |

---

## 6. Datasets and Licenses

### RDD2022

**Road Damage Dataset 2022 (RDD2022)** is a multi-country road damage detection dataset covering Japan, India, the United States, the Czech Republic, Norway, and China. The India subset contains images collected from smartphones mounted on vehicles.

- **Source:** [https://github.com/sekilab/RoadDamageDetector](https://github.com/sekilab/RoadDamageDetector)
- **Paper:** Arya, D., et al. "RDD2022: A multi-national image dataset for automatic Road Damage Detection." (2022).
- **License:** Creative Commons Attribution 4.0 International (CC BY 4.0). You are free to use and adapt the data with attribution.
- **Classes used:** D00 (longitudinal crack), D10 (transverse crack), D20 (alligator crack), D40 (pothole).
- **What is used here:** Only the India subset is used by default (`prepare_dataset.py` filters by country code). This reduces dataset size and keeps the training distribution closer to Indian road conditions, though most RDD2022 India images come from highways rather than dense urban roads like Bengaluru's.

**Citation:**

> Arya, D., Maeda, H., Ghosh, S. K., Toshniwal, D., & Sekimoto, Y. (2022). RDD2022: A multi-national image dataset for automatic Road Damage Detection. arXiv preprint arXiv:2209.08538.

No other datasets are used at this time. If you supplement training with additional data, document the source and license here.

---

## 7. Model Metrics

The training metrics of the shipped weights were not supplied. What was measured here, with `scripts/evaluate_dashcam_model.py`, on the 25 labelled RDD2022 India photographs in `India/train` (the model was most likely trained on them, so these numbers are **optimistic** and are a way to choose the threshold, not a measure of accuracy):

| `conf` | Precision | Recall |
|---|---|---|
| 0.10 | 0.45 | 0.28 |
| 0.25 (YOLO's own floor) | 0.62 | 0.25 |
| **0.35 (default)** | **0.73** | **0.25** |
| 0.50 | 0.86 | 0.19 |
| 0.60 | 1.00 | 0.03 |

Reading: below 0.35 the extra detections are mostly wrong; above 0.5 most real damage is missed. Because the review step puts an officer between a detection and the public map, 0.35 favours finding damage over silence.

**There is no honest held-out evaluation yet.** `India/test` has images but no labels. To produce one: train or evaluate on a split made by image id (`scripts/dashcam/prepare_dataset.py` now treats each RDD photograph as its own group; before, it put every India image into one group), then run `scripts/dashcam/evaluate.py` on the test part. Until then do not quote a precision, recall or mAP for this model.

---

## 8. Known Limitations

These are real constraints, not disclaimers.

**1. No local GPU — training must be done on Colab or Kaggle.**
YOLOv8n training on a modern CPU would take days. The workflow is designed for free-tier cloud GPU environments. If you have a local NVIDIA GPU, `scripts/dashcam/train.py` works locally too.

**2. CPU inference is slow.**
On a typical laptop CPU (no GPU), inference runs at roughly 2–5 seconds per frame. For a dashcam session with 1 fps sampling, a 10-minute drive produces ~600 frames and takes 20–50 minutes to process. For regular use, pre-process sessions overnight or on a machine with a GPU. The `/gov/dashcam` page shows session status so officers can check back later.

**3. Transfer gap: RDD2022 India ≠ Bengaluru urban roads.**
The RDD2022 India images are mostly from Indian state highways and rural roads. Bengaluru's urban streets have different surface textures, lighting, lane marking styles, and repair patterns. Expect noticeably lower precision and recall than the numbers reported on the RDD2022 test set. Collecting and labelling even a few hundred Bengaluru-specific images and fine-tuning will improve this substantially.

**4. Crack classes perform worse than potholes.**
On RDD2022, D40 (pothole) is typically the strongest class. D00, D10, and D20 (cracks of various orientations) tend to have lower precision and recall because cracks are thin, visually similar to shadows and tyre marks, and often partially occluded. If crack detection is a priority, lower `DASHCAM_MIN_CONFIDENCE` to 0.3–0.4 for those classes, but expect more false positives that officers will need to reject.

**5. Faces and vehicle number plates are NOT blurred.**
Frame crops stored in `UPLOAD_DIR/dashcam_crops/` may contain identifiable information from people and vehicles that appear in the frame at the time of detection. These crops must not be published publicly. Access to the crops directory and to the detection API must remain restricted to logged-in officers. If public disclosure is ever required, run a face-and-plate anonymisation step first.

**6. Detections are "AI-suggested, unverified" until an officer confirms them.**
A high-confidence detection from a well-trained model is still a suggestion. It is not proof that a defect exists, proof that a defect was unreported, proof of negligence, or proof that any work was or was not done. The UI labels unreviewed detections explicitly for this reason. Confirmed detections mean an officer agreed with the AI — that is a statement about officer opinion, not about ground truth.

**7. No real Bengaluru training data yet.**
The model shipped here is a starting point trained on a public benchmark dataset. It has never seen Bengaluru road footage. Treat initial detection quality as a baseline and expect to iterate on the model once officers begin collecting real footage and labelling corrections.

---

## 9. Data Honesty Rules

These rules apply to all use of the dashcam feature within InfraSignal.

**Synthetic vs. real data must stay separate.** Sessions uploaded with `is_demo=true` are marked accordingly on every resulting `DashcamDetection` row. The UI labels them "Demo/synthetic". Demo detections must not appear in statistics alongside real detections without explicit separation.

**All new detections are labelled "AI-suggested, unverified" in the UI** until an officer explicitly confirms or rejects them. This label is not optional and must not be removed by UI changes.

**Confirming a detection does not create a citizen report** and does not enter the detection into the existing complaint-analysis pipeline. The dashcam and citizen reporting systems share spatial data for matching purposes, but their records remain separate.

**Confirming a detection is not proof of anything.** It records that an officer agreed with the model's output at the time of review. It is not evidence of a road defect, of incomplete work, of negligence, or of any other fact that might carry legal or policy weight. Documents or dashboards that quote dashcam detection counts must include this caveat.

**Statistics must be scoped.** `GET /api/gov/dashcam/stats` returns counts across all non-demo detections by default. Any downstream report or dashboard that shows these numbers must state: the time range, whether demo data is excluded, and that the confirmation rate reflects officer review of AI suggestions rather than verified ground-truth accuracy.
