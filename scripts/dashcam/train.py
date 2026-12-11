"""
Train YOLOv8n on the RDD2022 road damage dataset.

Run this script on Google Colab or Kaggle with a GPU runtime.
For Colab free tier, use `--imgsz 416 --batch 8 --epochs 30` for faster training.

To resume: python train.py --data dataset.yaml --resume runs/dashcam/yolov8n-rdd2022/weights/last.pt
"""

import argparse
import csv
import shutil
import sys
from pathlib import Path


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Train YOLOv8n on RDD2022 for road damage detection.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument(
        "--data",
        type=Path,
        required=True,
        help="Path to dataset.yaml produced by prepare_dataset.py",
    )
    parser.add_argument(
        "--epochs",
        type=int,
        default=50,
        help="Number of training epochs",
    )
    parser.add_argument(
        "--imgsz",
        type=int,
        default=640,
        help="Input image size in pixels (use 416 on Colab free tier)",
    )
    parser.add_argument(
        "--batch",
        type=int,
        default=16,
        help="Batch size (use 8 on Colab free tier)",
    )
    parser.add_argument(
        "--device",
        type=str,
        default="0",
        help="Device string: 'cpu', '0' for first GPU, '0,1' for multi-GPU",
    )
    parser.add_argument(
        "--resume",
        type=Path,
        default=None,
        help=(
            "Path to a checkpoint .pt file to resume training from, "
            "or 'last.pt' to auto-locate the latest checkpoint"
        ),
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("./runs/dashcam"),
        help="Root output directory for training runs",
    )
    parser.add_argument(
        "--name",
        type=str,
        default="yolov8n-rdd2022",
        help="Run name (subdirectory under --output)",
    )
    return parser.parse_args()


def resolve_checkpoint(resume_arg: Path, output: Path, name: str) -> Path:
    """Return the resolved checkpoint path.

    If the user passed a bare 'last.pt' filename (not an existing path),
    search under the expected run directory and return the most recently
    modified checkpoint found there.
    """
    if resume_arg.exists():
        return resume_arg

    # Bare filename: search the run output directory
    run_dir = output / name / "weights"
    candidates = list(run_dir.glob("*.pt"))
    if not candidates:
        print(
            f"ERROR: --resume was set to '{resume_arg}' but the file does not exist "
            f"and no .pt files were found in {run_dir}.",
            file=sys.stderr,
        )
        sys.exit(1)

    # Prefer last.pt; fall back to the most recently modified file
    last = run_dir / "last.pt"
    if last.exists():
        return last

    return max(candidates, key=lambda p: p.stat().st_mtime)


def print_final_metrics(run_dir: Path) -> None:
    """Read the results CSV written by YOLO and print the final epoch metrics."""
    results_csv = run_dir / "results.csv"
    if not results_csv.exists():
        print("Warning: results.csv not found — cannot display final metrics.")
        return

    with results_csv.open(newline="") as fh:
        reader = csv.DictReader(fh)
        rows = list(reader)

    if not rows:
        print("Warning: results.csv is empty.")
        return

    last = {k.strip(): v.strip() for k, v in rows[-1].items()}

    print("\n── Final epoch metrics ──────────────────────────────────")
    # Print a readable subset of the YOLO results columns
    metric_keys = [
        "epoch",
        "train/box_loss",
        "train/cls_loss",
        "train/dfl_loss",
        "metrics/precision(B)",
        "metrics/recall(B)",
        "metrics/mAP50(B)",
        "metrics/mAP50-95(B)",
        "val/box_loss",
        "val/cls_loss",
        "val/dfl_loss",
    ]
    for key in metric_keys:
        if key in last:
            print(f"  {key:<35} {last[key]}")
    print("─────────────────────────────────────────────────────────\n")


def main() -> None:
    args = parse_args()

    # ── Validate inputs ───────────────────────────────────────────────────────
    if not args.data.exists():
        print(
            f"ERROR: dataset.yaml not found at '{args.data}'. "
            "Run prepare_dataset.py first.",
            file=sys.stderr,
        )
        sys.exit(1)

    # ── Import ultralytics (deferred so argparse errors show without it) ──────
    try:
        from ultralytics import YOLO  # type: ignore[import]
    except ImportError:
        print(
            "ERROR: ultralytics is not installed.\n"
            "Install it with:  pip install ultralytics",
            file=sys.stderr,
        )
        sys.exit(1)

    # ── Resolve device ────────────────────────────────────────────────────────
    device = args.device
    try:
        import torch  # type: ignore[import]

        if device != "cpu":
            if not torch.cuda.is_available():
                print(
                    f"WARNING: CUDA is not available; falling back to CPU "
                    f"(requested device='{device}')."
                )
                device = "cpu"
    except ImportError:
        # torch not explicitly installed; ultralytics manages its own torch dep
        pass

    # ── Load model ────────────────────────────────────────────────────────────
    if args.resume is not None:
        checkpoint = resolve_checkpoint(args.resume, args.output, args.name)
        print(f"Resuming training from checkpoint: {checkpoint}")
        model = YOLO(str(checkpoint))
        resume = True
    else:
        print("Loading YOLOv8n base weights (downloads automatically if needed)…")
        model = YOLO("yolov8n.pt")
        resume = False

    # ── Train ─────────────────────────────────────────────────────────────────
    print(
        f"\nStarting training:\n"
        f"  data    : {args.data}\n"
        f"  epochs  : {args.epochs}\n"
        f"  imgsz   : {args.imgsz}\n"
        f"  batch   : {args.batch}\n"
        f"  device  : {device}\n"
        f"  output  : {args.output / args.name}\n"
        f"  resume  : {resume}\n"
    )

    results = model.train(
        data=str(args.data.resolve()),
        epochs=args.epochs,
        imgsz=args.imgsz,
        batch=args.batch,
        device=device,
        project=str(args.output),
        name=args.name,
        resume=resume,
        exist_ok=True,
    )

    # ── Locate the run directory YOLO actually used ───────────────────────────
    # model.trainer.save_dir is a Path set by ultralytics after training
    try:
        run_dir: Path = Path(model.trainer.save_dir)
    except AttributeError:
        run_dir = args.output / args.name

    # ── Copy best.pt to a predictable location ────────────────────────────────
    yolo_best = run_dir / "weights" / "best.pt"
    dest_weights_dir = args.output / args.name / "weights"
    dest_weights_dir.mkdir(parents=True, exist_ok=True)
    dest_best = dest_weights_dir / "best.pt"

    if yolo_best.exists():
        if yolo_best.resolve() != dest_best.resolve():
            shutil.copy2(yolo_best, dest_best)
        print(f"\nBest weights saved to: {dest_best.resolve()}")
    else:
        print(
            "WARNING: best.pt was not found in the YOLO output directory. "
            "Check the run directory for available weights.",
            file=sys.stderr,
        )

    # ── Print final metrics ───────────────────────────────────────────────────
    print_final_metrics(run_dir)

    print(f"Training complete.  Best weights: {dest_best.resolve()}")


if __name__ == "__main__":
    main()
