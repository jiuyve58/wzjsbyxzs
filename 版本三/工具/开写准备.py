#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
开写准备.py —— 写前强制加载原文锚点，并产出一份「锚点加载回执」。

为什么需要它
    原文锚点不是参考资料，是**写之前的语感样本**。但"读了没有"无法自证，
    于是本工具把这件事变成一次可核验的动作：
        运行本工具 → 锚点全文打印到 stdout（直接进上下文）→ 落一份带哈希与时间的回执
    写完之后，`文风审计.py` 会校验回执：
        ① 回执存在；② 锚点文件哈希未变；③ 回执绑定的正是这份草稿；
        ④ 草稿的落盘时间晚于回执的加载时间。
    四项任一不满足，写后闸门直接 FAIL。

用法
    # 看这本书有哪些锚点
    python 工具/开写准备.py --book 作品-01-斗破苍穹 --list

    # 写之前（必做）：加载 1–2 篇
    python 工具/开写准备.py --book 作品-01-斗破苍穹 --scene 05 --draft 草稿-001.md
    python 工具/开写准备.py --book 01 --scene 02 --also 05 --draft 草稿-001.md

    # 写完
    python 工具/文风审计.py --draft 草稿-001.md \
        --fingerprint 作品-01-斗破苍穹/文风指纹.json \
        --anchors 作品-01-斗破苍穹/原文锚点/

    回执默认落在草稿同目录 `开写准备回执.json`，审计脚本会自动找。
"""

import argparse
import glob
import hashlib
import io
import json
import os
import re
import sys
import time
from datetime import datetime, timezone, timedelta

SCHEMA = "anchor-receipt/v1"
RECEIPT_NAME = "开写准备回执.json"
CJK = re.compile(r"[\u4e00-\u9fff]")
# 与 作者Skill组装.py 的 ANCHOR_MIN_CJK / ANCHOR_MAX_CJK 保持一致（2026-10-19 口径）。
# 旧值 400/1200 是更早的「每类 400–1200」口径，改成 2000–4000 后若不同步，
# 开写准备会把合规锚点判成「超出规范」并拒绝生成回执（实测直接卡住）。
MIN_CJK = 2000
MAX_CJK = 4000


def read_text(path):
    raw = io.open(path, "rb").read()
    for enc in ("utf-8-sig", "utf-8", "gb18030", "gbk"):
        try:
            return raw.decode(enc)
        except Exception:
            continue
    return raw.decode("utf-8", errors="replace")


def anchor_body(text):
    """去掉标题行、引用行、代码围栏，留下逐字正文。"""
    keep = []
    for ln in text.split("\n"):
        s = ln.strip()
        if not s:
            continue
        if s.startswith("#") or s.startswith(">") or s.startswith("```"):
            continue
        keep.append(s)
    return "\n".join(keep)


def sha256_of(path):
    h = hashlib.sha256()
    with io.open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def package_root():
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


_LEN_QUOTA_CACHE = []


def _length_quota(root):
    """从 篇幅基准.json 取四量配额，写进回执供落笔时对照。

    没有基准就返回 None（不阻断）——但那样写后 追踪校验 会提示"篇幅未受校验"。
    """
    if _LEN_QUOTA_CACHE:
        return _LEN_QUOTA_CACHE[0]
    quota = None
    try:
        import sys as _sys
        _here = os.path.dirname(os.path.abspath(__file__))
        if _here not in _sys.path:
            _sys.path.insert(0, _here)
        import 篇幅校准 as _LEN
        p = _LEN.find_baseline()
        if p:
            base = _LEN.load_baseline(p)
            quota = {
                "hanzi": [int(base["hanzi"]["p10"]), int(base["hanzi"]["p90"])],
                "paras": [int(base["paras"]["p10"]), int(base["paras"]["p90"])],
                "para_mean": [base["para_mean"]["p10"], base["para_mean"]["p90"]],
                "quote_paras": [int(base["quote_paras"]["p10"]), int(base["quote_paras"]["p90"])],
                "target": base.get("quota", {}),
                "identity": "汉字数 ≈ 段数 × 段均：写够段数即可，不要拉长句子",
                "source": base.get("source", ""),
            }
    except Exception:
        quota = None
    _LEN_QUOTA_CACHE.append(quota)
    return quota


def resolve_book(root, spec):
    """--book 支持：完整目录名 / 编号（01、作品-01）/ 绝对路径。"""
    if os.path.isdir(spec):
        return os.path.abspath(spec)
    # 在「书级包」里直接运行时，包根自己就是作品目录
    if os.path.isdir(os.path.join(root, "原文锚点")) and             os.path.basename(root).startswith("作品-"):
        return root
    cands = [d for d in sorted(os.listdir(root))
             if os.path.isdir(os.path.join(root, d)) and d.startswith("作品-")]
    # 兼容「作品/作品-01」这种多套一层的结构（单书版常见）
    sub = os.path.join(root, "作品")
    if os.path.isdir(sub):
        for d in sorted(os.listdir(sub)):
            if os.path.isdir(os.path.join(sub, d)) and d.startswith("作品-"):
                cands.append(os.path.join("作品", d))
    key = spec.strip()
    for d in cands:
        if d == key:
            return os.path.join(root, d)
    # 编号匹配：01 / 作品-01 / 斗破苍穹
    for d in cands:
        m = re.search(r"作品-(\d{2})", d)
        if m and key in (m.group(1), "作品-" + m.group(1)):
            return os.path.join(root, d)
        if key and key in d:
            return os.path.join(root, d)
    sys.exit("错误：找不到作品目录 `%s`。可选：%s" % (spec, "、".join(cands)))


def list_anchors(adir):
    return sorted(f for f in os.listdir(adir)
                  if f.endswith(".md") and f != "索引.md")


def pick_anchor(adir, spec):
    files = list_anchors(adir)
    spec = spec.strip()
    for f in files:
        if f == spec or f == spec + ".md":
            return f
    for f in files:
        if f.startswith(spec):
            return f
    for f in files:
        if spec and spec in f:
            return f
    sys.exit("错误：找不到场景 `%s`。可选：%s" % (spec, "、".join(files)))


def chapter_of(adir, fname):
    """从索引.md 里取源章节，取不到就留空。"""
    idx = os.path.join(adir, "索引.md")
    if not os.path.isfile(idx):
        return ""
    for ln in read_text(idx).split("\n"):
        if fname in ln and "第" in ln:
            m = re.search(r"第\s*\d+\s*章", ln)
            if m:
                return m.group(0).replace(" ", "")
    return ""


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    ap = argparse.ArgumentParser(
        description="写前强制加载原文锚点，产可核验的锚点加载回执")
    ap.add_argument("--book", required=True,
                    help="作品目录名或编号，如 作品-01-斗破苍穹 / 01 / 斗破苍穹")
    ap.add_argument("--scene", default="",
                    help="场景类型，如 05 / 05-悬念断章 / 悬念断章")
    ap.add_argument("--also", default="",
                    help="再加载一篇（可选），如 02；最多 2 篇")
    ap.add_argument("--draft", default="",
                    help="本次要写的草稿路径。强烈建议填写——回执要与草稿绑定才能过闸门")
    ap.add_argument("--out", default="",
                    help="回执输出路径（默认：草稿同目录 开写准备回执.json）")
    ap.add_argument("--list", action="store_true", help="只列出该书的锚点清单")
    args = ap.parse_args()

    root = package_root()
    book_dir = resolve_book(root, args.book)
    book = os.path.basename(book_dir)
    adir = os.path.join(book_dir, "原文锚点")
    if not os.path.isdir(adir):
        sys.exit("错误：%s 下没有 原文锚点/ 目录" % book)

    files = list_anchors(adir)
    if args.list:
        print("《%s》原文锚点（共 %d 篇）" % (book, len(files)))
        for f in files:
            p = os.path.join(adir, f)
            body = anchor_body(read_text(p))
            print("  %-18s %4d 汉字  %s" % (f, len(CJK.findall(body)), chapter_of(adir, f)))
        return

    if not args.scene:
        sys.exit("错误：请用 --scene 指定场景（--list 可看清单）")

    picks = [pick_anchor(adir, args.scene)]
    if args.also.strip():
        second = pick_anchor(adir, args.also)
        if second not in picks:
            picks.append(second)

    # ---- 逐篇校验并打印全文（这就是"进入上下文"的那一步）----
    records = []
    problems = []
    for i, fname in enumerate(picks, 1):
        p = os.path.join(adir, fname)
        body = anchor_body(read_text(p))
        cjk = len(CJK.findall(body))
        if cjk < MIN_CJK:
            problems.append("%s 只有 %d 汉字（下限 %d）——锚点过短，语感样本无效" % (fname, cjk, MIN_CJK))
        if cjk > MAX_CJK:
            problems.append("%s 有 %d 汉字（上限 %d）——超出规范，建议重做" % (fname, cjk, MAX_CJK))
        chapter = chapter_of(adir, fname)
        print("=" * 72)
        print("锚点 %d/%d：%s（%d 汉字%s）" % (i, len(picks), fname, cjk,
                                          "，" + chapter if chapter else ""))
        print("=" * 72)
        print(body)
        print()
        records.append({
            "file": fname,
            "sha256": sha256_of(p),
            "cjk": cjk,
            "chapter": chapter,
        })

    if problems:
        sys.stderr.write("\n".join("错误：" + x for x in problems) + "\n")
        sys.exit(1)

    # ---- 落回执 ----
    # 草稿路径优先存**包内相对路径**：换电脑、换盘符都还能对上，也不会泄露用户名。
    draft_abs = os.path.abspath(args.draft) if args.draft else ""
    draft = draft_abs
    if draft_abs:
        try:
            rel = os.path.relpath(draft_abs, root).replace(os.sep, "/")
            if not rel.startswith(".."):
                draft = rel
        except Exception:
            pass
    # 回执名带上草稿名：同一个目录里写两稿（B 稿、C 稿）时，固定文件名会让
    # 后跑的回执覆盖前一份，先写的稿再审计就因「绑定草稿不符」被误判 FAIL。
    _stem = os.path.splitext(os.path.basename(draft_abs))[0] if draft_abs else ""
    _default_name = ("开写准备回执-%s.json" % _stem) if _stem else RECEIPT_NAME
    out = args.out or (os.path.join(os.path.dirname(draft_abs or os.getcwd()), _default_name))
    now = time.time()
    tz = timezone(timedelta(hours=8))
    # 包名不能写死：旧版固定成另一个包（「十日终焉-原创创作机制」），
    # 换一本书交付时回执里带着别人的名字，等于自证这份包是套模板出来的。
    pkg = os.path.basename(root.rstrip(os.sep)) or book
    receipt = {
        "schema": SCHEMA,
        "package": pkg,
        "book": book,
        "scene": [r["file"] for r in records],
        "anchors": records,
        "draft": draft,
        "draft_name": os.path.basename(draft_abs) if draft_abs else "",
        "loaded_at": datetime.fromtimestamp(now, tz).isoformat(timespec="seconds"),
        "loaded_at_ts": int(now),
        "rule": "写之前加载；写后闸门校验：回执存在 + 锚点哈希未变 + 绑定同一草稿 + 草稿晚于加载",
    }
    # 篇幅配额写进回执：写作时手边只有一个「目标字数」，会不自觉地写长或写短；
    # 给出「汉字/段数/段均/引号段」四个数，落笔前就知道要写多少段、每段多长。
    quota = _length_quota(root)
    if quota:
        receipt["length_quota"] = quota
    _outdir = os.path.dirname(out)
    if _outdir:
        os.makedirs(_outdir, exist_ok=True)
    with io.open(out, "w", encoding="utf-8", newline="\n") as f:
        json.dump(receipt, f, ensure_ascii=False, indent=2)

    print("-" * 72)
    print("已加载 %d 篇锚点，回执已写出：%s" % (len(records), out))
    if quota:
        t = quota.get("target") or {}
        print("本章篇幅配额（写够段数，不要拉长句子）：")
        print("  汉字 %d–%d（中位 %s）｜段数 %d–%d（中位 %s）｜段均 %.1f–%.1f｜引号段 %d–%d"
              % (quota["hanzi"][0], quota["hanzi"][1], t.get("hanzi", "-"),
                 quota["paras"][0], quota["paras"][1], t.get("paras", "-"),
                 quota["para_mean"][0], quota["para_mean"][1],
                 quota["quote_paras"][0], quota["quote_paras"][1]))
        print("  少 1 段 ≈ 少 %.0f 字；写到 %s 段才算写完。" % (t.get("para_mean", 30), t.get("paras", "-")))
    else:
        print("⚠ 未找到 篇幅基准.json：本次写作没有篇幅配额。"
              "先跑 篇幅校准.py --build 建立基准，否则写完会偏短（或偏长）而不自知。")
    if not draft:
        print("⚠ 未指定 --draft：回执没有绑定草稿，写后闸门仍会拒绝。建议重跑并加 --draft <草稿路径>。")
    else:
        if os.path.isfile(draft_abs):
            print("⚠ 草稿文件已存在（%s）。闸门要求**草稿晚于本次加载**——"
                  "请在现在之后动笔保存这一稿；如果稿子已经写完了，这份回执对它无效，"
                  "要么按锚点重写，要么把稿子另存为新文件后重跑本命令。" % os.path.basename(draft_abs))
        print("下一步：按上面两篇的语感写 %s，写完跑 文风审计.py（回执照样传或放在同目录）。"
              % os.path.basename(draft_abs))


if __name__ == "__main__":
    main()
