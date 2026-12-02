"""Honest evaluation of the complaint classifier.

The model is fitted on data/complaints_nlp/train.json only. Every number below that describes accuracy is measured on
data/complaints_nlp/test.json, which the model and its settings (C, confidence threshold) never saw. The C and the
threshold are chosen by cross-validation inside the training set.

What this does and does not show is in CAVEAT and LIMITS; read them before quoting a number.
"""
import re
import numpy as np
from sklearn.metrics import f1_score
from . import complaint_nlp as nlp

CAVEAT = ("Both the training examples and the test examples were written by the project developers (with an AI assistant), not collected from real "
          "citizens. The test examples were written separately from the training ones with different wording, typos and mixed complaints, and the "
          "script checks that none are copies. Even so, real complaints will be messier. Treat these scores as a sanity check that the method works, "
          "not as the accuracy you will get in the field.")
LIMITS = [
    "English only. Romanised Kannada appears in a handful of examples (for example 'gadde' for pothole); this is far too little to claim it works for Kannada or Hindi.",
    "Text in Kannada, Hindi or other scripts is refused rather than guessed.",
    "A complaint that describes two problems gets one label (the main one). The model is not a multi-label classifier.",
    "The test set has about 24 examples per road category and 41 'other'. With so few, one example moves a class score by about 4 points; the confidence interval shows the spread.",
    "'Other' is a catch-all. Footpaths, streetlights, garbage, signage and parking are all inside it, so it was not tested for fine distinctions inside that group.",
    "The model uses text only. A photo of a pothole with the description 'see photo' cannot be classified.",
    "Low-confidence complaints are not classified at all; they go to a person. Accuracy figures for the accepted ones do not apply to the rest.",
]

KEYWORD_RULES = [   # first match wins; a hand-written baseline a person might write in ten minutes
    ("pothole", r"pot ?hole|gadde|gadda|\bpit\b|\bcrater|\bhole\b"),
    ("waterlogg", r"water ?logg|flood|drain|sewage|sewer|stagnant|submerged|overflow|puddle"),
    ("road_blockage", r"block|fallen|fell |collapsed|overturned|broke ?n? ?down|debris"),
    ("construction_roadwork", r"construct|roadwork|road work|dug|digging|trench|excavat|pipeline|barricade|metro work|asphalt|resurfac|widening"),
    ("damaged_road", r"damag|crack|broken|uneven|peel|worn|crumbl|rough|bad (road|condition)|eroded"),
]


def keyword_baseline(text):
    t = text.lower()
    for lab, rx in KEYWORD_RULES:
        if re.search(rx, t):
            return "waterlogging" if lab == "waterlogg" else lab
    return "other"


def prf(truth, pred, label):
    tp = sum(1 for t, p in zip(truth, pred) if t == label and p == label)
    fp = sum(1 for t, p in zip(truth, pred) if t != label and p == label)
    fn = sum(1 for t, p in zip(truth, pred) if t == label and p != label)
    pr = tp / (tp + fp) if tp + fp else None
    rc = tp / (tp + fn) if tp + fn else None
    f1 = 2 * pr * rc / (pr + rc) if pr and rc else (0.0 if pr is not None and rc is not None else None)
    return {"precision": pr, "recall": rc, "f1": f1, "support": tp + fn}


def bootstrap_ci(correct, n=2000, seed=0):
    rng = np.random.default_rng(seed)
    c = np.array(correct, dtype=float)
    means = [c[rng.integers(0, len(c), len(c))].mean() for _ in range(n)]
    return [float(np.percentile(means, 2.5)), float(np.percentile(means, 97.5))]


def leakage(train_texts, test_texts):
    """Exact (after normalisation) overlaps and the closest train/test pair by cosine similarity."""
    from sklearn.feature_extraction.text import TfidfVectorizer
    ntr = [nlp.normalise(t) for t in train_texts]; nte = [nlp.normalise(t) for t in test_texts]
    exact = sorted(set(ntr) & set(nte))
    v = TfidfVectorizer(analyzer="word", ngram_range=(1, 2)).fit(ntr + nte)
    sim = (v.transform(nte) @ v.transform(ntr).T).toarray()
    best = sim.max(1)
    near = [(test_texts[i], float(best[i])) for i in np.where(best >= 0.8)[0]]
    return {"exact_duplicates": len(exact), "near_duplicates_cosine_0_8": len(near), "max_similarity": round(float(best.max()), 3),
            "median_similarity": round(float(np.median(best)), 3), "near_examples": [t for t, _ in near[:5]]}


def evaluate():
    tr_x, tr_y = nlp.load_train()
    te_x, te_y, tags = nlp.load_test()
    model, hp = nlp.get_model()
    thr = hp["threshold"]
    proba = model.proba(te_x)
    classes = list(model.classes_)
    pred = [classes[i] for i in proba.argmax(1)]
    conf = proba.max(1)
    correct = [p == t for p, t in zip(pred, te_y)]
    acc = float(np.mean(correct))
    per = {lab: prf(te_y, pred, lab) for lab in nlp.LABELS}
    macro = float(f1_score(te_y, pred, average="macro", labels=nlp.LABELS))
    cm = [[sum(1 for t, p in zip(te_y, pred) if t == a and p == b) for b in nlp.LABELS] for a in nlp.LABELS]

    # what the live system does: abstain below the threshold (and refuse unsupported scripts)
    live = [nlp.classify(t) for t in te_x]
    accepted = [r["status"] == "confident" for r in live]
    n_acc = sum(accepted)
    acc_ok = [r["category"] == t for r, t, a in zip(live, te_y, accepted) if a]
    sweep = []
    for t in (0.3, 0.35, 0.4, 0.45, 0.5, 0.6):
        m = conf >= t
        sweep.append({"threshold": t, "coverage": float(m.mean()), "accuracy_on_accepted": float(np.mean([c for c, k in zip(correct, m) if k])) if m.any() else None})

    by_tag = {}
    for tg in sorted({x for s in tags for x in s}):
        idx = [i for i, s in enumerate(tags) if tg in s]
        by_tag[tg] = {"n": len(idx), "accuracy": float(np.mean([correct[i] for i in idx]))}
    plain = [i for i, s in enumerate(tags) if not s]
    by_tag["no_tag (plain complaints)"] = {"n": len(plain), "accuracy": float(np.mean([correct[i] for i in plain]))}

    maj = max(set(tr_y), key=tr_y.count)
    kw = [keyword_baseline(t) for t in te_x]
    wrong = [{"text": te_x[i], "truth": te_y[i], "predicted": pred[i], "confidence": round(float(conf[i]), 2)} for i in range(len(te_x)) if not correct[i]]

    # sanity probes: things the model must refuse or must not be confident about
    probes = {}
    for name, txt in {"empty": "", "kannada_script": "ರಸ್ತೆಯಲ್ಲಿ ದೊಡ್ಡ ಗುಂಡಿ ಇದೆ", "hindi_script": "सड़क पर बड़ा गड्ढा है", "gibberish": "zxqv lorem kkkk", "digits_only": "12345"}.items():
        r = nlp.classify(txt)
        probes[name] = {"status": r["status"], "category": r["category"]}

    return {
        "model": nlp.model_info(),
        "caveat": CAVEAT, "limitations": LIMITS,
        "data": {"train": len(tr_x), "test": len(te_x), "train_per_class": {l: tr_y.count(l) for l in nlp.LABELS}, "test_per_class": {l: te_y.count(l) for l in nlp.LABELS},
                 "authorship": "written by the developers; not real citizen text"},
        "leakage": leakage(tr_x, te_x),
        "cross_validation_on_train": {"macro_f1": hp["cv_macro_f1"], "accuracy": hp["cv_accuracy"], "folds": 5, "threshold_table": hp["cv_threshold_table"]},
        "test": {"accuracy": acc, "accuracy_ci95": bootstrap_ci(correct), "macro_f1": macro, "per_class": per,
                 "labels": nlp.LABELS, "confusion_matrix": cm},
        "live_behaviour": {"threshold": thr, "accepted": n_acc, "total": len(te_x), "coverage": n_acc / len(te_x),
                           "accuracy_on_accepted": float(np.mean(acc_ok)) if acc_ok else None,
                           "sent_to_a_person": len(te_x) - n_acc,
                           "accuracy_all_if_uncertain_counted_wrong": float(np.mean([(r["category"] == t) for r, t in zip(live, te_y)]))},
        "threshold_sweep_on_test": sweep,
        "by_tag": by_tag,
        "baselines": {"majority_class": {"label": maj, "accuracy": float(np.mean([t == maj for t in te_y]))},
                      "keyword_rules": {"accuracy": float(np.mean([a == b for a, b in zip(kw, te_y)])), "macro_f1": float(f1_score(te_y, kw, average="macro", labels=nlp.LABELS))}},
        "refusal_probes": probes,
        "misclassified": wrong,
    }


def field_feedback(db):
    """What the classifier did on reports stored in this database, compared with what citizens and staff chose.
    Seeded demo reports are counted separately: they were written by the developers, not citizens."""
    from . import models as m
    rows = db.query(m.Report).filter(m.Report.ai_status.isnot(None)).all()
    def block(rs):
        conf = [r for r in rs if r.ai_status == "confident"]
        cit = [r for r in conf if r.category_source == "citizen"]
        staff = [r for r in conf if r.category_source == "staff"]
        return {"reports_with_text": len(rs), "model_confident": len(conf), "sent_to_a_person": sum(1 for r in rs if r.category_source == "needs_review"),
                "sorted_by_model": sum(1 for r in rs if r.category_source == "ai_auto"),
                "citizen_choice_vs_model": {"n": len(cit), "agree": sum(1 for r in cit if r.ai_category == r.category)},
                "staff_choice_vs_model": {"n": len(staff), "agree": sum(1 for r in staff if r.ai_category == r.category)}}
    return {"real": block([r for r in rows if not r.is_demo]), "demo": block([r for r in rows if r.is_demo]),
            "note": "Agreement with staff corrections is the closest thing to a field accuracy figure, but staff only see reports that were flagged or that they chose to open, so it is biased towards hard cases."}


if __name__ == "__main__":
    import json
    print(json.dumps(evaluate(), indent=1, default=str))
