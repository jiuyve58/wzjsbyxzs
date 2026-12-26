#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
原文锚点校验.py —— 回源一致性校验（原文锚点层的硬门禁）

锚点是**原作原文的连续摘录**，所以它的判据不是「像不像」（它天然像），
而是「**是不是逐字来自原作、且能定位回原处**」。

本脚本逐篇取锚点正文（只去掉**顶部元信息块**：标题行 / 引用行 / 代码围栏），
在原文全文中逐字匹配：

    命中 0 次   → FAIL  改过字、拼接了跨章片段、或源文件不对
    命中 >1 次  → WARN  非唯一，可能是高频套话段 → 须人工确认或换段
    命中 1 次   → PASS  并报出命中位置（字符偏移 + 所属章节）

匹配分两档：**逐字**优先；若仅**空白不同**（锚点段间空行 / 缩进与原文不一致），
退回「空白不敏感」匹配并**回映出原文真实偏移**，报告里会注明。正文内容仍须逐字一致。

2026-10-12 修：旧实现取正文时把**所有空行**都删掉，导致「1–3 段连续原文」这类
多段落锚点在段间用 `\n\n` 的原文里永远命中 0 次——回源门禁形同虚设。

若 `原文锚点/索引.md` 存在，再把实测值与索引声明的「汉字数 / 起止偏移」交叉核对。

2026-10-14 增：**两两互查去重**（`cross_duplicate_check`）。锚点之间比对正文，
连续重合 ≥ 30 汉字即判 FAIL。补的是一个真实盲区——旧版只查「每篇是否唯一回源」，
而两篇正文完全相同的锚点会**同时唯一命中同一处**，双双 PASS，重复无人发现
（实测锚点 10 与 11 正文逐字相同，就是这么漏过去的）。

**锚点不需要跑 文风审计.py**：审计器的基准就是从原文提取的，拿原文去对基准恒为 PASS，
没有信息量。锚点要的是**回源一致性**（本脚本），草稿要的是**风格一致性**（文风审计.py）。

退出码
    0 = 全部 PASS
    1 = 存在 FAIL
    2 = 输入错误

用法
    python 原文锚点校验.py --anchors 原文锚点/ --source 原作.txt
    python 原文锚点校验.py --anchors 原文锚点/ --source 原作.txt \
        --index 原文锚点/索引.md --out 原文锚点/回源校验报告.md
"""

import argparse
import io
import os
import re
import sys

CJK = re.compile(r"[\u4e00-\u9fff]")
CHAPTER_RE = re.compile(r"第\s*[零一二三四五六七八九十百千万\d]+\s*[章回节]")
ANCHOR_STRIP = re.compile(r"^\s*(#|>|```)")
INDEX_ROW = re.compile(r"^\s*\|")
WS_RE = re.compile(r"\s")
QUOTE_RE = re.compile(r"^\s*>\s?")


# --------------------------------------------------------------------------
# 读写
# --------------------------------------------------------------------------
def read_source(path):
    """稳健编码判定：BOM 优先 → utf-8 → gb18030 → utf-16，并用汉字占比复核。

    **不按字节切片**：切片会切断多字节字符，导致 utf-8 误判失败、被后续编码抢走产生乱码。
    """
    with open(path, "rb") as f:
        raw = f.read()
    if raw[:3] == b"\xef\xbb\xbf":
        return raw.decode("utf-8-sig")
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return raw.decode("utf-16")
    best, best_ratio = None, -1.0
    for enc in ("utf-8", "gb18030"):
        try:
            t = raw.decode(enc)
        except (UnicodeDecodeError, UnicodeError):
            continue
        ratio = len(CJK.findall(t)) / max(1, len(t))
        if ratio > best_ratio:
            best, best_ratio = t, ratio
    if best is None:
        best = raw.decode("utf-8", "ignore")
    return best


def normalize(text):
    return text.replace("\r\n", "\n").replace("\r", "\n")


def anchor_bodies(path):
    """取锚点正文候选（按优先级）。

    只去掉**文件顶部的元信息块**（`#` 标题行 / `>` 引用行 / 代码围栏），
    其后的正文**原样保留**——摘录要求逐字零改动，保留段间空行等换行结构
    才能与原文做逐字匹配。

    2026-10-12 修：旧实现把**所有空行**都删掉，导致「1–3 段连续原文」这类
    多段落锚点在段间用 `\\n\\n` 的原文里**永远命中 0 次**——回源门禁形同虚设。
    现在保留换行结构，并额外提供两个宽容候选（去引用前缀 / 空白折叠），
    命中时会在报告里注明用的是哪一种。

    候选顺序：
        ① 元信息块之后的正文，逐字（零改动的要求）
        ② 同上，但剥掉整段引用前缀 `> `（模型常把摘录写成块引用）
    """
    text = normalize(read_source(path))
    lines = text.split("\n")
    i = 0
    while i < len(lines) and (not lines[i].strip() or ANCHOR_STRIP.match(lines[i])):
        i += 1
    body = "\n".join(lines[i:]).strip("\n")
    cands = [body]
    if any(QUOTE_RE.match(ln) for ln in body.split("\n")):
        cands.append("\n".join(QUOTE_RE.sub("", ln) for ln in body.split("\n")))
    out = []
    for c in cands:
        c = c.strip("\n")
        if c.strip() and c not in out:
            out.append(c)
    return out


def anchor_body(path):
    """兼容旧调用：返回首选正文候选。"""
    cands = anchor_bodies(path)
    return cands[0] if cands else ""


class SourceIndex:
    """原文的「空白不敏感」视图与偏移回映。

    只在逐字匹配失败时才构建（惰性），且整个进程内只构建一次。
    用途：锚点段间空行 / 缩进与原文不一致时仍能命中，并**回映出原文真实偏移**，
    使索引里的「起止偏移」交叉核对仍然有效。
    """

    def __init__(self, source):
        self.source = source
        self._compact = None
        self._cum = None

    def compact(self):
        if self._compact is None:
            self._compact = WS_RE.sub("", self.source)
        return self._compact

    def offset_of(self, compact_pos):
        if self._cum is None:
            from array import array
            cum = array("i")
            ap = cum.append
            for idx, ch in enumerate(self.source):
                if not ch.isspace():
                    ap(idx)
            self._cum = cum
        if 0 <= compact_pos < len(self._cum):
            return self._cum[compact_pos]
        return None


def find_hits(body, source, sidx):
    """返回 (命中偏移列表, 匹配模式)。

    模式 `verbatim` = 与原文逐字一致；`loose` = 仅空白不同（段间空行/缩进），
    已用空白不敏感视图命中并回映到原文偏移。
    """
    hits, start = [], 0
    while True:
        p = source.find(body, start)
        if p < 0:
            break
        hits.append(p)
        start = p + 1
        if len(hits) > 5:
            break
    if hits:
        return hits, "verbatim"

    cb = WS_RE.sub("", body)
    if not cb:
        return [], "loose"
    cs = sidx.compact()
    p = cs.find(cb)
    if p < 0:
        return [], "loose"
    real = sidx.offset_of(p)
    return ([real] if real is not None else []), "loose"


def load_index(path):
    """解析 索引.md 的表格行 → {文件名: {"chars": int, "offset": (a,b)|None}}"""
    if not path or not os.path.exists(path):
        return {}
    out = {}
    text = normalize(read_source(path))
    for ln in text.split("\n"):
        if not INDEX_ROW.match(ln) or ".md" not in ln:
            continue
        cells = [c.strip() for c in ln.strip().strip("|").split("|")]
        if len(cells) < 3 or cells[0].startswith("-") or "场景类型" in cells[0]:
            continue
        fname = next((c for c in cells if c.endswith(".md")), None)
        if not fname:
            continue
        rec = {"chars": None, "offset": None}
        # 2026-11-06 修（严重，静默误判）：只看**文件名之后**的单元格，且汉字数要求 ≥3 位。
        # 旧实现取「第一个纯数字单元格」当汉字数，而表格首列习惯写「01」「02」这类编号——
        # 于是编号被当成汉字数，实测《龙族》10 篇锚点全部报
        # 「索引声明 1 汉字，实测 2499 汉字」→ 10 篇 FAIL，而锚点本身逐字正确。
        # 这种判据「每次都报错」比不报更危险：人会开始怀疑锚点、去改正确的数据。
        _fidx = cells.index(fname)
        _seq = cells[_fidx + 1:] + cells[:_fidx]
        for c in _seq:
            if rec["chars"] is None and re.fullmatch(r"\d{3,}", c):
                rec["chars"] = int(c)
            m = re.fullmatch(r"(\d+)\s*[-–~至]\s*(\d+)", c)
            if m and rec["offset"] is None:
                rec["offset"] = (int(m.group(1)), int(m.group(2)))
        # 兜底：短篇锚点可能是三位数以下（单篇模式 120–1200 字），仍取不到才放宽
        if rec["chars"] is None:
            for c in _seq:
                if re.fullmatch(r"\d+", c):
                    rec["chars"] = int(c)
                    break
        out[fname] = rec
    return out


# --------------------------------------------------------------------------
# 校验
# --------------------------------------------------------------------------
# --------------------------------------------------------------------------
# 两两互查（2026-10-14 新增）
# --------------------------------------------------------------------------
DUP_NGRAM = 30          # 两篇锚点正文连续重合 ≥ 30 汉字即判为重复


def _ngrams(s, n):
    return set(s[i:i + n] for i in range(len(s) - n + 1))


def _lcs_len(a, b):
    """最长公共子串长度（滚动数组 DP；先缩短串以省内存）。"""
    if len(a) > len(b):
        a, b = b, a
    if not a:
        return 0
    prev = [0] * (len(b) + 1)
    best = 0
    for ca in a:
        cur = [0] * (len(b) + 1)
        for j, cb in enumerate(b):
            if ca == cb:
                v = prev[j] + 1
                cur[j + 1] = v
                if v > best:
                    best = v
        prev = cur
    return best


def cross_duplicate_check(items, n=DUP_NGRAM):
    """两两比对锚点正文（空白不敏感），检出长片段重合。

    锚点是**同一本书里不同场景类型**的摘录，彼此本不该有长片段重合。
    实测事故：锚点 11 与 10 正文逐字相同（装配错配），而旧校验只查
    「每篇是否在原文中唯一命中」——两篇同时唯一命中**同一处**，双双 PASS，
    重复完全无人发现。

    返回 [(nameA, nameB, 最长重合汉字数, 是否整篇相同)]。
    """
    comp = [(name, WS_RE.sub("", body)) for name, body in items]
    grams = [(name, _ngrams(c, n)) for name, c in comp]
    dups = []
    for i in range(len(grams)):
        ni, gi = grams[i]
        for j in range(i + 1, len(grams)):
            nj, gj = grams[j]
            if not gi or not gj or not (gi & gj):
                continue
            a, b = comp[i][1], comp[j][1]
            same = (a == b)
            dups.append((ni, nj, min(len(a), len(b)) if same else _lcs_len(a, b), same))
    dups.sort(key=lambda x: -x[2])
    return dups


def chapter_at(source, pos):
    """返回 pos 之前最后一个章节标题，作为定位提示。

    2026-10-24 修文案：没有任何章节标题的源（单篇短篇）原来一律写「（章首之前）」——
    读起来像「这段在第一章之前」，而那篇根本没有章。现在分两种说法：
    全篇都没有标题 → 「（全篇无章节标题）」；有标题但这处在第一个标题前 → 保留原名。
    """
    hits = list(CHAPTER_RE.finditer(source[:pos]))
    if hits:
        return hits[-1].group(0).strip()
    if not CHAPTER_RE.search(source):
        return "（全篇无章节标题）"
    return "（首个章节标题之前）"


def check_anchor(name, body, source, idx_rec, sidx):
    body_n = len(CJK.findall(body))
    hits, mode = find_hits(body, source, sidx)

    rec = {
        "name": name, "chars": body_n, "hits": len(hits),
        "pos": hits[0] if hits else None,
        "chapter": chapter_at(source, hits[0]) if hits else None,
        "mode": mode,
        "notes": [],
    }

    if not hits:
        rec["status"] = "FAIL"
        rec["notes"].append("在原文中未命中——改过字、跨章拼接、或源文件不对")
        return rec

    if mode == "loose":
        rec["notes"].append("按空白不敏感命中（段间空行/缩进与原文不同，正文逐字一致）")

    if len(hits) > 1:
        rec["status"] = "WARN"
        rec["notes"].append("原文中命中 %d 处，非唯一，须人工确认或换段" % len(hits))

    # 索引交叉核对
    if idx_rec:
        declared = idx_rec.get("chars")
        if declared is not None and declared != body_n:
            rec["status"] = "FAIL"
            rec["notes"].append("索引声明 %d 汉字，实测 %d 汉字" % (declared, body_n))
        off = idx_rec.get("offset")
        if off and hits:
            if not (off[0] <= hits[0] <= off[1]):
                rec["status"] = "FAIL"
                rec["notes"].append("实测偏移 %d 落在索引区间 %d–%d 之外"
                                    % (hits[0], off[0], off[1]))

    rec.setdefault("status", "PASS")
    return rec


def render(anchors_dir, source_path, src_chars, recs, dups=()):
    L = []
    w = L.append
    w("# 原文锚点回源校验报告")
    w("")
    w("- 锚点目录：`%s`" % anchors_dir)
    w("- 源文件：`%s`（%d 汉字）" % (os.path.basename(source_path), src_chars))
    w("- 判据：每篇锚点必须在原文中**唯一命中**，且与索引声明的汉字数/偏移一致")
    w("")
    w("| 锚点 | 汉字数 | 命中次数 | 定位（章节 / 偏移） | 判定 | 说明 |")
    w("|---|---|---|---|---|---|")
    for r in recs:
        loc = ("%s / %d" % (r["chapter"], r["pos"])) if r["pos"] is not None else "—"
        mark = {"PASS": "PASS", "WARN": "WARN", "FAIL": "**FAIL**"}[r["status"]]
        w("| %s | %d | %d | %s | %s | %s |"
          % (r["name"], r["chars"], r["hits"], loc, mark, "；".join(r["notes"]) or "—"))
    w("")
    w("## 两两互查（重复检测：≥%d 汉字连续重合判为重复）" % DUP_NGRAM)
    w("")
    if not dups:
        w("- 全部锚点两两**无 ≥%d 汉字的连续重合** —— 无粘连、无错配 ✓" % DUP_NGRAM)
    else:
        w("| 锚点 A | 锚点 B | 最长连续重合 | 判定 |")
        w("|---|---|---|---|")
        for na, nb, ov, same in dups:
            w("| %s | %s | %d 汉字 | %s |"
              % (na, nb, ov, "**整篇相同 → FAIL**" if same
                 else "**FAIL**（≥%d）" % DUP_NGRAM))
        w("")
        w("> 重复多为装配错配（两篇贴了同一段）或摘录时复制粘贴，须重摘；"
          "这类问题旧校验查不出——两篇会同时唯一命中**同一处**，双双 PASS。")
    w("")
    fails = [r for r in recs if r["status"] == "FAIL"]
    warns = [r for r in recs if r["status"] == "WARN"]
    w("## 结论")
    w("")
    if fails:
        w("**%d 篇 FAIL → 锚点层不合格，须重摘。**" % len(fails))
    elif warns:
        w("**全部 PASS，其中 %d 篇 WARN**（非唯一命中，人工确认后可通过）。" % len(warns))
    else:
        w("**全部 PASS** —— 锚点逐字来自原作且可定位。")
    w("")
    return "\n".join(L)


def main():
    ap = argparse.ArgumentParser(description="原文锚点回源一致性校验")
    ap.add_argument("--anchors", required=True, help="原文锚点/ 目录，或单个锚点 .md")
    ap.add_argument("--source", required=True, help="原作原文文件")
    ap.add_argument("--index", default="", help="原文锚点/索引.md（可选，做交叉核对）")
    ap.add_argument("--out", default="", help="报告输出路径（默认打印到 stdout）")
    args = ap.parse_args()

    if not os.path.exists(args.source):
        sys.exit("错误：源文件不存在 %s" % args.source)

    if os.path.isdir(args.anchors):
        files = [os.path.join(args.anchors, f) for f in sorted(os.listdir(args.anchors))
                 if f.lower().endswith(".md") and f != "索引.md"]
        index_path = args.index or os.path.join(args.anchors, "索引.md")
    else:
        files = [args.anchors]
        index_path = args.index

    if not files:
        sys.exit("错误：%s 下没有 .md 锚点文件" % args.anchors)

    source = normalize(read_source(args.source))
    src_chars = len(CJK.findall(source))
    idx = load_index(index_path)
    sidx = SourceIndex(source)

    recs = []
    bodies = []
    for p in files:
        base = os.path.basename(p)
        cands = anchor_bodies(p)
        if not cands:
            recs.append({"name": base, "chars": 0, "hits": 0,
                         "pos": None, "chapter": None, "mode": "—",
                         "status": "FAIL", "notes": ["锚点文件正文为空"]})
            bodies.append((base, ""))
            continue
        rec, fallback, used = None, None, cands[0]
        for c in cands:
            r = check_anchor(base, c, source, idx.get(base), sidx)
            fallback = fallback or r
            if r["hits"]:
                rec, used = r, c
                break
        recs.append(rec or fallback)
        bodies.append((base, used))

    # 两两互查：锚点之间不该有长片段重合（旧版只查「每篇唯一回源」，
    # 实测放过两篇正文逐字相同的锚点——它们同时唯一命中同一处，双双 PASS）
    dups = cross_duplicate_check(bodies) if len(bodies) > 1 else []
    for na, nb, L, same in dups:
        for a, b in ((na, nb), (nb, na)):
            rec = next((r for r in recs if r["name"] == a), None)
            if rec is None:
                continue
            rec["status"] = "FAIL"
            note = ("与 `%s` **整篇相同**（%d 汉字）" % (b, L) if same
                    else "与 `%s` 有 %d 汉字连续重合（≥%d 判为重复）" % (b, L, DUP_NGRAM))
            if note not in rec["notes"]:
                rec["notes"].append(note)

    report = render(args.anchors, args.source, src_chars, recs, dups)
    if args.out:
        with io.open(args.out, "w", encoding="utf-8", newline="\n") as f:
            f.write(report + "\n")
        print("已写出报告 %s" % args.out)
    else:
        sys.stdout.write(report + "\n")

    bad = [r for r in recs if r["status"] == "FAIL"]
    if bad:
        sys.stderr.write("\n回源校验未通过：%d 篇 FAIL（%s）\n"
                         % (len(bad), "、".join(r["name"] for r in bad)))
        sys.exit(1)
    sys.stderr.write("\n回源校验通过。\n")


if __name__ == "__main__":
    main()
