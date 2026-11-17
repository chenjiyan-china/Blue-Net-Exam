#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""在「平台内」样本上评估规则与分类器"""
import csv
import os

import numpy as np

WS = r"C:\Users\13336\Documents\deepseek-harness\default-workspace"
CSV = os.path.join(WS, "car", "data", "features2.csv")
FEATS = ["asp", "fill", "bulge", "taper", "ell", "edge"]


def load(only_platform=True):
    rows = []
    with open(CSV, encoding="utf-8") as fh:
        for r in csv.DictReader(fh):
            if only_platform and r["in_plat"] != "1":
                continue
            d = {k: float(r[k]) for k in FEATS}
            d["label"] = 1 if r["label"] == "ball" else 0
            d["color"] = r["color"]
            d["file"] = r["file"]
            rows.append(d)
    return rows


def stats(rows):
    print("\n=== 特征分布（平台内样本）===")
    print("%-7s %-20s %-20s" % ("特征", "球 p10/中位/p90", "圆台 p10/中位/p90"))
    for k in FEATS:
        b = np.array([r[k] for r in rows if r["label"] == 1])
        c = np.array([r[k] for r in rows if r["label"] == 0])
        print("%-7s %5.2f %5.2f %5.2f    %5.2f %5.2f %5.2f"
              % (k, np.percentile(b, 10), np.median(b), np.percentile(b, 90),
                 np.percentile(c, 10), np.median(c), np.percentile(c, 90)))


def rule_old(r):
    return sum([r["bulge"] >= 1.12, r["fill"] >= 0.70, r["asp"] >= 0.95]) >= 2


def rule_ell(r):
    return sum([r["bulge"] >= 1.12, r["fill"] >= 0.70,
                r["asp"] >= 0.95, r["ell"] >= 0.93]) >= 3


def acc(rows, fn):
    nb = sum(1 for r in rows if r["label"] == 1)
    nc = len(rows) - nb
    tp = sum(1 for r in rows if r["label"] == 1 and fn(r))
    tn = sum(1 for r in rows if r["label"] == 0 and not fn(r))
    return tp, nb, tn, nc, (tp + tn) / len(rows)


def lr_cv(rows, k=5, iters=4000, lr=0.5):
    X = np.array([[r[f] for f in FEATS] for r in rows])
    y = np.array([r["label"] for r in rows])
    mu, sd = X.mean(0), X.std(0) + 1e-9
    Xs = np.hstack([(X - mu) / sd, np.ones((len(X), 1))])
    idx = np.random.RandomState(0).permutation(len(Xs))
    folds = np.array_split(idx, k)
    correct = 0
    w = np.zeros(Xs.shape[1])
    for i in range(k):
        te = folds[i]
        tr = np.concatenate([folds[j] for j in range(k) if j != i])
        w = np.zeros(Xs.shape[1])
        for _ in range(iters):
            p = 1 / (1 + np.exp(-Xs[tr] @ w))
            w -= lr * (Xs[tr].T @ (p - y[tr])) / len(tr)
        correct += (((1 / (1 + np.exp(-Xs[te] @ w))) >= 0.5) == y[te]).sum()
    return correct / len(Xs), w, mu, sd


def main():
    rows = load(True)
    nb = sum(r["label"] for r in rows)
    print("平台内样本 %d（球 %d / 圆台 %d）" % (len(rows), nb, len(rows) - nb))
    stats(rows)

    print("\n=== 规则对比 ===")
    for name, fn in (("旧规则 bulge+fill+asp>=2", rule_old),
                     ("加 ell>=0.93 需3票", rule_ell)):
        tp, nb2, tn, nc, a = acc(rows, fn)
        print("%-26s 球 %2d/%2d (%5.1f%%)  圆台 %2d/%2d (%5.1f%%)  总 %.1f%%"
              % (name, tp, nb2, 100 * tp / nb2, tn, nc, 100 * tn / nc, 100 * a))

    a, w, mu, sd = lr_cv(rows)
    print("\n逻辑回归 5 折 CV: %.1f%%" % (100 * a))
    print("权重:", "  ".join("%s=%+.2f" % (f, wi) for f, wi in zip(FEATS, w[:6])))


if __name__ == "__main__":
    main()
