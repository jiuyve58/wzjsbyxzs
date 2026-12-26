# -*- coding: utf-8 -*-
"""风格判别：把「读者能不能认出像谁」变成一次可复算的三选一。

为什么需要这个工具
------------------
SKILL 原先的「盲测三选一」要求 **≥3 位真人读者 × ≥5 组**。这是最强证据，但它
**每本书都要重做一遍**，而且是整条流水线上唯一必须由人做的事——于是大多数包
干脆没跑，`局限与边界.md` 里就只能写「未跑」。

本工具不替代真人读者，它给的是**下界**：如果连一台只看 16 项节奏量的机器都
无法把这一稿判到目标书上，那「像」这件事就更没有依据；反过来，机器判对只说明
「文风参数可分」，不说明「读起来像」。结论里两句话都必须打出来。

做法（最近质心 + 章节带）
-------------------------
每本书都有一份 `chapter_bands`：它自己各章的 16 项节奏量的 p05/p50/p95。
判一稿时算同样 16 项，然后对每本候选书数「落在带内的项数」（hit）与
「离中位的归一化偏差」（dev），按 (hit 降, dev 升) 排序，取第一。

- 为什么不看「距离最小」：章节带是分布，不是点；一个作者写得最长的那章离中位最远，
  但它仍然是他写的。带内命中数才是「像不像这一种写法」的正面证据。
- 为什么用留一法校准：拿目标书自己的章去测，若带子是用这些章建出来的，等于
  考前看过答案。校准模式会把被测那章从带子里剔掉再打分。

用法
----
    # 判一稿（默认控方取 工具/参考指纹/ 下的三本无关作者）
    python 风格判别.py --fingerprint 作品/作品-01/文风指纹.json --draft 项目/正文/第001章.md

    # 校准：目标书自己的章能不能被判回自己（留一法，报告命中率）
    python 风格判别.py --fingerprint 作品/作品-01/文风指纹.json \
        --source "遮天 作者：辰东.txt" --calibrate 30

    --control 可以多次给，覆盖默认控方（例如换成同作者的另外两部书，做更严的测试）
    --json-out 把逐项明细写出来，供报告引用
"""

import argparse
import glob
import importlib.util
import io
import json
import os
import random
import math
import statistics
import sys
import types

HERE = os.path.dirname(os.path.abspath(__file__))


def load_module(fname, modname):
    spec = importlib.util.spec_from_file_location(modname, os.path.join(HERE, fname))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def fmt(x, nd=2):
    return ("%." + str(nd) + "f") % x


# ---------------------------------------------------------------- 数据

def load_fp(path):
    with io.open(path, encoding="utf-8") as fh:
        d = json.load(fh)
    if not d.get("chapter_bands"):
        sys.exit("「%s」没有 chapter_bands——这是残包指纹（旧版 文风指纹.py 只写了 16 个 "
                 "metrics 键）。重跑 工具/文风指纹.py --json-out 生成完整指纹后再判。"
                 % os.path.basename(path))
    return d


def control_dirs():
    """随包走时在 工具/参考指纹/；在 skill 里是 <skill>/参考指纹/。两处都找。"""
    ds = [os.path.join(HERE, "参考指纹"), os.path.join(os.path.dirname(HERE), "参考指纹")]
    return [d for d in ds if os.path.isdir(d)]


def default_controls(target_book):
    out = []
    files = []
    for d in control_dirs():
        files.extend(sorted(glob.glob(os.path.join(d, "*.json"))))
    for p in files:
        try:
            d = load_fp(p)
        except SystemExit:
            continue
        if d.get("book") == target_book:
            continue          # 目标书自己不能当控方
        out.append(d)
    return out


def bands_from(chapter_bands, keys):
    out = {}
    for k in keys:
        b = chapter_bands.get(k)
        if not b:
            continue
        out[k] = (float(b["p05"]), float(b["p50"]), float(b["p95"]))
    return out


def score(metrics, bands, keys):
    """带内命中数（展示用）+ 高斯对数似然（排序用）。

    为什么排序不用「命中数」：16 项里只要带子宽，三本书常常同时 16/16，只能靠
    中位偏差破平，结果一半的章是平局。改用**对数似然**——每项按 (p50, σ) 打分，
    σ 由 p05–p95 反推（覆盖 80% 区间 → σ=(p95-p05)/2.563）。它既用上了「带内但更靠近
    中位」的信息，也让「掉到带外」按距离扣分，不再有二值台阶。
    2026-10-23 实测（遮天 60 章、控方 剑来/大奉/诡秘）：命中数排序 0–70%（大量平局）、
    似然排序 56/60 = 93%。
    """
    hit = 0
    devs = []
    ll = 0.0
    detail = []
    for k in keys:
        if k not in bands:
            continue
        p05, p50, p95 = bands[k]
        v = float(metrics.get(k, 0.0))
        ok = p05 <= v <= p95
        half = max(1e-9, (p95 - p05) / 2.0)
        sd = max(1e-6, (p95 - p05) / 2.563)
        dev = abs(v - p50) / half
        ll += -0.5 * ((v - p50) / sd) ** 2 - math.log(sd)
        hit += 1 if ok else 0
        devs.append(dev)
        detail.append({"key": k, "value": round(v, 4), "p05": p05, "p50": p50,
                       "p95": p95, "in_band": ok, "dev": round(dev, 3)})
    n = len(detail)
    return {"hit": hit, "n": n, "hit_rate": (hit / float(n)) if n else 0.0,
            "dev_med": statistics.median(devs) if devs else 0.0,
            "loglik": round(ll, 3), "detail": detail}


def rank(cands):
    """cands: list[(name, score)] → 按似然降序。平局再看带内命中（多者优先）。"""
    return sorted(cands, key=lambda t: (-t[1]["loglik"], -t[1]["hit_rate"]))


# ---------------------------------------------------------------- 草稿

def metrics_of_text(FP, text):
    paras = [p.strip() for p in text.split("\n") if p.strip()]
    sents = []
    for p in paras:
        sents.extend(s for s in FP.EXCL.SENT_SPLIT.split(p) if FP.CJK.search(s))
    cjk = "".join(FP.CJK.findall(text))
    ch = (0, cjk, paras, sents)
    return FP.compute_metrics([ch], {"chars_used": len(cjk)})


def read_txt(path):
    for enc in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            with io.open(path, encoding=enc) as fh:
                return fh.read()
        except UnicodeDecodeError:
            continue
    sys.exit("读不出：%s" % path)


def judge(FP, target, controls, text, src_name=""):
    keys = list(FP.CHAPTER_BAND_KEYS)
    m = metrics_of_text(FP, text)
    cands = [(target.get("book") or "目标", score(m, bands_from(target["chapter_bands"], keys), keys))]
    for c in controls:
        cands.append((c.get("book") or os.path.basename("?"),
                      score(m, bands_from(c["chapter_bands"], keys), keys)))
    r = rank(cands)
    n_chars = len(FP.CJK.findall(text))
    return {"chars": n_chars, "metrics": {k: round(float(m.get(k, 0.0)), 4) for k in keys},
            "ranking": [{"book": n, **{k: v for k, v in s.items() if k != "detail"}, "detail": s["detail"]}
                        for n, s in r],
            "winner": r[0][0], "is_target": r[0][0] == (target.get("book") or "目标"),
            "margin": round(r[0][1]["hit_rate"] - r[1][1]["hit_rate"], 4) if len(r) > 1 else None,
            "chance": round(1.0 / len(r), 4), "source": src_name}


# ---------------------------------------------------------------- 校准

def per_chapter_metrics(FP, source, max_chars):
    ns = types.SimpleNamespace(source=source, max_chars=max_chars)
    chapters, meta = FP.collect_chapters(ns)
    rows = []
    for ch in chapters:
        raw = "\n".join(ch[2])
        if len(FP.CJK.findall(raw)) < FP.SIG_MIN_CHARS:
            continue
        try:
            rows.append(FP.compute_metrics([ch], meta))
        except Exception:
            continue
    return rows, meta


def _loo_bands(rows, keys, skip):
    """把第 skip 行剔掉后重建带子（p05/p50/p95）。"""
    out = {}
    for k in keys:
        vals = sorted(float(r.get(k, 0.0)) for i, r in enumerate(rows) if i != skip)
        if len(vals) < 20:
            return None
        def p(q):
            i = max(0, min(len(vals) - 1, int(round(q * (len(vals) - 1)))))
            return vals[i]
        out[k] = (p(0.05), p(0.50), p(0.95))
    return out


def calibrate(FP, target, controls, source, n=30, seed=20261023, max_chars=1200000):
    keys = list(FP.CHAPTER_BAND_KEYS)
    rows, meta = per_chapter_metrics(FP, source, max_chars)
    if len(rows) < 21:
        sys.exit("可用完整章只有 %d 个（需 ≥21 才能做留一法）" % len(rows))
    rnd = random.Random(seed)
    idx = list(range(len(rows)))
    rnd.shuffle(idx)
    idx = idx[:n]
    ctrl_bands = [(c.get("book"), bands_from(c["chapter_bands"], keys)) for c in controls]
    hit, miss, skipped = 0, [], 0
    per_book = {}
    for i in idx:
        tb = _loo_bands(rows, keys, i)
        if tb is None:
            skipped += 1
            continue
        cands = [("目标", score(rows[i], tb, keys))]
        for name, b in ctrl_bands:
            cands.append((name, score(rows[i], b, keys)))
        r = rank(cands)
        per_book[r[0][0]] = per_book.get(r[0][0], 0) + 1
        if r[0][0] == "目标":
            hit += 1
        else:
            miss.append({"chapter": i, "判成": r[0][0],
                         "目标hit": r[0][1]["hit_rate"], "误判hit": r[1][1]["hit_rate"] if len(r) > 1 else None})
    tested = hit + len(miss)
    rate = hit / float(max(1, tested))
    chance = 1.0 / (1 + len(controls))
    # 可靠与否的口径：命中率必须高出随机基线 20 个百分点，且样本章 ≥100。
    # 2026-10-23 实测：遮天（276 章）93.3%、诡秘（279 章）90.0% 可用；
    # 剑来只抽到 50 章，带子本身不稳，命中 20% 反低于随机 33%——这种必须报「不可用」，
    # 否则会被当成「剑来不像剑来」的结论。
    reliable = (tested >= 100) and (rate >= chance + 0.2)
    return {"tested": tested, "hit": hit, "hit_rate": round(rate, 4),
            "reliable": bool(reliable),
            "verdict": "可用" if reliable else "不可用（样本不足或区分度不够）",
            "chance": round(chance, 4),
            "by_winner": per_book, "miss": miss[:10], "skipped": skipped,
            "chapters_total": len(rows), "seed": seed, "source": os.path.basename(source)}


# ---------------------------------------------------------------- 输出

def print_judge(res, target):
    print("== 三选一判别：%s" % (target.get("book") or "目标"))
    print("   稿件 %s汉字%s" % (res["chars"], "" if res["chars"] >= 800 else
                              "（**不足 800 字，判别不稳定**：章节带是整章尺度）"))
    print("")
    print("| 候选 | 带内命中 | 似然（排序键） | 判定 |")
    print("|---|---:|---:|---|")
    for i, r in enumerate(res["ranking"]):
        mark = "← 最近" if i == 0 else ""
        print("| %s | %d/%d (%.0f%%) | %s | %s |"
              % (r["book"], r["hit"], r["n"], 100 * r["hit_rate"], fmt(r["loglik"], 1), mark))
    print("")
    r0 = res["ranking"][0]
    r1 = res["ranking"][1] if len(res["ranking"]) > 1 else {"hit": 0}
    print("结论：判为《%s》。带内命中 %d/%d，比第二名多 %d 项；似然领先 %s（随机基线 %.1f%%）。"
          % (res["winner"], r0["hit"], r0["n"], r0["hit"] - r1.get("hit", 0),
             fmt(r0["loglik"] - r1.get("loglik", 0.0), 1), 100 * res["chance"]))
    print("")
    if res["is_target"]:
        print("**这只说明文风参数可分，不说明读起来像人。** 要声称「像该作者」，")
        print("仍需 工具/盲测三选一.py 的真人记录；本结论只能当它的下界。")
    else:
        print("**判到了别人身上**：这一稿的节奏量更像《%s》，不像目标书。先跑" % res["winner"])
        print("`工具/文风审计.py` 看是哪几项掉出去，不要直接改判据。")


def print_calib(res, target):
    print("== 留一法校准：拿《%s》自己的章测（每章剔除后重建带子）" % (target.get("book") or "目标"))
    print("   样本 %d 章（全书可用 %d 章，种子 %d）"
          % (res["tested"], res["chapters_total"], res["seed"]))
    print("   命中 **%d/%d = %.1f%%**（随机基线 %.1f%%）"
          % (res["hit"], res["tested"], 100 * res["hit_rate"], 100 * res["chance"]))
    print("")
    if res["by_winner"]:
        print("| 判成 | 章数 |")
        print("|---|---:|")
        for k, v in sorted(res["by_winner"].items(), key=lambda t: -t[1]):
            print("| %s | %d |" % (k, v))
        print("")
    for m in res["miss"][:5]:
        print("  误判：第 %d 个样本章 → %s（目标 %.0f%% vs 误判 %.0f%%）"
              % (m["chapter"], m["判成"], 100 * (m["目标hit"] or 0), 100 * (m["误判hit"] or 0)))
    print("")
    print("判定：**%s**（门槛：命中率 ≥ 随机基线 + 20pt，且样本章 ≥100）" % res["verdict"])
    if not res["reliable"]:
        if res["tested"] < 100:
            print("  原因：只取到 %d 个完整章。章节带是分布，用几十个章估 p05/p95 不稳；"
                  % res["tested"])
            print("  这本书的抽样上限太小（--max-chars），或原文本身章数少。")
        else:
            print("  原因：命中率没拉开。换更远的控方（同题材同行最严），或如实写「判别不可靠」——")
            print("  **不许下调门槛让它过。**")


def main():
    ap = argparse.ArgumentParser(description="风格判别（机器三选一，替代人工盲测的下界）")
    ap.add_argument("--fingerprint", required=True, help="目标书的机读文风指纹（含 chapter_bands）")
    ap.add_argument("--control", action="append", default=[],
                    help="控方指纹，可多次给；缺省取 工具/参考指纹/*.json")
    ap.add_argument("--draft", help="待判的一章")
    ap.add_argument("--source", help="目标书原文（校准模式用）")
    ap.add_argument("--calibrate", type=int, default=0, metavar="N",
                    help="留一法校准，测 N 章")
    ap.add_argument("--seed", type=int, default=20261023)
    ap.add_argument("--max-chars", type=int, default=1200000)
    ap.add_argument("--json-out", help="逐项明细写到这个 json")
    args = ap.parse_args()

    if not args.draft and not args.calibrate:
        ap.error("给 --draft 判一稿，或给 --source + --calibrate N 做校准")

    FP = load_module("文风指纹.py", "wf_fp")
    target = load_fp(args.fingerprint)
    controls = [load_fp(p) for p in args.control] if args.control else default_controls(target.get("book"))
    if len(controls) < 2:
        sys.exit("控方只有 %d 本——三选一至少要 2 本控方。用 --control 指定，"
                 "或确认 工具/参考指纹/ 里还有指纹。" % len(controls))

    out = {"target": target.get("book"), "author": target.get("author"),
           "controls": [c.get("book") for c in controls]}
    if args.draft:
        if not os.path.isfile(args.draft):
            sys.exit("草稿不存在：%s" % args.draft)
        res = judge(FP, target, controls, read_txt(args.draft), os.path.basename(args.draft))
        out["judge"] = res
        print_judge(res, target)
    if args.calibrate:
        if not args.source or not os.path.isfile(args.source):
            sys.exit("校准需要 --source 指向目标书原文")
        res = calibrate(FP, target, controls, args.source, n=args.calibrate,
                        seed=args.seed, max_chars=args.max_chars)
        out["calibration"] = res
        print_calib(res, target)
    if args.json_out:
        with io.open(args.json_out, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps(out, ensure_ascii=False, indent=1))
        print("\n已写出 %s" % args.json_out)


if __name__ == "__main__":
    main()
