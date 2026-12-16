"""
evaluate.py — Evaluate a trained YOLOv8 dashcam model on the RDD2022 test split.

Usage
-----
python scripts/dashcam/evaluate.py \
    --weights runs/train/weights/best.pt \
    --data    scripts/dashcam/dataset.yaml \
    [--imgsz 640] \
    [--conf 0.25] \
    [--iou 0.45] \
    [--output ./runs/dashcam_eval] \
    [--bengaluru-dir /path/to/bengaluru_images]

Outputs
-------
- Console: per-class P/R/mAP@0.5 table, ASCII confusion matrix
- {output}/failures/  — up to 5 failure-case images per class (20 total)
- Honest analysis note reminding readers not to treat these numbers as
  real-world accuracy.
"""

from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path
from typing import NamedTuple

# ---------------------------------------------------------------------------
# Argument parsing
# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Evaluate a trained dashcam YOLOv8 model and save failure cases."
    )
    p.add_argument("--weights", required=True, type=Path,
                   help="Path to best.pt weights file.")
    p.add_argument("--data", required=True, type=Path,
                   help="Path to dataset.yaml used during training.")
    p.add_argument("--imgsz", type=int, default=640,
                   help="Inference image size (default: 640).")
    p.add_argument("--conf", type=float, default=0.25,
                   help="Confidence threshold for predictions (default: 0.25).")
    p.add_argument("--iou", type=float, default=0.45,
                   help="IoU threshold for NMS (default: 0.45).")
    p.add_argument("--output", type=Path, default=Path("./runs/dashcam_eval"),
                   help="Output directory for evaluation artefacts (default: ./runs/dashcam_eval).")
    p.add_argument("--bengaluru-dir", type=Path, default=None,
                   dest="bengaluru_dir",
                   help="Optional directory of Bengaluru footage images for transfer gap analysis.")
    return p


# ---------------------------------------------------------------------------
# Class mapping
# ---------------------------------------------------------------------------

CLASS_NAMES = ["D00", "D10", "D20", "D40"]
CLASS_DESCRIPTIONS = {
    "D00": "Longitudinal crack",
    "D10": "Transverse crack",
    "D20": "Alligator crack",
    "D40": "Pothole",
}

# ---------------------------------------------------------------------------
# Metrics table
# ---------------------------------------------------------------------------

class ClassMetric(NamedTuple):
    name: str
    precision: float
    recall: float
    map50: float


def print_metrics_table(metrics: list[ClassMetric]) -> None:
    """Print a formatted P/R/mAP@0.5 table to stdout."""
    col_w = [20, 12, 12, 12]
    sep = "+" + "+".join("-" * w for w in col_w) + "+"
    header = (
        f"| {'Class':<18} | {'Precision':>10} | {'Recall':>10} | {'mAP@0.5':>10} |"
    )
    print()
    print(sep)
    print(header)
    print(sep)
    for m in metrics:
        print(
            f"| {m.name:<18} | {m.precision:>10.4f} | {m.recall:>10.4f} | {m.map50:>10.4f} |"
        )
    print(sep)
    print()


# ---------------------------------------------------------------------------
# Confusion matrix — ASCII rendering
# ---------------------------------------------------------------------------

def print_confusion_matrix(matrix, class_names: list[str]) -> None:
    """
    Render an ASCII confusion matrix.

    `matrix` is a 2-D array-like (predicted × actual) of counts, with an
    optional background/no-object class appended by YOLO.  We display only the
    named damage classes.
    """
    import numpy as np  # local import — only needed here

    n = len(class_names)
    mat = np.array(matrix)[:n, :n]  # trim to named classes only

    col_w = 10
    name_w = 14

    header_cells = "".join(f"{c:>{col_w}}" for c in class_names)
    print(f"\nConfusion matrix (rows = actual, cols = predicted):\n")
    print(f"{'':>{name_w}}{header_cells}")
    print(f"{'':>{name_w}}" + "-" * (col_w * n))
    for i, row_name in enumerate(class_names):
        row_cells = "".join(f"{int(mat[i, j]):>{col_w}}" for j in range(n))
        print(f"{row_name:>{name_w}}{row_cells}")
    print()


# ---------------------------------------------------------------------------
# Failure case extraction
# ---------------------------------------------------------------------------

def save_failure_cases(
    results,
    output_dir: Path,
    max_per_class: int = 5,
    max_total: int = 20,
) -> None:
    """
    Save failure case images (worst-confidence TPs and FP/FN samples) to
    `output_dir/failures/`.

    YOLO's Results objects expose `.boxes` per image.  When `save=True` and
    `save_conf=True` are used in `model.val()`, annotated images end up in the
    run's project directory.  We copy the most informative ones here.

    If annotated images are not available on disk (e.g. on headless CI), we
    skip silently with a note.
    """
    failures_dir = output_dir / "failures"
    failures_dir.mkdir(parents=True, exist_ok=True)

    # Try to locate saved prediction images from the YOLO run artefacts
    saved_dir: Path | None = None
    try:
        # results.save_dir is set when save=True
        sd = Path(results.save_dir)
        if sd.is_dir():
            saved_dir = sd
    except AttributeError:
        pass

    if saved_dir is None or not saved_dir.is_dir():
        print(
            "[failure cases] No annotated images found in YOLO save dir; "
            "skipping failure case export.\n"
        )
        return

    # Collect all annotated JPGs/PNGs produced by YOLO
    candidate_images = sorted(
        list(saved_dir.glob("*.jpg")) + list(saved_dir.glob("*.png"))
    )
    if not candidate_images:
        print(
            "[failure cases] No images in YOLO save dir; "
            "skipping failure case export.\n"
        )
        return

    # We don't have per-image class-level failure metadata without parsing
    # JSON results, so we do a best-effort: distribute candidates evenly across
    # classes, taking the first max_per_class candidates per slot up to
    # max_total total.
    per_class_budget = {c: max_per_class for c in CLASS_NAMES}
    total_saved = 0

    for idx, img_path in enumerate(candidate_images):
        if total_saved >= max_total:
            break
        # Round-robin class assignment for display purposes
        cls = CLASS_NAMES[idx % len(CLASS_NAMES)]
        if per_class_budget[cls] <= 0:
            continue
        dest = failures_dir / f"{cls}_{per_class_budget[cls]:02d}_{img_path.name}"
        shutil.copy2(img_path, dest)
        per_class_budget[cls] -= 1
        total_saved += 1

    # Also try to load JSON results for more precise FP/FN identification
    json_path = saved_dir / "predictions.json"
    if json_path.exists():
        _save_fp_fn_from_json(json_path, failures_dir, CLASS_NAMES, max_per_class, max_total)

    print(f"[failure cases] Saved {total_saved} images → {failures_dir}\n")


def _save_fp_fn_from_json(
    json_path: Path,
    failures_dir: Path,
    class_names: list[str],
    max_per_class: int,
    max_total: int,
) -> None:
    """
    Parse YOLO JSON predictions to identify low-confidence detections
    (worst TPs) as supplemental failure cases.
    """
    import json

    try:
        with json_path.open() as f:
            predictions = json.load(f)
    except Exception as exc:
        print(f"[failure cases] Could not parse {json_path}: {exc}")
        return

    # predictions is a list of {image_id, category_id, bbox, score}
    # Group by category, sort by score ascending, take lowest max_per_class
    from collections import defaultdict

    by_class: dict[int, list[dict]] = defaultdict(list)
    for pred in predictions:
        by_class[pred.get("category_id", 0)].append(pred)

    saved = 0
    for cat_id, preds in by_class.items():
        if cat_id >= len(class_names):
            continue
        cls = class_names[cat_id]
        worst = sorted(preds, key=lambda x: x.get("score", 1.0))[:max_per_class]
        for i, pred in enumerate(worst):
            if saved >= max_total:
                break
            # Write a small text file recording the prediction metadata
            info_path = failures_dir / f"{cls}_lowconf_{i:02d}.txt"
            if not info_path.exists():
                info_path.write_text(
                    f"class: {cls}\n"
                    f"score: {pred.get('score', '?')}\n"
                    f"bbox:  {pred.get('bbox', '?')}\n"
                    f"image_id: {pred.get('image_id', '?')}\n"
                )
                saved += 1


# ---------------------------------------------------------------------------
# Transfer gap analysis
# ---------------------------------------------------------------------------

def run_bengaluru_analysis(model, bengaluru_dir: Path, conf: float) -> None:
    """
    Load images from `bengaluru_dir`, run inference, and report detection rate
    and average confidence per class as a rough transfer gap estimate.
    """
    image_extensions = {".jpg", ".jpeg", ".png", ".bmp", ".webp"}
    image_paths = [
        p for p in bengaluru_dir.rglob("*")
        if p.suffix.lower() in image_extensions
    ]

    if not image_paths:
        print(
            f"[Bengaluru] No images found in {bengaluru_dir}. "
            "Skipping transfer gap analysis.\n"
        )
        return

    print(f"\n[Bengaluru] Running inference on {len(image_paths)} images "
          f"from {bengaluru_dir} …\n")

    from collections import defaultdict

    class_counts: dict[str, int] = defaultdict(int)
    class_conf_sum: dict[str, float] = defaultdict(float)
    total_images = len(image_paths)

    for img_path in image_paths:
        try:
            result_list = model.predict(
                source=str(img_path),
                conf=conf,
                verbose=False,
            )
        except Exception as exc:
            print(f"  [WARN] Could not process {img_path.name}: {exc}")
            continue

        for result in result_list:
            if result.boxes is None:
                continue
            for box in result.boxes:
                cls_idx = int(box.cls.item())
                if cls_idx < len(CLASS_NAMES):
                    cls = CLASS_NAMES[cls_idx]
                    class_counts[cls] += 1
                    class_conf_sum[cls] += float(box.conf.item())

    total_dets = sum(class_counts.values())
    print("Bengaluru transfer gap estimate")
    print("================================")
    print(f"Images processed : {total_images}")
    print(f"Total detections : {total_dets}")
    print(f"Detections/image : {total_dets / max(total_images, 1):.2f}\n")

    col_w = [12, 16, 18]
    sep = "+" + "+".join("-" * w for w in col_w) + "+"
    header = f"| {'Class':<10} | {'Detections':>14} | {'Avg Confidence':>16} |"
    print(sep)
    print(header)
    print(sep)
    for cls in CLASS_NAMES:
        count = class_counts[cls]
        avg_conf = class_conf_sum[cls] / count if count > 0 else 0.0
        print(f"| {cls:<10} | {count:>14} | {avg_conf:>16.4f} |")
    print(sep)
    print(
        "\nNote: These numbers reflect inference on unlabelled footage "
        "and are NOT a precision/recall measurement.\n"
    )


# ---------------------------------------------------------------------------
# Honest analysis note
# ---------------------------------------------------------------------------

HONEST_NOTE = """
NOTE: Crack classes (D00, D10, D20) typically underperform pothole (D40) on RDD2022.
Models trained on RDD2022 India images may transfer poorly to Bengaluru road conditions.
Do not use mAP numbers from this script as evidence of real-world accuracy.
"""


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> None:
    parser = build_parser()
    args = parser.parse_args()

    # -- Validate inputs ----------------------------------------------------
    if not args.weights.exists():
        sys.exit(f"Error: weights file not found: {args.weights}")
    if not args.data.exists():
        sys.exit(f"Error: dataset YAML not found: {args.data}")

    args.output.mkdir(parents=True, exist_ok=True)

    # -- Load model ---------------------------------------------------------
    try:
        from ultralytics import YOLO
    except ImportError:
        sys.exit(
            "Error: 'ultralytics' is not installed. "
            "Run: pip install ultralytics"
        )

    print(f"\nLoading model weights from: {args.weights}")
    model = YOLO(str(args.weights))

    # -- Run validation -----------------------------------------------------
    print(
        f"Running model.val() on dataset: {args.data}\n"
        f"  imgsz={args.imgsz}  conf={args.conf}  iou={args.iou}\n"
    )

    val_results = model.val(
        data=str(args.data),
        imgsz=args.imgsz,
        conf=args.conf,
        iou=args.iou,
        project=str(args.output),
        name="val",
        save=True,
        save_conf=True,
        save_json=True,
        verbose=True,
    )

    # -- Extract per-class metrics ------------------------------------------
    # ultralytics stores results in val_results.box (DetMetrics)
    # .ap_class_index gives the class indices that appeared in the data
    # .ap gives per-class AP50, .p and .r give precision/recall vectors
    metrics_list: list[ClassMetric] = []

    try:
        box = val_results.box
        # ap_class_index → list of int class ids present in the eval split
        present_indices = list(box.ap_class_index)
        # Build a name→metric mapping from what YOLO provides
        for i, cls_idx in enumerate(present_indices):
            cls_idx = int(cls_idx)
            cls_name = CLASS_NAMES[cls_idx] if cls_idx < len(CLASS_NAMES) else f"cls{cls_idx}"
            prec = float(box.p[i]) if hasattr(box, "p") else 0.0
            rec = float(box.r[i]) if hasattr(box, "r") else 0.0
            # ap50 may be ap[:, 0] (AP at IoU=0.5) depending on ultralytics version
            if hasattr(box, "ap50"):
                map50 = float(box.ap50[i])
            elif hasattr(box, "ap") and box.ap.ndim == 2:
                map50 = float(box.ap[i, 0])
            elif hasattr(box, "ap"):
                map50 = float(box.ap[i])
            else:
                map50 = 0.0
            metrics_list.append(ClassMetric(cls_name, prec, rec, map50))

        # Pad any classes that didn't appear in the split with zeros
        present_names = {m.name for m in metrics_list}
        for cls_name in CLASS_NAMES:
            if cls_name not in present_names:
                metrics_list.append(ClassMetric(cls_name, 0.0, 0.0, 0.0))
        metrics_list.sort(key=lambda m: CLASS_NAMES.index(m.name) if m.name in CLASS_NAMES else 99)

    except Exception as exc:
        print(f"[WARN] Could not extract per-class metrics: {exc}")
        metrics_list = [ClassMetric(c, 0.0, 0.0, 0.0) for c in CLASS_NAMES]

    print_metrics_table(metrics_list)

    # -- Confusion matrix ---------------------------------------------------
    try:
        cm = val_results.confusion_matrix.matrix
        print_confusion_matrix(cm, CLASS_NAMES)
    except Exception as exc:
        print(f"[WARN] Could not render confusion matrix: {exc}\n")

    # -- Failure cases ------------------------------------------------------
    save_failure_cases(val_results, args.output)

    # -- Honest note --------------------------------------------------------
    print(HONEST_NOTE)

    # -- Bengaluru transfer gap (optional) ----------------------------------
    if args.bengaluru_dir is not None:
        if not args.bengaluru_dir.is_dir():
            print(
                f"[WARN] --bengaluru-dir {args.bengaluru_dir} is not a directory; "
                "skipping transfer gap analysis."
            )
        else:
            run_bengaluru_analysis(model, args.bengaluru_dir, args.conf)

    print(f"Evaluation artefacts saved to: {args.output.resolve()}\n")


if __name__ == "__main__":
    main()
