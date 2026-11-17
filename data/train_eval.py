#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""分析特征可分性 + 训练小型分类器（纯 numpy，无 sklearn）

用法: python train_eval.py
"""
import csv
import os

import numpy as np

WS = r"C:\Users\13336\Documents\deepseek-harness\default-workspace"
CSV = os.path.join(WS, "car", "data", "features.csv")
FEATS = ["asp", "fill", "bulge", "taper", "ell", "edge"]


def load():
    rows = []
    with open(CSV, encoding="utf-8") as fh:
        for r in csv.DictReader(fh):
            try:
                d = {k: float(r[k]) for k in FEATS}
            except ValueError:
                continue
            d["label"] = 1 if r["label"] == "ball" else 0
            d["color"] = r["color"]
            d["file"] = r["file"]
            rows.append(d)
    return rows


def stats(rows):
    print("\n=== 特征分布 (ball=1 / frustum=0) ===")
    print("%-7s %-22s %-22s" % ("特征", "球 (p10/中位/p90)", "圆台 (p10/中位/p90)"))
    for k in FEATS:
        b = np.array([r[k] for r in rows if r["label"] == 1])
        c = np.array([r[k] for r in rows if r["label"] == 0])
        print("%-7s %6.2f %6.2f %6.2f     %6.2f %6.2f %6.2f"
              % (k, np.percentile(b, 10), np.median(b), np.percentile(b, 90),
                 np.percentile(c, 10), np.median(c), np.percentile(c, 90)))


def rule_old(r):
    return sum([r["bulge"] >= 1.12, r["fill"] >= 0.70, r["asp"] >= 0.95]) >= 2


def rule_new(r):
    return sum([r["bulge"] >= 1.12, r["fill"] >= 0.70,
                r["asp"] >= 0.95, r["ell"] >= 0.93]) >= 3


def accuracy(rows, fn):
    tp = sum(1 for r in rows if r["label"] == 1 and fn(r))
    tn = sum(1 for r in rows if r["label"] == 0 and not fn(r))
    return tp, tn, (tp + tn) / len(rows)


def logistic_cv(rows, k=5, iters=3000, lr=0.5):
    X = np.array([[r[f] for f in FEATS] for r in rows])
    y = np.array([r["label"] for r in rows])

    mu, sd = X.mean(0), X.std(0) + 1e-9
    Xs = (X - mu) / sd
    Xs = np.hstack([Xs, np.ones((len(Xs), 1))])

    idx = np.random.RandomState(42).permutation(len(Xs))
    folds = np.array_split(idx, k)
    correct = 0
    for i in range(k):
        te = folds[i]
        tr = np.concatenate([folds[j] for j in range(k) if j != i])
        w = np.zeros(Xs.shape[1])
        for _ in range(iters):
            p = 1 / (1 + np.exp(-Xs[tr] @ w))
            w -= lr * (Xs[tr].T @ (p - y[tr])) / len(tr)
        pred = (1 / (1 + np.exp(-Xs[te] @ w))) >= 0.5
        correct += (pred == y[te]).sum()
    return correct / len(Xs), (mu, sd, w)


def main():
    rows = load()
    print("样本: %d (球 %d / 圆台 %d)" %
          (len(rows), sum(r["label"] for r in rows),
           sum(1 - r["label"] for r in rows)))
    stats(rows)

    print("\n=== 规则对比 ===")
    for name, fn in (("旧规则 bulge+fill+asp>=2", rule_old),
                     ("新规则 +ell>=0.93 需3票", rule_new)):
        tp, tn, acc = accuracy(rows, fn)
        print("%-28s 球 %2d%%  圆台 %2d%%  总 %.1f%%" %
              (name, 100 * tp / 49, 100 * tn / 104, 100 * acc))

    print("\n=== 逻辑回归 5 折交叉验证 ===")
    acc, (mu, sd, w) = logistic_cv(rows)
    print("准确率: %.1f%%" % (100 * acc))
    print("权重:")
    for f, wi in zip(FEATS + ["bias"], w):
        print("  %-6s %+.3f" % (f, wi))
    print("\n归一化参数: mu=%s" % np.round(mu, 2).tolist())
    print("            sd=%s" % np.round(sd, 2).tolist())

    # 找误判样本
    print("\n=== 被误判的样本（规则 vs 逻辑回归） ===")
    X = np.hstack([((np.array([[r[f] for f in FEATS] for r in rows]) - mu) / sd),
                   np.ones((len(rows), 1))])
    pred = (1 / (1 + np.exp(-X @ w))) >= 0.5
    for r, p in zip(rows, pred):
        if p != bool(r["label"]):
            print("  %-8s %-6s %s  asp=%.2f fill=%.2f bulge=%.2f ell=%.2f"
                  % ("球" if r["label"] else "圆台", r["color"],
                     r["file"][-17:], r["asp"], r["fill"], r["bulge"], r["ell"]))


if __name__ == "__main__":
    main()
