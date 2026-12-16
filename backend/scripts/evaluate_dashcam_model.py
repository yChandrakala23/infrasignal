"""Measure the dashcam model on labelled RDD2022 images (Pascal-VOC XML) at several confidence thresholds.

    python -m scripts.evaluate_dashcam_model IMAGES_DIR XML_DIR [--model PATH] [--iou 0.5]

Prints precision and recall (a detection counts as correct when it has the same class as a not-yet-matched ground-truth box and
IoU >= --iou). IMPORTANT: this reports how the model does on the images YOU give it. If those images were part of the model's
training set the numbers are optimistic and say nothing about Bengaluru footage. The report states how many images were used.
"""
import argparse, os, sys, xml.etree.ElementTree as ET
from pathlib import Path

CLASSES = {"D00": 0, "D10": 1, "D20": 2, "D40": 3}


def load_gt(xml_path):
    boxes = []
    for o in ET.parse(xml_path).getroot().iter("object"):
        n = (o.findtext("name") or "").strip()
        if n not in CLASSES:
            continue
        b = o.find("bndbox")
        boxes.append((CLASSES[n], [float(b.findtext(k)) for k in ("xmin", "ymin", "xmax", "ymax")]))
    return boxes


def iou(a, b):
    ix = max(0, min(a[2], b[2]) - max(a[0], b[0])); iy = max(0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    u = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / u if u > 0 else 0.0


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("images"); ap.add_argument("xmls")
    ap.add_argument("--model", default=os.getenv("DASHCAM_MODEL_PATH", "../models/yolov8n-rdd2022-pretrained.pt"))
    ap.add_argument("--iou", type=float, default=0.5)
    ap.add_argument("--thresholds", default="0.1,0.25,0.35,0.5,0.6")
    a = ap.parse_args()
    from app.dashcam_detector import resolve_model_path
    from ultralytics import YOLO
    model = YOLO(str(resolve_model_path(a.model)))
    imgs = [p for p in sorted(Path(a.images).glob("*")) if p.suffix.lower() in (".jpg", ".jpeg", ".png") and (Path(a.xmls) / (p.stem + ".xml")).exists()]
    if not imgs:
        print("No image has a matching XML file."); return 1
    gts = {p: load_gt(Path(a.xmls) / (p.stem + ".xml")) for p in imgs}
    preds = {}
    for p in imgs:
        r = model.predict(str(p), conf=0.05, verbose=False)[0]
        preds[p] = [(int(b.cls[0]), float(b.conf[0]), [float(x) for x in b.xyxy[0]]) for b in r.boxes]
    n_gt = sum(len(v) for v in gts.values())
    print(f"images: {len(imgs)}   ground-truth boxes: {n_gt}   IoU>={a.iou}")
    print("conf   detections  TP   precision  recall")
    for t in [float(x) for x in a.thresholds.split(",")]:
        tp = nd = 0
        for p in imgs:
            used = set()
            for cls, conf, box in sorted(preds[p], key=lambda d: -d[1]):
                if conf < t:
                    continue
                nd += 1
                best, bj = 0.0, None
                for j, (gc, gb) in enumerate(gts[p]):
                    if j in used or gc != cls:
                        continue
                    v = iou(box, gb)
                    if v > best:
                        best, bj = v, j
                if bj is not None and best >= a.iou:
                    tp += 1; used.add(bj)
        print(f"{t:<6} {nd:<11} {tp:<4} {tp / nd if nd else 0:<10.2f} {tp / n_gt if n_gt else 0:.2f}")
    print("\nNOTE: if these images were in the model's training set, treat the numbers as an upper bound.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
