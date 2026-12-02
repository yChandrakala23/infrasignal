"""NLP classification of citizen road complaints.

Free text in, one of five road-problem categories (or "other") out:

    pothole · road_blockage · waterlogging · construction_roadwork · damaged_road · other

The model is deliberately small and inspectable: TF-IDF features (word 1-2 grams plus character 2-5 grams, which makes
it tolerant of typos and romanised words) feeding a multinomial logistic regression. It is trained when the server
first needs it, from the labelled examples in data/complaints_nlp/train.json. No model file is committed, so the code
and the data are the only things to review. Training is deterministic.

What the classifier will NOT do (and the API says so):
  * It never claims to understand every complaint. When its top probability is below a threshold chosen by
    cross-validation on the training data only, it returns status "uncertain" and no category, and the report is
    queued for a person to decide.
  * Text mostly in a non-Latin script (Kannada, Hindi, Tamil...) is rejected as "unsupported_language": the training
    data is English with a handful of romanised Kannada words, so the model has no basis to classify it.
  * It reads text only. Photos are not used.
"""
import json, os, re, threading
from functools import lru_cache
from pathlib import Path

import numpy as np
from scipy.sparse import hstack
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.model_selection import StratifiedKFold, cross_val_predict
from sklearn.metrics import f1_score

DATA_DIR = Path(__file__).resolve().parents[1] / "data" / "complaints_nlp"
ROAD_LABELS = ["pothole", "road_blockage", "waterlogging", "construction_roadwork", "damaged_road"]
LABELS = ROAD_LABELS + ["other"]
LABEL_NAMES = {"pothole": "Pothole", "road_blockage": "Road blockage", "waterlogging": "Waterlogging",
               "construction_roadwork": "Construction / roadwork", "damaged_road": "Damaged road", "other": "Other / not a road problem"}
MODEL_VERSION = "tfidf-logreg-v1"
C_GRID = (1.0, 3.0, 10.0, 30.0)
TARGET_ACCURACY = 0.90        # accuracy wanted on the complaints the system accepts without a person
MIN_COVERAGE = 0.50           # ...while still accepting at least this share of complaints
MAX_CHARS = 1000


# ----------------------------------------------------------------------------- data
def _read_json(name):
    with open(DATA_DIR / name, encoding="utf-8") as f:
        return json.load(f)


def load_train():
    """-> (texts, labels). train.json is {label: [texts]}."""
    d = _read_json("train.json")
    texts, labels = [], []
    for lab in LABELS:
        for t in d[lab]:
            texts.append(t); labels.append(lab)
    return texts, labels


def load_test():
    """-> (texts, labels, tags). test.json is [[label, text, "tag tag"]]."""
    rows = _read_json("test.json")
    return [r[1] for r in rows], [r[0] for r in rows], [set(r[2].split()) for r in rows]


# ----------------------------------------------------------------------------- text handling
_URL = re.compile(r"https?://\S+|www\.\S+")
_NUM = re.compile(r"\d+")
_WS = re.compile(r"\s+")


def normalise(text: str) -> str:
    t = (text or "")[:MAX_CHARS].lower()
    t = _URL.sub(" ", t)
    t = _NUM.sub(" 0 ", t)
    return _WS.sub(" ", t).strip()


def script_check(text: str):
    """(share of letters that are outside basic Latin, letters). Used to refuse Kannada / Hindi / Tamil script."""
    letters = [c for c in (text or "") if c.isalpha()]
    if not letters:
        return 0.0, 0
    outside = sum(1 for c in letters if ord(c) > 0x024F)   # beyond Latin Extended-B
    return outside / len(letters), len(letters)


# ----------------------------------------------------------------------------- model
class Model:
    def __init__(self, C):
        self.C = C
        self.word = TfidfVectorizer(analyzer="word", ngram_range=(1, 2), sublinear_tf=True, min_df=1, token_pattern=r"(?u)\b[a-z0-9]+\b")
        self.char = TfidfVectorizer(analyzer="char_wb", ngram_range=(2, 5), sublinear_tf=True, min_df=2)
        self.clf = LogisticRegression(C=C, max_iter=2000, class_weight="balanced", solver="lbfgs")

    def _x(self, texts, fit=False):
        n = [normalise(t) for t in texts]
        if fit:
            return hstack([self.word.fit_transform(n), self.char.fit_transform(n)]).tocsr()
        return hstack([self.word.transform(n), self.char.transform(n)]).tocsr()

    def fit(self, texts, labels):
        self.clf.fit(self._x(texts, fit=True), labels)
        self.classes_ = list(self.clf.classes_)
        return self

    def proba(self, texts):
        return self.clf.predict_proba(self._x(texts))

    def known_word_share(self, text):
        toks = re.findall(r"\b[a-z0-9]+\b", normalise(text))
        if not toks:
            return 0.0
        vocab = self.word.vocabulary_
        return sum(1 for t in toks if t in vocab) / len(toks)


def _cv_proba(texts, labels, C, seed=0, folds=5):
    """Out-of-fold probabilities on the training set only (the test set is never touched here)."""
    skf = StratifiedKFold(n_splits=folds, shuffle=True, random_state=seed)
    out = np.zeros((len(texts), len(LABELS)))
    texts, labels = np.array(texts, dtype=object), np.array(labels)
    for tr, te in skf.split(texts, labels):
        m = Model(C).fit(list(texts[tr]), list(labels[tr]))
        p = m.proba(list(texts[te]))
        for j, c in enumerate(m.classes_):
            out[te, LABELS.index(c)] = p[:, j]
    return out


def select_hyperparameters(texts, labels):
    """Pick C by 5-fold cross-validated macro-F1 and the confidence threshold by out-of-fold accuracy / coverage,
    all on the training data."""
    best = None
    for C in C_GRID:
        p = _cv_proba(texts, labels, C)
        pred = [LABELS[i] for i in p.argmax(1)]
        f1 = f1_score(labels, pred, average="macro")
        if best is None or f1 > best[0] + 1e-9:
            best = (f1, C, p)
    f1, C, p = best
    conf, pred = p.max(1), np.array([LABELS[i] for i in p.argmax(1)])
    truth = np.array(labels)
    chosen, rows = None, []
    for t in np.arange(0.30, 0.91, 0.05):
        acc_mask = conf >= t
        cov = float(acc_mask.mean())
        acc = float((pred[acc_mask] == truth[acc_mask]).mean()) if acc_mask.any() else 0.0
        rows.append({"threshold": round(float(t), 2), "coverage": round(cov, 3), "accuracy_on_accepted": round(acc, 3)})
        if chosen is None and acc >= TARGET_ACCURACY and cov >= MIN_COVERAGE:
            chosen = round(float(t), 2)
    if chosen is None:   # target not reachable: fall back to the most accurate threshold that still keeps the coverage floor
        ok = [r for r in rows if r["coverage"] >= MIN_COVERAGE] or rows
        chosen = max(ok, key=lambda r: (r["accuracy_on_accepted"], -r["threshold"]))["threshold"]
    return {"C": C, "threshold": chosen, "cv_macro_f1": round(float(f1), 4), "cv_threshold_table": rows,
            "cv_accuracy": round(float((pred == truth).mean()), 4)}


_lock = threading.Lock()
_state = {}


def get_model():
    """Train (once per process) and return (model, settings)."""
    if "m" not in _state:
        with _lock:
            if "m" not in _state:
                texts, labels = load_train()
                hp = select_hyperparameters(texts, labels)
                override = os.getenv("COMPLAINT_NLP_THRESHOLD")   # deployment choice: higher = more complaints go to a person, fewer wrong labels
                if override:
                    hp["threshold"] = float(override); hp["threshold_overridden"] = True
                model = Model(hp["C"]).fit(texts, labels)
                _state["m"], _state["hp"] = model, hp
    return _state["m"], _state["hp"]


def reset():
    _state.clear()


def model_info():
    m, hp = get_model()
    n = len(load_train()[0])
    return {"version": MODEL_VERSION, "algorithm": "TF-IDF (word 1-2 grams + char 2-5 grams) + logistic regression", "train_examples": n,
            "classes": LABELS, "C": hp["C"], "threshold": hp["threshold"]}


# ----------------------------------------------------------------------------- public API
def classify(text: str) -> dict:
    """Classify one complaint. The result always says how sure the model is and why it may have declined.

    status: confident | uncertain | unsupported_language | empty
    category: one of LABELS when status == "confident", otherwise None. "other" means the model is confident the text
              is not one of the five road problems.
    """
    base = {"model": MODEL_VERSION, "text_length": len(text or "")}
    clean = (text or "").strip()
    if len(re.findall(r"[A-Za-z\u0080-ɏ]", clean)) < 2 and script_check(clean)[1] == 0:
        return {**base, "status": "empty", "category": None, "confidence": 0.0, "reason": "No text to classify.", "scores": {}, "alternatives": []}
    outside, letters = script_check(clean)
    if letters and outside > 0.3:
        return {**base, "status": "unsupported_language", "category": None, "confidence": 0.0, "scores": {}, "alternatives": [],
                "reason": "This complaint is mostly in a non-Latin script. The classifier was trained on English (with a few romanised Kannada words) and cannot judge it. Please choose a category."}
    model, hp = get_model()
    p = model.proba([clean])[0]
    scores = {c: round(float(p[i]), 4) for i, c in enumerate(model.classes_)}
    order = sorted(scores, key=scores.get, reverse=True)
    top, conf = order[0], scores[order[0]]
    known = model.known_word_share(clean)
    alts = [{"category": c, "label": LABEL_NAMES[c], "score": scores[c]} for c in order[:3]]
    out = {**base, "scores": scores, "alternatives": alts, "confidence": conf, "threshold": hp["threshold"], "known_word_share": round(known, 2)}
    if known == 0.0:
        return {**out, "status": "uncertain", "category": None, "suggested": top,
                "reason": "None of the words were seen in the training examples, so the model has no basis for a decision."}
    if conf < hp["threshold"]:
        return {**out, "status": "uncertain", "category": None, "suggested": top,
                "reason": f"Confidence {conf:.0%} is below the {hp['threshold']:.0%} needed to assign a category automatically."}
    return {**out, "status": "confident", "category": top, "label": LABEL_NAMES[top],
            "reason": f"The wording is closest to '{LABEL_NAMES[top]}' complaints in the training examples."}
