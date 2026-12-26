# -*- coding: utf-8 -*-
"""把 2026-10-19 新增的语感七项补算进已有的 文风指纹.json。

只补键、不动 must_list / banned_list / skin，确保已清洗过的必现词表不被重算覆盖。
用法：
    python 工具/_补算语感七项.py --source <原文> --json <文风指纹.json>
"""
import argparse
import importlib.util
import io
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
NEW_KEYS = [
    "oral_per_10k", "brack_per_10k", "sim_per_10k", "sim_lit_per_10k",
    "em_per_10k", "quote_para_ratio", "dingzhen_per_10k",
    # 2026-10-22 去 AI 腔三件。老指纹没有这三个键时，审计会对「未运行」报 WARN，
    # 因此凡是 2026-10-22 之前生成的文风指纹，都要跑一次本脚本。
    "fanan_per_10k", "sim_abs_per_10k", "de_stack_per_10k",
    "abs_tail_per_10k", "vague_per_10k",
    "epiphany_per_10k", "coincidence_per_10k",
]


def load_fp_module():
    path = os.path.join(HERE, "文风指纹.py")
    spec = importlib.util.spec_from_file_location("wfzw", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["wfzw"] = mod
    spec.loader.exec_module(mod)
    return mod


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", required=True)
    ap.add_argument("--json", required=True, dest="json_path")
    ap.add_argument("--max-chars", type=int, default=0)
    a = ap.parse_args()

    m = load_fp_module()
    args = argparse.Namespace(source=a.source, max_chars=a.max_chars)
    chapters, meta = m.collect_chapters(args)
    metrics = m.compute_metrics(chapters, meta)
    # 2026-10-22 第四批：签名保护带的带子。逐章算分布，写进指纹的 `sig_bands`。
    # 没有它，审计对七项保护带只报 WARN「缺基准」——不猜、不套外部阈值。
    sig_bands = m.sig_profile(chapters)
    # 节奏量 16 项的章节级带子。没有它，审计退回「全书均值 ±30%」——
    # 那套带子实测把《遮天》自己的 20 个完整章判死 17 个（85%）。
    ch_bands = m.chapter_bands(chapters, meta)

    with io.open(a.json_path, encoding="utf-8") as f:
        fp = json.load(f)
    old = dict(fp["metrics"])

    changed = []
    for k in NEW_KEYS:
        if k not in metrics:
            print("缺少指标：%s" % k)
            continue
        fp["metrics"][k] = round(float(metrics[k]), 6)
        changed.append((k, fp["metrics"][k]))

    # 原有 16 项必须一字不差（NEW_KEYS 之外）—— 本轮只增键、只改 NEW_KEYS 内的口径。
    # 2026-10-22：de_stack 的阈值由「≥4 个的」改为「≥3 个的」，属 NEW_KEYS 内口径变更，
    # 因此这里必须放行 NEW_KEYS，否则每次改判据都会被自己的守恒检查拦住。
    for k, v in old.items():
        if k in NEW_KEYS:
            continue
        if k in fp["metrics"] and fp["metrics"][k] != v:
            raise SystemExit("原有指标 %s 被改动，已中止" % k)

    fp["metrics"]["metrics_stale"] = False
    if sig_bands:
        fp["sig_bands"] = sig_bands
    if ch_bands:
        fp["chapter_bands"] = ch_bands
    with io.open(a.json_path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(fp, f, ensure_ascii=False, indent=2)

    print("已补 %d 项（覆盖 %d 汉字 / %d 章）：" % (len(changed), metrics["chars"], len(chapters)))
    for k, v in changed:
        print("  %-18s %s" % (k, v))
    if sig_bands:
        print("签名保护带（逐章 %d 章）：" % sig_bands.get("_n_chapters", 0))
        for k in m.SIG_KEYS:
            b = sig_bands.get(k)
            if b:
                print("  %-22s p05 %7.2f  p50 %7.2f  max %7.2f" % (k, b["p05"], b["p50"], b["max"]))



if __name__ == "__main__":
    main()
