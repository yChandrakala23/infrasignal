#!/usr/bin/env python3
"""
prepare_dataset.py — RDD2022 India subset → YOLO format

Downloads the RDD2022 India subset (from Kaggle or the official URL), converts
Pascal VOC XML annotations to YOLO label files, creates reproducible
video-level train/val/test splits (70/15/15), writes split list files, and
emits a dataset.yaml suitable for direct use with Ultralytics YOLO.

Usage
-----
  python scripts/dashcam/prepare_dataset.py --source kaggle --data-dir ./data/rdd2022
  python scripts/dashcam/prepare_dataset.py --source url    --data-dir ./data/rdd2022
  python scripts/dashcam/prepare_dataset.py --check-license

Requirements
------------
  pip install kaggle tqdm          # for --source kaggle
  pip install requests tqdm        # for --source url
  Standard-library modules used: argparse, pathlib, xml.etree.ElementTree,
  shutil, random, csv, collections, math, os, sys.
"""

from __future__ import annotations

import argparse
import collections
import csv
import math
import os
import random
import shutil
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import NamedTuple

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

RANDOM_SEED = 42

# Class mapping as specified in the design document.
CLASS_MAP: dict[str, int] = {"D00": 0, "D10": 1, "D20": 2, "D40": 3}

# Split fractions (must sum to 1.0).
SPLIT_TRAIN = 0.70
SPLIT_VAL = 0.15
SPLIT_TEST = 0.15

# Official RDD2022 direct-download URL (IEEE Dataport / Zenodo mirror).
# The India subset lives inside the full archive; we target the smallest
# publicly mirrored standalone zip when available.
RDD2022_URL = (
    "https://zenodo.org/record/7524945/files/RDD2022_India.zip?download=1"
)

# Kaggle dataset slug (requires a configured ~/.kaggle/kaggle.json).
KAGGLE_DATASET = "atikumar/rdd2022"

LICENSE_NOTICE = """\
RDD2022 dataset by Deeksha Arya et al.
License: Creative Commons Attribution 4.0 International (CC BY 4.0).
Source: https://github.com/sekilab/RoadDamageDetector
Please cite: Arya et al., "RDD2022: A multi-national image dataset for
  automatic Road Damage Detection", 2022.
"""

# ---------------------------------------------------------------------------
# Data structures
# ---------------------------------------------------------------------------


class YoloLabel(NamedTuple):
    class_id: int
    cx: float
    cy: float
    w: float
    h: float


# ---------------------------------------------------------------------------
# License
# ---------------------------------------------------------------------------


def print_license() -> None:
    print(LICENSE_NOTICE)


# ---------------------------------------------------------------------------
# Download helpers
# ---------------------------------------------------------------------------


def _download_kaggle(data_dir: Path) -> Path:
    """Download the RDD2022 India images via the Kaggle API."""
    try:
        import kaggle  # noqa: F401 — imported for side-effect (auth check)
    except ImportError:
        sys.exit(
            "ERROR: 'kaggle' package not found. Install it with:\n"
            "  pip install kaggle\n"
            "and place your API key at ~/.kaggle/kaggle.json"
        )

    zip_dir = data_dir / "downloads"
    zip_dir.mkdir(parents=True, exist_ok=True)

    print(f"[download] Fetching {KAGGLE_DATASET} from Kaggle …")
    os.system(
        f'kaggle datasets download -d "{KAGGLE_DATASET}" -p "{zip_dir}" --unzip'
    )

    # After unzip the Kaggle dataset places files at:
    #   {zip_dir}/RDD2022/India/train/images/
    #   {zip_dir}/RDD2022/India/train/annotations/xmls/
    india_root = zip_dir / "RDD2022" / "India"
    if not india_root.exists():
        sys.exit(
            f"ERROR: Expected India subset at {india_root} after Kaggle download.\n"
            "Check that the Kaggle dataset slug is correct."
        )
    return india_root


def _download_url(data_dir: Path) -> Path:
    """Download the RDD2022 India zip from the URL mirror and extract it."""
    try:
        import requests
    except ImportError:
        sys.exit(
            "ERROR: 'requests' package not found. Install it with:\n"
            "  pip install requests"
        )

    zip_dir = data_dir / "downloads"
    zip_dir.mkdir(parents=True, exist_ok=True)
    zip_path = zip_dir / "RDD2022_India.zip"

    if zip_path.exists():
        print(f"[download] Found cached archive at {zip_path}, skipping download.")
    else:
        print(f"[download] Downloading RDD2022 India subset from:\n  {RDD2022_URL}")
        try:
            response = requests.get(RDD2022_URL, stream=True, timeout=120)
            response.raise_for_status()
        except Exception as exc:  # noqa: BLE001
            sys.exit(f"ERROR: Download failed: {exc}")

        total = int(response.headers.get("content-length", 0))
        downloaded = 0
        with open(zip_path, "wb") as fh:
            for chunk in response.iter_content(chunk_size=1 << 20):
                fh.write(chunk)
                downloaded += len(chunk)
                if total:
                    pct = downloaded / total * 100
                    print(f"\r  {pct:5.1f}% ({downloaded >> 20} MB / {total >> 20} MB)", end="", flush=True)
        print()

    print(f"[extract] Extracting {zip_path} …")
    shutil.unpack_archive(str(zip_path), str(zip_dir))

    india_root = zip_dir / "RDD2022" / "India"
    if not india_root.exists():
        # Some mirrors flatten the path; try one level up.
        india_root = zip_dir / "India"
    if not india_root.exists():
        sys.exit(
            f"ERROR: Could not locate the India subset after extraction.\n"
            f"Looked at:\n  {zip_dir / 'RDD2022' / 'India'}\n  {zip_dir / 'India'}"
        )
    return india_root


# ---------------------------------------------------------------------------
# VOC → YOLO conversion
# ---------------------------------------------------------------------------


def voc_to_yolo(xml_path: Path) -> list[YoloLabel]:
    """Parse a Pascal VOC XML file and return a list of YOLO-format labels.

    Returns an empty list for images with no annotations or with classes
    not in CLASS_MAP (they are silently skipped so the image is still usable
    as a negative example).
    """
    try:
        tree = ET.parse(xml_path)
    except ET.ParseError as exc:
        print(f"  [warn] Skipping malformed XML {xml_path.name}: {exc}")
        return []

    root = tree.getroot()
    size_el = root.find("size")
    if size_el is None:
        return []

    width = int(size_el.findtext("width", "0") or 0)
    height = int(size_el.findtext("height", "0") or 0)
    if width <= 0 or height <= 0:
        return []

    labels: list[YoloLabel] = []
    for obj in root.findall("object"):
        name = (obj.findtext("name") or "").strip()
        class_id = CLASS_MAP.get(name)
        if class_id is None:
            continue  # Unknown class — skip silently.

        bndbox = obj.find("bndbox")
        if bndbox is None:
            continue

        xmin = float(bndbox.findtext("xmin", "0") or 0)
        ymin = float(bndbox.findtext("ymin", "0") or 0)
        xmax = float(bndbox.findtext("xmax", "0") or 0)
        ymax = float(bndbox.findtext("ymax", "0") or 0)

        cx = ((xmin + xmax) / 2.0) / width
        cy = ((ymin + ymax) / 2.0) / height
        w = (xmax - xmin) / width
        h = (ymax - ymin) / height

        # Clamp to [0, 1] to handle minor annotation overruns.
        cx = max(0.0, min(1.0, cx))
        cy = max(0.0, min(1.0, cy))
        w = max(0.0, min(1.0, w))
        h = max(0.0, min(1.0, h))

        labels.append(YoloLabel(class_id, cx, cy, w, h))

    return labels


def convert_annotations(india_root: Path, output_labels_dir: Path) -> dict[str, list[YoloLabel]]:
    """Convert all VOC XMLs to YOLO .txt files.

    Returns a mapping of stem (image base name without extension) → labels.
    """
    xml_dir = india_root / "train" / "annotations" / "xmls"
    if not xml_dir.exists():
        sys.exit(
            f"ERROR: Annotation directory not found at {xml_dir}.\n"
            "Verify that the dataset downloaded correctly."
        )

    output_labels_dir.mkdir(parents=True, exist_ok=True)
    stem_to_labels: dict[str, list[YoloLabel]] = {}

    xml_files = sorted(xml_dir.glob("*.xml"))
    if not xml_files:
        sys.exit(f"ERROR: No XML annotation files found in {xml_dir}.")

    print(f"[convert] Converting {len(xml_files)} XML annotations to YOLO format …")
    for xml_path in xml_files:
        labels = voc_to_yolo(xml_path)
        stem = xml_path.stem  # e.g. "India_000001_00001"
        txt_path = output_labels_dir / f"{stem}.txt"
        with open(txt_path, "w") as fh:
            for lbl in labels:
                fh.write(f"{lbl.class_id} {lbl.cx:.6f} {lbl.cy:.6f} {lbl.w:.6f} {lbl.h:.6f}\n")
        stem_to_labels[stem] = labels

    return stem_to_labels


# ---------------------------------------------------------------------------
# Video-level splitting
# ---------------------------------------------------------------------------


def _video_id(stem: str) -> str:
    """Extract the video ID from an image filename stem.

    Example: "India_000001_00001" → "India_000001"
    The last underscore-separated token is the frame index; everything before
    it is the video identifier.
    """
    import re
    if re.fullmatch(r"[A-Za-z]+_\d+", stem):
        return stem        # RDD2022 images ("India_000311") are single photographs, not frames of a video: one image = one group.
                           # (Splitting on the last "_" would put every India image into ONE group and make a real test split impossible.)
    parts = stem.rsplit("_", 1)
    return parts[0] if len(parts) == 2 else stem


def make_splits(
    image_dir: Path,
    stem_to_labels: dict[str, list[YoloLabel]],
    splits_dir: Path,
) -> dict[str, list[str]]:
    """Create reproducible video-level train/val/test splits.

    Returns a dict with keys 'train', 'val', 'test', each holding a list of
    image paths (relative to data_dir) suitable for writing to split .txt files.
    """
    # Collect all image stems present on disk (India_*.jpg).
    image_files = sorted(image_dir.glob("India_*.jpg"))
    if not image_files:
        # Fallback: accept any .jpg in case naming differs.
        image_files = sorted(image_dir.glob("*.jpg"))
    if not image_files:
        sys.exit(f"ERROR: No JPEG images found in {image_dir}.")

    print(f"[split] Found {len(image_files)} images.")

    # Group image stems by video id.
    video_to_stems: dict[str, list[str]] = collections.defaultdict(list)
    for img_path in image_files:
        stem = img_path.stem
        vid = _video_id(stem)
        video_to_stems[vid].append(stem)

    video_ids = sorted(video_to_stems.keys())
    n = len(video_ids)
    print(f"[split] Found {n} unique video sequences.")

    random.seed(RANDOM_SEED)
    random.shuffle(video_ids)

    n_train = math.ceil(n * SPLIT_TRAIN)
    n_val = math.ceil(n * SPLIT_VAL)
    # test gets whatever remains.

    train_vids = set(video_ids[:n_train])
    val_vids = set(video_ids[n_train : n_train + n_val])
    test_vids = set(video_ids[n_train + n_val :])

    result: dict[str, list[str]] = {"train": [], "val": [], "test": []}
    for vid, stems in video_to_stems.items():
        if vid in train_vids:
            bucket = "train"
        elif vid in val_vids:
            bucket = "val"
        else:
            bucket = "test"
        for stem in stems:
            # Path relative to data_dir root (what YOLO expects in split files).
            result[bucket].append(f"images/{stem}.jpg")

    # Sort each split for determinism.
    for bucket in result:
        result[bucket].sort()

    splits_dir.mkdir(parents=True, exist_ok=True)
    for bucket, paths in result.items():
        split_file = splits_dir / f"{bucket}.txt"
        with open(split_file, "w") as fh:
            fh.write("\n".join(paths) + "\n")
        print(f"[split] {bucket:5s}: {len(paths):5d} frames written to {split_file}")

    return result


# ---------------------------------------------------------------------------
# dataset.yaml
# ---------------------------------------------------------------------------


def write_dataset_yaml(data_dir: Path) -> None:
    yaml_path = data_dir / "dataset.yaml"
    content = (
        f"path: {data_dir.resolve()}\n"
        "train: splits/train.txt\n"
        "val:   splits/val.txt\n"
        "test:  splits/test.txt\n"
        "nc: 4\n"
        "names: [D00, D10, D20, D40]\n"
    )
    with open(yaml_path, "w") as fh:
        fh.write(content)
    print(f"[yaml] dataset.yaml written to {yaml_path}")


# ---------------------------------------------------------------------------
# Summary
# ---------------------------------------------------------------------------


def _class_distribution(stems: list[str], stem_to_labels: dict[str, list[YoloLabel]]) -> dict[str, int]:
    counts: dict[str, int] = {name: 0 for name in CLASS_MAP}
    for stem in stems:
        # Derive stem from "images/India_000001_00001.jpg" → "India_000001_00001"
        path_stem = Path(stem).stem
        for lbl in stem_to_labels.get(path_stem, []):
            class_name = next(k for k, v in CLASS_MAP.items() if v == lbl.class_id)
            counts[class_name] += 1
    return counts


def print_summary(
    splits: dict[str, list[str]],
    stem_to_labels: dict[str, list[YoloLabel]],
) -> None:
    total = sum(len(v) for v in splits.values())
    print("\n" + "=" * 60)
    print("DATASET SUMMARY")
    print("=" * 60)
    print(f"Total images : {total}")
    for bucket in ("train", "val", "test"):
        imgs = splits[bucket]
        dist = _class_distribution(imgs, stem_to_labels)
        dist_str = "  ".join(f"{k}:{v}" for k, v in dist.items())
        print(f"  {bucket:5s} : {len(imgs):5d} frames  |  {dist_str}")
    print("=" * 60)


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Prepare the RDD2022 India subset for YOLO training.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument(
        "--source",
        choices=["kaggle", "url"],
        default="kaggle",
        help="Where to download the dataset from (default: kaggle).",
    )
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=Path("./data/rdd2022"),
        metavar="DIR",
        help="Root directory for downloaded data and outputs (default: ./data/rdd2022).",
    )
    parser.add_argument(
        "--skip-download",
        action="store_true",
        help=(
            "Skip the download step and use an already-extracted India subset "
            "at {data_dir}/downloads/RDD2022/India."
        ),
    )
    parser.add_argument(
        "--check-license",
        action="store_true",
        help="Print the RDD2022 dataset license notice and exit.",
    )
    return parser


def main() -> None:
    parser = build_arg_parser()
    args = parser.parse_args()

    if args.check_license:
        print_license()
        return

    data_dir: Path = args.data_dir.resolve()
    data_dir.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------ #
    # Step 1 — Download (or locate) the India subset                     #
    # ------------------------------------------------------------------ #
    if args.skip_download:
        india_root = data_dir / "downloads" / "RDD2022" / "India"
        if not india_root.exists():
            sys.exit(
                f"ERROR: --skip-download was set but India subset not found at {india_root}."
            )
        print(f"[download] Skipping download; using existing data at {india_root}")
    elif args.source == "kaggle":
        india_root = _download_kaggle(data_dir)
    else:
        india_root = _download_url(data_dir)

    # ------------------------------------------------------------------ #
    # Step 2 — Convert VOC → YOLO labels                                 #
    # ------------------------------------------------------------------ #
    labels_dir = data_dir / "labels"
    stem_to_labels = convert_annotations(india_root, labels_dir)

    # ------------------------------------------------------------------ #
    # Step 3 — Symlink / copy images to data_dir/images                  #
    # ------------------------------------------------------------------ #
    images_src = india_root / "train" / "images"
    images_dst = data_dir / "images"
    if not images_dst.exists():
        print(f"[images] Linking {images_src} → {images_dst}")
        try:
            images_dst.symlink_to(images_src.resolve())
        except (OSError, NotImplementedError):
            # Symlinks may be unavailable (e.g. Windows without Developer Mode).
            print("[images] Symlink failed; copying images instead (this may be slow)…")
            shutil.copytree(str(images_src), str(images_dst))
    else:
        print(f"[images] Images directory already exists at {images_dst}, skipping.")

    # ------------------------------------------------------------------ #
    # Step 4 — Create splits                                             #
    # ------------------------------------------------------------------ #
    splits_dir = data_dir / "splits"
    splits = make_splits(images_dst, stem_to_labels, splits_dir)

    # ------------------------------------------------------------------ #
    # Step 5 — Write dataset.yaml                                        #
    # ------------------------------------------------------------------ #
    write_dataset_yaml(data_dir)

    # ------------------------------------------------------------------ #
    # Step 6 — Print summary                                             #
    # ------------------------------------------------------------------ #
    print_summary(splits, stem_to_labels)

    print(
        f"\n[done] Dataset prepared at {data_dir}\n"
        "       To start training:\n"
        f"         yolo detect train data={data_dir}/dataset.yaml model=yolov8n.pt"
    )


if __name__ == "__main__":
    main()
