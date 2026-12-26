# -*- coding: utf-8 -*-
"""篇幅校准.py —— 把「章节多长」从感觉变成四量配额，写前给预算、写后能对账。

为什么需要它
------------
章节篇幅不是一个数字，是三个数的乘积关系：

    汉字数 ≈ 段数 × 段均字数

只盯「汉字数」，会掉进两个相反的坑：
  · 段够多但每段太瘦（段均 26）→ 字数不足，越加越像流水账；
  · 字够多但段太少（段均 43）→ 每段塞三件事，句子被拉长，标点密度 / 短句占比
    必然爆表，于是「一加字就破判据」，只好删，删完又不够——死循环。

所以本工具按 **四量** 校准：汉字数、段数、段均字数、引号段占比。
基准不来自细纲（细纲是人写的，可以随手放宽），只来自源书逐章实测——机械提取、可复算。

用法
----
    # 一次性：从源书算基准（约 10 秒）
    python 工具/篇幅校准.py --build \
        --source "C:/.../我在精神病院学斩神 作者：三九音域.txt" \
        --out 作品/作品-01/篇幅基准.json

    # 写前：打印本章配额（可直接贴进细纲）
    python 工具/篇幅校准.py --plan

    # 写后：对账（退出码非 0 即不达标）
    python 工具/篇幅校准.py --check 项目/正文/第008章.md

    # 只看四量，不判定
    python 工具/篇幅校准.py --check 项目/正文/第008章.md --raw
"""

import argparse
import io
import json
import os
import re
import sys

SCHEMA = "length-baseline/v1"
HAN = re.compile(r"[\u4e00-\u9fff]")
QUOTE_OPEN = re.compile(r"[\u201c\u300c]")
CHAPTER = re.compile(
    r"^[ \t]*(\u7b2c[0-9\uff10-\uff19\u4e00\u4e8c\u4e09\u56db\u4e94\u516d\u4e03\u516b\u4e5d\u5341\u767e\u5343\u96f6]+\u7ae0[^\n]*)$",
    re.M,
)

# 只纳入 900–4000 字的章：低于 900 是合并/占位章，高于 4000 是作者一次更了两章，
# 把它们算进来会把「中位数」和「p90」一起抬高，判据就松了。
NORM_LO, NORM_HI = 900, 4000


def han(s):
    return len(HAN.findall(s))


def pct(xs, p):
    xs = sorted(xs)
    if not xs:
        return 0.0
    k = (len(xs) - 1) * p
    f = int(k)
    c = min(f + 1, len(xs) - 1)
    return xs[f] + (xs[c] - xs[f]) * (k - f)


def round1(x):
    return round(float(x), 1)


# ---------------------------------------------------------------- 逐章四量

_SPLIT = None


def _splitter():
    """按文件路径加载同目录的 篇章切片.py。

    2026-10-24：本工具原来自带一套 `CHAPTER` 正则切章，与 篇章切片.build_index 是
    **两套实现**——同一份源书，前者切出 1862 章、后者 1490 章（差 372 章，全是编号回退的
    目录残留行）。短篇 fallback 那天也是因为这个：改了一处，另一处还得再改一遍。
    「同一判据只许一份实现」，所以改成直接复用切片的索引。
    """
    global _SPLIT
    if _SPLIT is None:
        import importlib.util
        p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "篇章切片.py")
        spec = importlib.util.spec_from_file_location("_pianzhang", p)
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        _SPLIT = m
    return _SPLIT


def split_chapters(text):
    """返回 [(标题, 正文)]。章节边界与 篇章切片.build_index 完全同源。"""
    S = _splitter()
    lines, volumes, _warn = S.build_index(text, 120)
    out = []
    for part in volumes:
        for u in part["units"]:
            if u.get("is_sec"):
                continue
            body = "\n".join(lines[u["start"] + 1:u["end"]])
            out.append((u["title"], body))
    return out


def four_metrics(body):
    """一段 = 非空行。引号段 = 段内含中文左引号。返回 dict。"""
    paras = [p.strip() for p in body.split("\n") if p.strip()]
    n = han(body)
    np_ = len(paras)
    qp = sum(1 for p in paras if QUOTE_OPEN.search(p))
    return {
        "hanzi": n,
        "paras": np_,
        "para_mean": round1(n / np_) if np_ else 0.0,
        "quote_paras": qp,
        "quote_para_ratio": round1(qp / np_) if np_ else 0.0,
    }


def read_draft(path):
    with io.open(path, encoding="utf-8") as f:
        raw = f.read()
    # 正文文件：去掉标题行与 Markdown 表格/引用（细纲回填栏不该计入段数）
    lines = [ln for ln in raw.split("\n")
             if ln.strip() and not ln.lstrip().startswith(("#", ">", "|", "---"))]
    return "\n".join(lines)


# ---------------------------------------------------------------- 断段（段太肥时用）

SENT_END = re.compile(r"[^。！？]*[。！？]+[」』\u201d\u2019]?")


def _split_sents(par):
    out, pos = [], 0
    for m in SENT_END.finditer(par):
        seg = par[pos:m.end()]
        if seg.strip():
            out.append(seg)
        pos = m.end()
    if pos < len(par) and par[pos:].strip():
        out.append(par[pos:])
    return out


def reflow(text, cap=50):
    """只在**已有的句末标点**处断段，一个字、一个标点都不改。

    这是拆段的唯一安全做法。2026-10-20 实测：手工拆第 007 章时顺手把几处逗号改成句号，
    逗号/句号比 2.27→1.62、句长标准差 13.27→8.87、长句占比→0，四项判据一起崩。
    句长与标点是「句」层的量，拆段只该动「段」这一层。
    """
    head, body = [], []
    for ln in text.split("\n"):
        s = ln.strip()
        if not s:
            continue
        if s.startswith("#") and not body:
            head.append(s)
            continue
        body.append(s)
    out = []
    for par in body:
        sents = _split_sents(par)
        if len(sents) <= 1:
            out.append(par)
            continue
        cur = ""
        for s in sents:
            if not cur:
                cur = s
            elif han(cur) + han(s) <= cap:
                cur += s
            else:
                out.append(cur)
                cur = s
        if cur:
            out.append(cur)
    return head, out


# ---------------------------------------------------------------- 基准

def read_source_text(path):
    """稳健编码判定：BOM 优先 → utf-8 → gb18030 → utf-16，取汉字占比最高的那个。

    2026-10-27 修：原实现是 `io.open(source, encoding="utf-8-sig", errors="ignore")`，
    遇到 GB18030 的源书不报错、只把字节悄悄丢掉，切章结果退化成「1 章」，
    报错却写成「源书里没切出合规章节，检查章节标题格式」——把人引去改标题，
    而真正的原因是编码（天蚕土豆三书实测：1646 章的《斗破苍穹》切出 1 章）。
    **静默降级比报错更贵**，所以改成显式判编码。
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
        except UnicodeDecodeError:
            continue
        ratio = len(HAN.findall(t)) / float(len(t) or 1)
        if ratio > best_ratio:
            best, best_ratio = t, ratio
    if best is None:
        best = raw.decode("utf-8", "ignore")
    return best


def build(source, out, verbose=True):
    text = read_source_text(source)
    chapters = split_chapters(text)
    single = len(chapters) == 1
    if not chapters:
        # 2026-10-23：无章节标记的单篇（实测 3205 汉字的轻小说短篇）原本直接
        # `SystemExit("源书里没切出合规章节")`——把「这篇本来就没有章节」说成
        # 「标题格式不对」，用户会去改原文标题，而不该改。
        # 改成整篇当一章，并在基准里标 `single_chapter`，让下游知道「区间退化成一个点」。
        total = han(text)   # han() 直接返回汉字数，不要再套 len()
        if total >= NORM_LO:
            first = next((l.strip() for l in text.splitlines() if l.strip()), "")
            chapters = [(first, text)]
            single = True
        else:
            raise SystemExit("源书里没切出合规章节，且正文仅 %d 汉字（< %d）：单篇也凑不出一个合规章"
                             % (total, NORM_LO))
    rows = []
    for title, body in chapters:
        m = four_metrics(body)
        if NORM_LO <= m["hanzi"] <= NORM_HI:
            rows.append(m)
    if not rows:
        raise SystemExit("源书里没切出合规章节，检查章节标题格式（切出 %d 章，均不在 %d–%d 字区间）"
                         % (len(chapters), NORM_LO, NORM_HI))

    def band(key, lo_p=0.10, hi_p=0.90):
        xs = [r[key] for r in rows]
        return {
            "median": round1(pct(xs, 0.5)),
            "p10": round1(pct(xs, lo_p)),
            "p90": round1(pct(xs, hi_p)),
            "mean": round1(sum(xs) / len(xs)),
        }

    prof = {
        "schema": SCHEMA,
        "source": os.path.basename(source),
        "chapters_total": len(chapters),
        "chapters_used": len(rows),
        "hanzi": band("hanzi"),
        "paras": band("paras"),
        "para_mean": band("para_mean"),
        "quote_paras": band("quote_paras"),
        "quote_para_ratio": band("quote_para_ratio"),
        "note": ("四量基准由源书逐章实测得出：汉字数与段数决定篇幅，段均决定「段落肥瘦」，"
                 "引号段占比决定「对白是不是一句一段」。只纳入 %d–%d 字的章。" % (NORM_LO, NORM_HI)),
    }
    if single:
        # 单章源的 p10/p90 没有统计意义（同一个数），如实标注。
        # 两种成因要分开写：真的没有章节标记（单篇短篇） vs 有标记但只切出一章（单章书）。
        prof["single_chapter"] = True
        head = ("**源书只切出 1 章**" if CHAPTER.search(text) else "**源书无章节标记，整篇一章**")
        prof["note"] = (head + "：四量基准只有一个样本，p10/p90 恒等于中位，"
                        "只能当「这一章的篇幅」用，不能当作者章节间波动。写稿按中位对齐即可。")
    # 中枢：中位数，用于写前配额
    prof["quota"] = {
        "hanzi": int(prof["hanzi"]["median"]),
        "paras": int(prof["paras"]["median"]),
        "para_mean": prof["para_mean"]["median"],
        "quote_paras": int(prof["quote_paras"]["median"]),
        "quote_para_ratio": prof["quote_para_ratio"]["median"],
    }
    if out:
        os.makedirs(os.path.dirname(os.path.abspath(out)) or ".", exist_ok=True)
        with io.open(out, "w", encoding="utf-8") as f:
            json.dump(prof, f, ensure_ascii=False, indent=2)
    if verbose:
        print("篇幅基准已建立：%d 章纳入（共 %d 章）" % (len(rows), len(chapters)))
        print("  汉字   中位 %d  p10 %d  p90 %d"
              % (prof["hanzi"]["median"], prof["hanzi"]["p10"], prof["hanzi"]["p90"]))
        print("  段数   中位 %d  p10 %d  p90 %d"
              % (prof["paras"]["median"], prof["paras"]["p10"], prof["paras"]["p90"]))
        print("  段均   中位 %.1f  p10 %.1f  p90 %.1f"
              % (prof["para_mean"]["median"], prof["para_mean"]["p10"], prof["para_mean"]["p90"]))
        print("  引号段 中位 %d  p10 %d  p90 %d"
              % (prof["quote_paras"]["median"], prof["quote_paras"]["p10"], prof["quote_paras"]["p90"]))
        if out:
            print("  → %s" % out)
    return prof


def find_baseline(explicit=""):
    if explicit:
        return explicit if os.path.isfile(explicit) else ""
    here = os.path.dirname(os.path.abspath(__file__))
    pkg = os.path.dirname(here)
    cwd = os.getcwd()
    cands = [
        # 1) 脚本在包内「工具/」下运行（最常见）
        os.path.join(pkg, "作品", "作品-01", "篇幅基准.json"),
        os.path.join(pkg, "项目", "设定", "篇幅基准.json"),
        # 2) 脚本被复制到别处（如 skill 的 工具/）运行，但当前目录是包根
        os.path.join(cwd, "作品", "作品-01", "篇幅基准.json"),
        os.path.join(cwd, "项目", "设定", "篇幅基准.json"),
        # 3) 当前目录就是项目目录
        os.path.join(cwd, "设定", "篇幅基准.json"),
    ]
    for c in cands:
        if os.path.isfile(c):
            return c
    return ""


def load_baseline(path):
    with io.open(path, encoding="utf-8") as f:
        return json.load(f)


# ---------------------------------------------------------------- 判定

def infer_chapter(path):
    """从草稿文件名推章号：第001章.md → 1。推不出就返回 0。"""
    m = re.search(r"第\s*(\d+)\s*章", os.path.basename(path))
    return int(m.group(1)) if m else 0


def find_exempt(draft_path, root="", chapter=0):
    """读细纲里的「篇幅豁免：<理由>」。

    与 追踪校验.py 同口径、同一处来源（细纲），不是第二个口子。
    为什么篇幅校准也要认：INSTALL 的流程是**第一步跑篇幅校准**，若它不认豁免，
    开篇章会在这里被判 FAIL，买家根本走不到追踪校验那一步——两个工具对同一章
    给相反结论（实测：第 001 章，篇幅校准 FAIL / 追踪校验 WARN 可提交）。
    豁免只降级「汉字数」这一项，段数/段均/引号段该报警的一个都不放过。
    """
    ch = chapter or infer_chapter(draft_path)
    if not ch:
        return ""
    cands = []
    if root:
        cands.append(root)
    d = os.path.dirname(os.path.abspath(draft_path))
    cands.append(os.path.dirname(d))      # 项目/正文/第001章.md → 项目/
    cands.append(d)
    for r in cands:
        p = os.path.join(r, "大纲", "细纲_第%03d章.md" % ch)
        if not os.path.isfile(p):
            continue
        txt = io.open(p, encoding="utf-8", errors="ignore").read()
        # 与 追踪校验.py 同口径（2026-10-23 收紧）：只认声明式写法，
        # 表头「| 篇幅豁免 | 理由 |」与模板里的说明句都不算，占位符也不算。
        for ln in txt.split("\n"):
            s = ln.strip().lstrip("-*·•> ").strip()
            cells = [x.strip() for x in s.split("|") if x.strip()]
            if s.startswith("|") and cells and cells[0] == "篇幅豁免":
                reason = cells[-1] if len(cells) >= 2 else ""
            elif s.startswith("篇幅豁免"):
                reason = re.sub(r"^篇幅豁免\s*[:：]?", "", s).strip()
            else:
                continue
            reason = reason.replace("**", "").replace("`", "").strip()
            if (not reason) or reason in ("理由", "无") or "不申请" in reason \
                    or reason.upper().startswith("TODO") \
                    or len(re.findall(r"[\u4e00-\u9fff]", reason)) < 4:
                continue
            return reason[:120]
        return ""
    return ""


def judge(m, base, tol=0.05):
    """返回 (fails, warns, fixes)。fixes 是可直接执行的处方，不是空话。"""
    fails, warns, fixes = [], [], []
    q = base["quota"]
    h_lo, h_hi = base["hanzi"]["p10"], base["hanzi"]["p90"]
    p_lo, p_hi = base["paras"]["p10"], base["paras"]["p90"]
    m_lo, m_hi = base["para_mean"]["p10"], base["para_mean"]["p90"]
    qr_lo, qr_hi = base["quote_para_ratio"]["p10"], base["quote_para_ratio"]["p90"]

    n, np_, pm = m["hanzi"], m["paras"], m["para_mean"]
    qp, qr = m["quote_paras"], m["quote_para_ratio"]

    # 汉字：硬闸门用 ±5% 的边距，避免恰好压线反复抖动
    if n < h_lo * (1 - tol):
        fails.append("篇幅不足：%d 汉字 < 下限 %d（源书 p10）" % (n, int(h_lo)))
    elif n > h_hi * (1 + tol):
        fails.append("篇幅超限：%d 汉字 > 上限 %d（源书 p90）" % (n, int(h_hi)))
    elif n < h_lo or n > h_hi:
        warns.append("篇幅贴边：%d 汉字（区间 %d–%d）" % (n, int(h_lo), int(h_hi)))

    # 段数与段均是「形状量」，卡太死会让 0.1 字的差反复 FAIL；各留 3–4% 边距。
    if np_ < p_lo * 0.96:
        fails.append("段数不足：%d 段 < 下限 %d 段（源书 p10）" % (np_, int(p_lo)))
    elif np_ > p_hi:
        warns.append("段数偏多：%d 段 > 上限 %d 段" % (np_, int(p_hi)))
    if pm < m_lo * 0.97:
        fails.append("段落偏瘦：段均 %.1f 字 < 下限 %.1f" % (pm, m_lo))
    elif pm > m_hi * 1.03:
        fails.append("段落偏肥：段均 %.1f 字 > 上限 %.1f（段内塞了多件事，句子会被拉长）" % (pm, m_hi))
    if qr < qr_lo:
        warns.append("引号段偏少：%.2f < %.2f，对白可能不足以带节奏" % (qr, qr_lo))
    elif qr > qr_hi:
        warns.append("引号段偏多：%.2f > %.2f，检查是否「对白一句一段」" % (qr, qr_hi))

    # 处方：按「哪个量不达标」给不同动作，绝不笼统说「加内容」
    short = n < h_lo
    if short and np_ < p_lo:
        need = p_lo - np_
        fixes.append("缺的是「段」，不是「字」：补 %d–%d 段，每段 %.0f–%.0f 字（%d 段 × %.1f ≈ %d 字）。"
                     % (need, need + 3, q["para_mean"] - 3, q["para_mean"] + 3,
                        int(p_lo), q["para_mean"], int(p_lo * q["para_mean"])))
        fixes.append("补什么：一次对白来回（问一句、顶一句、旁人不接话），或一个「动作—反应」拆两段。"
                     "不要补环境描写，那会把段均拉过 %.0f 字。" % m_hi)
    elif short and pm < m_lo:
        fixes.append("段数够、每段太瘦：把相邻的两个动作段并成一段（并后仍 ≤ %.0f 字），"
                     "字数缺口靠「补一次对白来回」补，不要靠拉长句子。" % m_hi)
        need = int(h_lo) - n
        fixes.append("缺 %d 汉字 ≈ %d 段正常长度的段（每段 %.0f–%.0f 字）。"
                     % (need, max(1, round(need / q["para_mean"])), q["para_mean"] - 3, q["para_mean"] + 3))
    elif short:
        # 段数够、段均正常，仍偏短：唯一解释是场景节拍不够
        need = int(h_lo) - n
        fixes.append("段数与段均都在带内仍偏短 %d 字：本章场景节拍不够，不是句子问题。"
                     "回细纲补 1 个功能节拍（约 %.0f 字 / 3 段），再写。" % (need, need or q["para_mean"] * 3))
    if pm > m_hi * 1.03:
        fixes.append("段均 %.1f 超标：每段只做一件事。一句话含两个以上动作就拆开，"
                     "拆出来的段正好用来补段数。" % pm)
    if qr > qr_hi:
        fixes.append("引号段 %d / %d 段（%.2f）偏高：把纯对白的短段并回上一段叙述，"
                     "并段后段数会掉——必须同时补等量叙述段，否则字数跟着掉。这一条是「越改越短」的根源。"
                     % (qp, np_, qr))
    return fails, warns, fixes


def do_check(path, base, raw=False, exempt=""):
    text = read_draft(path)
    m = four_metrics(text)
    q = base["quota"]
    print("篇幅对账 · %s" % os.path.basename(path))
    print("  基准：%s（%d 章实测）" % (base.get("source", "?"), base.get("chapters_used", 0)))
    print()
    print("  量          实测      基准带          中位")
    print("  汉字数   %6d    %4d–%-4d      %4d" % (
        m["hanzi"], int(base["hanzi"]["p10"]), int(base["hanzi"]["p90"]), int(q["hanzi"])))
    print("  段数     %6d    %4d–%-4d      %4d" % (
        m["paras"], int(base["paras"]["p10"]), int(base["paras"]["p90"]), int(q["paras"])))
    print("  段均字数 %6.1f    %4.1f–%-4.1f      %4.1f" % (
        m["para_mean"], base["para_mean"]["p10"], base["para_mean"]["p90"], q["para_mean"]))
    print("  引号段   %6d    %4d–%-4d      %4d   （占比 %.2f）" % (
        m["quote_paras"], int(base["quote_paras"]["p10"]), int(base["quote_paras"]["p90"]),
        int(q["quote_paras"]), m["quote_para_ratio"]))
    print()
    gap = m["hanzi"] - int(q["hanzi"])
    print("  与中位差：%+d 汉字（约 %+.1f 个标准段）" % (gap, gap / max(1.0, q["para_mean"])))
    print()
    if raw:
        return 0
    fails, warns, fixes = judge(m, base)
    # 细纲声明了「篇幅豁免」→ 只把「篇幅」这一项降级为 WARN，理由原样打印。
    # 段数/段均/引号段不受豁免影响：那三项是形状问题，不是「开篇章信息量本来就大」。
    exempted = []
    if exempt:
        rest = []
        for x in fails:
            if x.startswith("篇幅"):
                exempted.append(x)
            else:
                rest.append(x)
        fails = rest
        for x in exempted:
            warns.insert(0, "%s（细纲已声明篇幅豁免：%s）" % (x, exempt))
        # 豁免后不必再给「补段」处方：那会把开篇章硬拽回窄带
        if exempted:
            fixes = [f for f in fixes if not f.startswith("缺的是「段」") and not f.startswith("缺 ")]
    for x in fails:
        print("[FAIL] " + x)
    for x in warns:
        print("[WARN] " + x)
    if fixes:
        print()
        print("处方：")
        for i, x in enumerate(fixes, 1):
            print("  %d. %s" % (i, x))
    print()
    if fails:
        print("结论：%d 项不达标。按处方改，改完重跑本工具。" % len(fails))
        return 1
    if exempted:
        print("结论：篇幅超带已按细纲豁免放行（%d 项降为 WARN），其余量在带内。" % len(exempted))
        print("      **豁免只对本章有效**，下一章细纲里不写就照常阻断。")
        return 0
    if warns:
        print("结论：四量在带内，%d 项贴边（可交，但别更贴）。" % len(warns))
        return 0
    print("结论：四量全在带内。")
    return 0


def do_plan(base):
    q = base["quota"]
    print("本章篇幅配额（写前贴进细纲）")
    print()
    print("| 量 | 目标 | 允许区间 |")
    print("|---|---:|---|")
    print("| 汉字数 | %d | %d–%d |" % (q["hanzi"], int(base["hanzi"]["p10"]), int(base["hanzi"]["p90"])))
    print("| 段数 | %d | %d–%d |" % (q["paras"], int(base["paras"]["p10"]), int(base["paras"]["p90"])))
    print("| 段均字数 | %.1f | %.1f–%.1f |" % (
        q["para_mean"], base["para_mean"]["p10"], base["para_mean"]["p90"]))
    print("| 引号段数 | %d | %d–%d |" % (
        q["quote_paras"], int(base["quote_paras"]["p10"]), int(base["quote_paras"]["p90"])))
    print()
    print("换算：%d 段 × %.1f 字 ≈ %d 汉字。少一段就是少 %.0f 字，"
          % (q["paras"], q["para_mean"], int(q["paras"] * q["para_mean"]), q["para_mean"]))
    print("所以「写够」= 写够 %d 个段落单元，而不是把句子写长。" % q["paras"])
    print()
    print("节拍表（细纲必填，段数之和 = %d）：" % q["paras"])
    print("| # | 节拍 | 功能 | 段数预算 | 字数预算 |")
    print("|---:|---|---|---:|---:|")
    for i, (name, fn_, share) in enumerate([
        ("进场面", "人物在做什么，先把日常底噪立住", 0.15),
        ("破口", "异常出现，主角注意到但不确定", 0.18),
        ("试探", "对白来回，信息不对称", 0.27),
        ("加压", "有人施压或条件变差", 0.22),
        ("定格", "停在一个动作上，不收情绪", 0.18),
    ], 1):
        p = max(2, int(round(q["paras"] * share)))
        print("| %d | %s | %s | %d | %d |" % (i, name, fn_, p, int(p * q["para_mean"])))
    print()
    print("（份额按源书节奏分配，可按本章功能调整；合计须等于配额，超了就是注水。）")
    return 0


def main():
    ap = argparse.ArgumentParser(description="篇幅四量校准：写前配额、写后对账")
    ap.add_argument("--build", action="store_true", help="从源书重建基准")
    ap.add_argument("--source", default="", help="源书 txt（--build 用）")
    ap.add_argument("--out", default="", help="输出路径（--build 的基准 json / --reflow 的新草稿）")
    ap.add_argument("--fp", default="", help="基准 json（默认自动找 作品/作品-01/篇幅基准.json）")
    ap.add_argument("--plan", action="store_true", help="打印本章配额与节拍表")
    ap.add_argument("--check", default="", help="对账：传草稿路径")
    ap.add_argument("--reflow", default="", help="段太肥时按句号重排段落（不改标点）：传草稿路径")
    ap.add_argument("--cap", type=int, default=50, help="--reflow 时每段字数上限（默认 50，落到段均 30 左右）")
    ap.add_argument("--raw", action="store_true", help="只报四量，不判定")
    ap.add_argument("--chapter", type=int, default=0,
                    help="章号（默认从草稿文件名「第NNN章」推断），用于读细纲里的篇幅豁免")
    ap.add_argument("--root", default="", help="项目根（默认从草稿路径推断：正文/ 的上一层）")
    ap.add_argument("--no-exempt", action="store_true",
                    help="忽略细纲里的篇幅豁免（审计用：想知道「不豁免的话到底超多少」）")
    ap.add_argument("--show", action="store_true", help="打印基准 json")
    args = ap.parse_args()

    if args.build:
        if not args.source:
            raise SystemExit("--build 需要 --source <源书.txt>")
        out = args.out or find_baseline() or os.path.join("作品", "作品-01", "篇幅基准.json")
        build(args.source, out)
        return 0

    path = find_baseline(args.fp)
    if not path:
        raise SystemExit("找不到 篇幅基准.json。先跑：\n"
                         "  python 工具/篇幅校准.py --build --source <源书.txt> "
                         "--out 作品/作品-01/篇幅基准.json")
    base = load_baseline(path)

    if args.show:
        print(json.dumps(base, ensure_ascii=False, indent=2))
        return 0
    if args.plan:
        return do_plan(base)

    # 稿子不存在时给一句话，不要抛堆栈（2026-10-23 实测：路径写错或还没写就跑了，
    # 买家看到的是 10 行 Traceback + FileNotFoundError，不知道该干什么）。
    for flag, _p in (("--check", args.check), ("--reflow", args.reflow)):
        if _p and not os.path.isfile(_p):
            sys.stderr.write("%s 指定的稿子不存在：%s\n" % (flag, _p))
            sys.stderr.write("  先把这一章写出来（见 项目/写第N章.md 第 0–5 步），再回来对账。\n")
            return 3

    if args.check:
        exempt = "" if args.no_exempt else find_exempt(args.check, args.root, args.chapter)
        return do_check(args.check, base, raw=args.raw, exempt=exempt)
    if args.reflow:
        src = args.reflow
        with io.open(src, encoding="utf-8") as f:
            text = f.read()
        head, body = reflow(text, args.cap)
        tot = sum(han(x) for x in body)
        print("断段（只按已有句末标点切，标点未改）：%d 段；汉字 %d；段均 %.1f"
              % (len(body), tot, tot / max(1, len(body))))
        dst = args.out or (os.path.splitext(src)[0] + ".reflow.md")
        with io.open(dst, "w", encoding="utf-8", newline="\n") as f:
            f.write(("\n".join(head) + "\n\n" if head else "") + "\n\n".join(body) + "\n")
        print("→ %s" % dst)
        print("下一步：对新稿跑 --check，再跑 文风审计.py 确认句层指标没被带歪。")
        return 0
    ap.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
