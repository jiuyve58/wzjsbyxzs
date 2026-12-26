#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
证据可追溯率检查

按「参考规范/证据可追溯性验收标准.md」的口径，机械校验结论条目是否可追溯。

用法：
    python 证据可追溯率检查.py --dna 认知DNA.md --source 小说.txt
    python 证据可追溯率检查.py --dna 认知DNA.md                      # 仅结构检查
    python 证据可追溯率检查.py --dna 认知DNA.md,文风DNA.md --source 小说.txt --report 验收报告.md
    python 证据可追溯率检查.py --dna 文风DNA.md --no-tables           # 不把表格行计为条目

条目来源（两类）：
    1. 标题块：正文含 置信度 / 文本证据 / 引证 / Evidence type / Controls 等字段的 ## ~ #### 块
    2. 表格行：结论文件中的数据行（表格首列为条目标识）

可追溯判定：
    标题块：同时具备定位行（含「第N章」等章节号）与引证行，且引证片段能在源文件命中
    表格行：行内至少一个单元格含章节号作为定位；若提供 --source，还须有一个单元格能与源文件命中
"""

import argparse
import os
import random
import re
import sys

PUNCT = "，。！？、：；（）【】《》\u2018\u2019\u201c\u201d…—～·「」『』〈〉〔〕\"'(),.:;!?[]{}<>-_\u3000 \t\r\n"
PUNCT_RE = re.compile("[" + re.escape(PUNCT) + "]")

HEADING_RE = re.compile(r"^#{2,5}\s+(.*)$")
CHAPTER_RE = re.compile(r"第\s*[0-9０-９一二三四五六七八九十百千零两]+\s*[章节回页篇行幕]|行\s*号?\s*\d{2,}")

ENTRY_MARKERS = ("置信度", "文本证据", "引证", "Evidence type", "Controls", "排他性")

FIELD_RES = {
    "sources": re.compile(r"^\s*[-*]?\s*\**\s*(?:Sources|来源|定位|章节)\s*\**\s*[:：]\s*(.+)$", re.I),
    "quote": re.compile(r"^\s*[-*]?\s*\**\s*(?:引证|原文|原文片段|例证)\s*\**\s*[:：]\s*(.+)$"),
}

TABLE_SEP_RE = re.compile(r"^\s*\|?[\s\-:|]+\|[\s\-:|]*$")

# 多书路由：条目 Sources 里的「作品-NN」前缀 → 第 N 个 --source 源文件
WORK_PREFIX_RE = re.compile(r"作品\s*[-—]?\s*(\d{1,2})")


def normalize(text):
    return PUNCT_RE.sub("", text or "")


def read_text(path):
    for enc in ("utf-8-sig", "utf-8", "gb18030", "utf-16", "big5"):
        try:
            with open(path, "r", encoding=enc) as fh:
                return fh.read()
        except (UnicodeDecodeError, UnicodeError):
            continue
    with open(path, "r", encoding="utf-8", errors="ignore") as fh:
        return fh.read()


def split_blocks(md_text):
    blocks, title, buf, seen = [], None, [], False
    for line in md_text.splitlines():
        m = HEADING_RE.match(line)
        if m:
            if seen:
                blocks.append((title, "\n".join(buf)))
            title, buf, seen = m.group(1).strip(), [], True
        else:
            buf.append(line)
    if seen:
        blocks.append((title, "\n".join(buf)))
    if not blocks:
        blocks = [("（全文）", md_text)]
    return [(t, b) for t, b in blocks if b.strip()]


def parse_rows(body):
    """取块内的表格数据行，返回 [[cell, ...], ...]；跳过表头行（分隔线上一行）。"""
    lines = [l.strip() for l in body.splitlines() if l.strip().startswith("|")]
    rows = []
    for i, s in enumerate(lines):
        if TABLE_SEP_RE.match(s):
            continue
        nxt = lines[i + 1] if i + 1 < len(lines) else ""
        if TABLE_SEP_RE.match(nxt):      # 下一行是分隔线 → 本行是表头
            continue
        cells = [c.strip() for c in s.strip("|").split("|")]
        if len(cells) >= 2 and any(cells):
            rows.append(cells)
    return rows


def pick_longest_cell(cells):
    cand = [c for c in cells if len(normalize(c)) >= 12 and not CHAPTER_RE.fullmatch(c)]
    return max(cand, key=lambda c: len(normalize(c))) if cand else None


def parse_entries(md_text, use_tables=True):
    """返回 (申报条目, 疑似结论但未申报的块/表行, 统计表行数)。

    申报条目：具备定位行（含章节号）的块或表行 —— 计入分母
    未申报：所在块含结论标记却无定位的块或表行 —— 不计入分母，单列为结构缺陷
    统计表行：所在块无结论标记、行内也无定位的表行（分组索引、词频表等）—— 直接排除
    """
    declared, undeclared, stat_rows = [], [], 0
    for title, body in split_blocks(md_text):
        # 判据是「存在字段行」（如 `- 引证: ...`），而不是文里出现该词——
        # 否则「均有可引证样本」这类普通语用会被误判成条目。
        has_marker = bool(re.search(
            r"^[-*]?\s*\*{0,2}(%s)\*{0,2}\s*[:：]" % "|".join(ENTRY_MARKERS), body, re.M))
        if has_marker:
            sources = quote = None
            lines = body.splitlines()
            for idx, line in enumerate(lines):
                if sources is None:
                    m = FIELD_RES["sources"].match(line)
                    if m:
                        sources = m.group(1).strip()
                        continue
                if quote is None:
                    m = FIELD_RES["quote"].match(line)
                    if m:
                        # 2026-10-25 修（与单书版同步）：引证可能跨行。原文里「特稿短篇小说 /
                        # 《七星的赔罪现场》」本来就是两行，只取第一行会只剩 6 字而被判
                        # 「过短、无证据价值」。这里把紧随其后的非字段行拼回引证；
                        # 遇到下一个字段行/标题/空行即停。
                        # 实测（20261025）：同一份两行引证的输入，不修时本工具判 0.0% 不通过，
                        # 修后判 100.0% 通过——多书版此前一直是前者。
                        parts = [m.group(1).strip()]
                        for nxt in lines[idx + 1:]:
                            s = nxt.strip()
                            if not s or s.startswith('#') or s.startswith(('-', '*', '+', '|')):
                                break
                            parts.append(s)
                        quote = '\n'.join(p for p in parts if p)
            item = {"kind": "块", "title": title, "sources": sources,
                    "quote": quote, "body": body}
            (declared if (sources and CHAPTER_RE.search(sources)) else undeclared).append(item)
        if use_tables:
            for cells in parse_rows(body):
                loc = next((c for c in cells if CHAPTER_RE.search(c)), None)
                item = {"kind": "表行", "title": "%s · %s" % (title, cells[0][:24]),
                        "sources": loc, "quote": pick_longest_cell(cells),
                        "body": " | ".join(cells)}
                if loc:
                    declared.append(item)
                elif has_marker:
                    undeclared.append(item)
                else:
                    stat_rows += 1
    return declared, undeclared, stat_rows


def judge(entry, normalized_source, have_source):
    if not entry["sources"] or not CHAPTER_RE.search(entry["sources"] or ""):
        return False, "缺章节定位"
    if not entry["quote"]:
        return False, "缺引证内容"
    if not have_source:
        return True, "结构齐备（未校引证）"
    q = normalize(entry["quote"])
    if len(q) > 50:
        return False, "单条引证 %d 字，超过 50 字上限" % len(q)
    if len(q) < 8:
        return False, "引证去标点后仅 %d 字，低于 8 字下限（过短引证在长文本中近乎必然命中，无证据价值）" % len(q)
    segments = [normalize(s) for s in re.split(r"…+|\.{3,}", entry["quote"]) if normalize(s)] or [q]
    if len(segments) == 1:
        if q not in normalized_source:
            return False, "引证未在源文件命中"
        return True, "命中 1 段"
    # 分段引证允许省略（原文本身常有省略号），但不允许把原文中相隔很远的两处拼成一句。
    # 定位方式：以最长段为锚，检查所有段能否在同一处的邻域内按顺序连续出现。
    anchor = max(segments, key=len)
    for m in re.finditer(re.escape(anchor), normalized_source):
        k0 = m.start()
        win = normalized_source[max(0, k0 - 200):k0 + len(anchor) + 200]
        pos, ok = 0, True
        for seg in segments:
            j = win.find(seg, pos)
            if j < 0:
                ok = False
                break
            pos = j + len(seg)
        if ok:
            return True, "命中 %d 段（邻域连续）" % len(segments)
    return False, "分段引证未能在原文同一处依次命中，属多处拼接或改写"


def route_source(entry, normalized_sources):
    """多书路由：按条目 Sources 前缀选源文件。

    返回 (规范化源文本或 None, 说明)。
    单源时恒返回唯一源、无说明——单书行为与旧版完全一致。
    """
    if len(normalized_sources) == 1:
        return normalized_sources[0], None
    m = WORK_PREFIX_RE.search(entry["sources"] or "")
    if not m:
        return normalized_sources[0], "条目无「作品-NN」前缀，按源文件1校验（多书模式下无法定位书号）"
    n = int(m.group(1))
    if not (1 <= n <= len(normalized_sources)):
        return None, "书号 作品-%02d 超出 --source 提供的 %d 个源文件" % (n, len(normalized_sources))
    return normalized_sources[n - 1], None


def main():
    ap = argparse.ArgumentParser(description="蒸馏产出证据可追溯率检查")
    ap.add_argument("--dna", required=True, help="待检查的结论文件，逗号分隔可多个")
    ap.add_argument("--source", help="原文 txt，逗号分隔可多个（多书模式：第N个对应 作品-NN）；缺省时只做结构检查")
    ap.add_argument("--sample", type=float, default=0.2, help="抽样比例，默认 0.2")
    ap.add_argument("--min-count", type=int, default=30, help="最低抽样条数，默认 30")
    ap.add_argument("--seed", type=int, default=42, help="抽样随机种子")
    ap.add_argument("--no-tables", action="store_true", help="不把表格行计为条目")
    ap.add_argument("--report", help="把结果写入指定 md 文件")
    args = ap.parse_args()

    paths = [p.strip() for p in args.dna.split(",") if p.strip()]
    out = []
    log = out.append

    normalized_sources = []
    if args.source:
        source_paths = [p.strip() for p in args.source.split(",") if p.strip()]
        for i, sp in enumerate(source_paths, 1):
            if not os.path.isfile(sp):
                sys.exit("源文件不存在：%s" % sp)
            normalized_sources.append(normalize(read_text(sp)))
        if len(normalized_sources) == 1:
            log("源文件规范化后长度：%d 字" % len(normalized_sources[0]))
        else:
            for i, s in enumerate(normalized_sources, 1):
                log("源文件%d（作品-%02d）规范化后长度：%d 字" % (i, i, len(s)))
            log("多书模式：条目按 Sources 前缀路由到对应源文件")

    failures, grand_total, grand_sampled, grand_passed, grand_undeclared, grand_stat = [], 0, 0, 0, 0, 0
    missing = []

    for path in paths:
        if not os.path.isfile(path):
            log("")
            log("[跳过] 文件不存在：%s" % path)
            missing.append(path)
            continue
        entries, undeclared, stat_rows = parse_entries(read_text(path), use_tables=not args.no_tables)
        total = len(entries)
        grand_total += total
        grand_undeclared += len(undeclared)
        grand_stat += stat_rows
        log("")
        log("==== %s ====" % os.path.basename(path))
        n_block = sum(1 for e in entries if e["kind"] == "块")
        log("申报条目数：%d（标题块 %d，表行 %d）" % (total, n_block, total - n_block))
        log("未申报的疑似结论块：%d 处（含结论标记但无章节定位，不计入分母）" % len(undeclared))
        log("已排除的统计表行：%d 行（无结论标记且无定位，不计入分母）" % stat_rows)
        if not total:
            log("判定：不通过 —— 无任何条目具备章节定位")
            failures.append((os.path.basename(path), "结构", "（全部）",
                             "无申报条目；疑似结论块 %d 处全部缺章节定位" % len(undeclared)))
            continue

        k = total if total <= args.min_count else min(total, max(int(round(total * args.sample)), args.min_count))
        idx = list(range(total))
        random.Random(args.seed).shuffle(idx)
        sample = sorted(idx[:k])

        passed = 0
        for i in sample:
            e = entries[i]
            if normalized_sources:
                src, note = route_source(e, normalized_sources)
                if src is None:
                    ok, reason = False, note
                else:
                    ok, reason = judge(e, src, True)
                    if note and not ok:
                        reason = note + "；" + reason
            else:
                ok, reason = judge(e, "", False)
            passed += 1 if ok else 0
            if not ok:
                failures.append((os.path.basename(path), e["kind"], e["title"], reason))

        rate = passed / len(sample) if sample else 0.0
        grand_sampled += len(sample)
        grand_passed += passed
        log("抽样条数：%d" % len(sample))
        log("可追溯条数：%d" % passed)
        log("证据可追溯率：%.1f%%" % (rate * 100))
        log("判定：" + ("通过" if rate >= 0.9 else
                       "有条件通过（须列出不可追溯条目并标注为推测）" if rate >= 0.7 else
                       "不通过（不得声称整本完成）"))

    overall = (grand_passed / grand_sampled * 100) if grand_sampled else 0.0
    log("")
    log("==== 汇总 ====")
    log("申报条目总数：%d" % grand_total)
    log("未申报的疑似结论块：%d 处" % grand_undeclared)
    log("已排除的统计表行：%d 行" % grand_stat)
    log("抽样总数：%d，可追溯：%d" % (grand_sampled, grand_passed))
    log("整体证据可追溯率：%.1f%%" % overall)
    # 2026-10-25 新增（与单书版同步）：跳过的文件必须显式计入，不能静默。
    # 多书包尤其危险——指纹与样本库在 `作品/作品-NN/` 下，`--dna` 若照单书习惯写根目录，
    # 会静默跳过两个最重要的文件，整体仍报 100% 通过。
    if missing:
        log("")
        log("⚠️ 请求检查 %d 份，实际检查 %d 份，**未检查 %d 份**（路径不存在，已跳过）："
            % (len(paths), len(paths) - len(missing), len(missing)))
        for p in missing:
            log("   - 未检查：%s" % p)
        log("   跳过的文件**不计入分母**——上面的比率只代表已检查的那几份，不是全部结论。")
        log("   多书包路径核对：逐书文件在 `作品/作品-NN/` 下（文风指纹.md / 样本库.md /")
        log("   文风指纹.json / 篇幅基准.json），只有 文风DNA / 认知DNA / 创作控制台 等作者级文件在包根。")
    if not grand_sampled:
        log("整体判定：不通过 —— 全文无一条目具备章节定位，可追溯率无法计算，按 0 处理")
    if not args.source:
        log("提示：未提供 --source，本次仅做结构检查，引证真伪未校验")

    if failures:
        log("")
        log("不可追溯条目清单（最多列 60 条）：")
        for name, kind, title, reason in failures[:60]:
            log("  - [%s/%s] %s → %s" % (name, kind, title, reason))

    text = "\n".join(out)
    print(text)
    if args.report:
        with open(args.report, "w", encoding="utf-8") as fh:
            fh.write("# 证据可追溯率检查报告\n\n```text\n" + text + "\n```\n")


if __name__ == "__main__":
    main()
