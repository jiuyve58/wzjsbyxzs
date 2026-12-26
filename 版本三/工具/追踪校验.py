#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""写后内容校验：查草稿与状态是否冲突。

与 文风审计.py 的分工：
  文风审计 = 像不像（句长、用词、必现词、防抄写）
  本脚本   = 对不对（六类冲突）

六类冲突（★ = 2026-10-20 新增，此前只查前四类且伏笔超期只告警不阻断）：
  A  读者提前揭晓   fact 的关键片段出现在正文，但按计划还没到揭晓章
  B  伏笔状态       6 态机；超期、状态与字段矛盾                              [阻断]
  C  未建档说话人   「名字 + 动作」命中但状态里没这个人                    [警告]
  D  篇幅四量       汉字数/段数/段均/引号段 偏离源书实测带                 [阻断]
  ★E 角色知情泄漏   角色说了/认出他在 knows 里没有的事                    [阻断]
  ★F 伏笔提前兑现   hook 的 reveal_keywords 命中，但没到应兑章            [阻断]

E 与 F 都需要状态里有可匹配的字段：
  E 用 characters.{id}.knows（存 fact id）＋ facts.{id}.text
  F 用 hooks[].reveal_keywords（人工填「答案会用到的那几个词」，不填则该项跳过并提示）

用法：
  python 工具/追踪校验.py --draft 项目/正文/第012章.md --chapter 12

退出码：
  0 = 无阻断问题（可能有警告）
  1 = 有阻断问题
  3 = 输入不合法
"""
from __future__ import annotations

import argparse
import io
import json
import os
import re
import sys

# 篇幅四量与 篇幅校准.py 共用同一套实现：两份代码各算一遍，迟早会算出两个答案。
_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)
import 篇幅校准 as LEN  # noqa: E402


_LEN_BASE_CACHE = []


def _len_base():
    """篇幅基准（源书逐章实测）。找不到就返回 None，退回旧的细纲判据。"""
    if _LEN_BASE_CACHE:
        return _LEN_BASE_CACHE[0]
    p = LEN.find_baseline()
    base = LEN.load_baseline(p) if p else None
    _LEN_BASE_CACHE.append(base)
    return base

CJK = re.compile(r"[\u4e00-\u9fff]")
SURNAME_CHARS = set("""赵钱孙李周吴郑王冯陈褚卫蒋沈韩杨朱秦尤许何吕施张孔曹严华金魏陶姜
谢邹喻柏窦章云苏潘葛范彭鲁韦马苗方俞任袁柳鲍史唐薛雷贺倪汤罗毕郝安常傅卞齐康伍余
顾孟平黄穆萧尹姚邵汪毛米贝明戴谈宋庞熊纪舒项祝董梁杜阮蓝闵席季麻强贾路娄江童颜郭
梅盛林钟徐邱骆高夏蔡田樊胡凌霍万卢莫房裘解应宗丁宣邓郁单杭洪包诸左石崔吉龚程邢裴
陆荣翁惠曲封靳段侯全班秋仲伊宫宁仇甘厉祖武符刘景詹束龙叶幸司黎薄印白蒲从鄂索咸赖
卓屠蒙池乔翟谭贡劳姬申扶冉雍桑桂牛寿通边燕冀浦尚农温庄晏柴瞿阎慕连茹艾鱼容向古易
慎戈廖庾居衡步都耿满弘匡国文寇广禄阙东欧沃利蔚越隆师巩聂晁勾敖融冷辛那简饶曾沙鞠""")


def project_root(arg):
    if arg:
        return os.path.abspath(arg)
    here = os.path.dirname(os.path.abspath(__file__))
    return os.path.join(os.path.dirname(here), "项目")


def load_state(root):
    p = os.path.join(root, "追踪", "状态.json")
    if not os.path.isfile(p):
        return None, p
    with io.open(p, encoding="utf-8") as f:
        return json.load(f), p


def parse_length_exempt(root, chapter):
    """从细纲里读「篇幅豁免：<理由>」。

    为什么需要它：开篇章天然超长（源书第 1 章 2787 汉字，全书中位 1759）。没有豁免口子，
    要么把开篇章硬砍成窄带（首章信息量不够，读者掉），要么去改判据（那就等于没有判据）。
    折中：**必须写在细纲里、必须带理由**，校验器把它降级为 WARN 并原样打印理由——
    看得见的例外，和偷偷放宽区间不是一回事。
    """
    p = os.path.join(root, "大纲", "细纲_第%03d章.md" % chapter)
    if not os.path.isfile(p):
        return ""
    txt = io.open(p, encoding="utf-8", errors="ignore").read()
    # 只认**声明式**写法（2026-10-23 收紧）：
    #   ① 表格行：首格恰好是「篇幅豁免」，理由在末格
    #   ② 正文行：以「篇幅豁免」开头，理由在冒号后
    # 旧写法是「哪行含这四个字就拿哪行」，实测两个坑：
    #   · 表头 `| 篇幅豁免 | 理由 |` 被读成理由「理由」→ 全章静默豁免；
    #   · 模板里那句「要豁免时写一行 篇幅豁免：…」的说明本身也被当成豁免。
    # 任一条成立，这条判据就变成常开的免死金牌。占位符（理由/不申请/TODO）一律不算。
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
                or reason.upper().startswith("TODO") or len(CJK.findall(reason)) < 4:
            continue
        return reason[:120]
    return ""


def parse_plan_words(root, chapter):
    """从细纲读字数范围，返回 (lo, hi) 或 None。"""
    p = os.path.join(root, "大纲", "细纲_第%03d章.md" % chapter)
    if not os.path.isfile(p):
        return None
    with io.open(p, encoding="utf-8") as f:
        text = f.read()
    m = re.search(r"字数范围[^|\n]*\|([^|\n]*)\|", text)
    if not m:
        return None
    nums = re.findall(r"\d{3,6}", m.group(1))
    if len(nums) >= 2:
        return int(nums[0]), int(nums[1])
    if len(nums) == 1:
        return int(nums[0]) // 2, int(nums[0]) * 2
    return None


def key_fragments(text, n=6):
    """把一条事实拆成可检索的片段：连续 n 个汉字。"""
    cj = "".join(CJK.findall(text))
    if len(cj) < 4:
        return []
    if len(cj) <= n:
        return [cj]
    return [cj[i:i + n] for i in range(0, max(1, len(cj) - n + 1), max(1, n // 2))]


# 认知动词：只有「角色名 + 认知动词 + 事实片段」三者同段才算知情泄漏。
# 「看见/听见」故意不收：周砚看见尸体是常态，收进来会把正常叙述全判成泄漏。
HOOK_STATES = ("setup", "hinted", "pending_payoff", "paid_off", "failed")

KNOW_VERBS = ("知道", "晓得", "发现", "认出", "认得", "想起", "记得", "明白",
              "意识到", "猜到", "听出", "看出", "见过", "听说", "了解", "确信")


def paragraphs(text):
    """按空行与换行切段（正文一段一行，空行分段）。"""
    out = []
    for blk in re.split(r"\n\s*\n", text):
        for ln in blk.split("\n"):
            ln = ln.strip()
            if ln:
                out.append(ln)
    return out


def frag4(text):
    """4 字滑窗片段（步长 1，必须全量）。

    事实片段用 6 字时，「栖霞巷那栋楼」这种台词对不上「三天前栖霞巷那边」——
    但 4 字片段能对上「栖霞巷那」。步长若取 2，会因奇偶错位漏掉「栖霞巷那」
    （它落在下标 1–5，而步长 2 只取 0–4、2–6），实测正是这样漏掉了一整类泄漏。
    误报由「角色名 + 认知动词」两道前提压住。
    """
    cj = "".join(CJK.findall(text))
    if len(cj) < 4:
        return []
    if len(cj) == 4:
        return [cj]
    return [cj[i:i + 4] for i in range(0, len(cj) - 3)]


def main(argv=None):
    ap = argparse.ArgumentParser(description="写后内容校验")
    ap.add_argument("--draft", required=True, help="草稿路径")
    ap.add_argument("--chapter", type=int, required=True, help="本章章号")
    ap.add_argument("--root", help="项目目录（默认按脚本位置推断）")
    args = ap.parse_args(argv)

    root = project_root(args.root)
    if not os.path.isfile(args.draft):
        sys.stderr.write("找不到草稿：%s\n" % args.draft)
        return 3
    state, sp = load_state(root)
    if state is None:
        sys.stderr.write("找不到状态文件：%s（先跑 项目初始化.py）\n" % sp)
        return 3

    with io.open(args.draft, encoding="utf-8") as f:
        draft = f.read()
    cjk_n = len(CJK.findall(draft))

    hard, soft = [], []

    # ---- A 提前揭晓：草稿出现了读者还不该知道的事实
    facts = state.get("facts") or {}
    for fid, v in facts.items():
        revealed = int(v.get("revealed_to_reader_chapter") or 0)
        if revealed and revealed <= args.chapter:
            continue                     # 已揭晓，正常
        if not revealed and v.get("due_reveal_chapter"):
            if int(v["due_reveal_chapter"]) <= args.chapter:
                continue
        frags = key_fragments(v.get("text", ""))
        hit = [fr for fr in frags if fr and fr in draft]
        if hit:
            hard.append("疑似提前揭晓 %s：草稿含「%s」的原文片段「%s」，但该事实按计划第 %s 章才揭晓"
                        % (fid, v.get("text", "")[:18],
                           hit[0], revealed or v.get("due_reveal_chapter") or "未定"))

    # ---- E 角色知情泄漏：knows 里没有的事，角色不能说
    # 三前提同段共现才报：① 角色名 ② 认知动词 ③ 该事实的 4 字片段。
    # 单靠「角色名 + 认知动词」会把「周砚看见尸体」这类正常叙述全打成泄漏。
    chars = state.get("characters") or {}
    name2id = {}
    for cid, c in chars.items():
        if c.get("name"):
            name2id[c["name"]] = cid
        for a in (c.get("aliases") or []):
            if a.get("name"):
                name2id[a["name"]] = cid
    paras = paragraphs(draft)
    seen_leak = set()
    for pid, pv in (facts or {}).items():
        frags = frag4(pv.get("text", ""))
        if not frags:
            continue
        for pi, para in enumerate(paras):
            if not any(v in para for v in KNOW_VERBS):
                continue
            who = [nm for nm in name2id if nm in para]
            if not who:
                continue
            hitf = [fr for fr in frags if fr in para]
            if not hitf:
                continue
            for nm in who:
                cid = name2id[nm]
                if pid in (chars[cid].get("knows") or []):
                    continue
                if (cid, pid) in seen_leak:
                    continue
                seen_leak.add((cid, pid))
                hard.append("角色知情泄漏（%s）：第 %d 段提到「%s」，但 %s 的 knows 里没有 %s——"
                            "要么改掉这句，要么确认他确实知道后把 %s 加进 knows 再提交"
                            % (nm, pi + 1, hitf[0], nm, pid, pid))

    # ---- F 伏笔提前兑现：答案词先出现了，但还没到应兑章
    no_kw = []
    for h in (state.get("hooks") or []):
        if h.get("paid_chapter"):
            continue
        due = int(h.get("due_chapter") or 0)
        kws = [k for k in (h.get("reveal_keywords") or []) if k and k.strip()]
        if not kws:
            no_kw.append(h)
            continue
        if due and args.chapter >= due:
            continue                     # 到点了，本章兑不兑由细纲决定
        hit = [k for k in kws if k in draft]
        if len(hit) >= 2 or (len(kws) == 1 and hit):
            hard.append("伏笔提前兑现 %s（%s）：正文出现答案词「%s」，但它的应兑章是第 %d 章，"
                        "本章才第 %d 章——要么删掉这个答案，要么把 due_chapter 改成 %d"
                        % (h.get("id", "?"), (h.get("text") or "")[:16],
                           "」「".join(hit[:3]), due, args.chapter, args.chapter))

    # ---- B 伏笔状态（6 态：超期阻断 + 状态与字段矛盾阻断）
    # 存储态 5 个：setup / hinted / pending_payoff / paid_off / failed
    # overdue 是派生态（due 已过仍没兑），不手填，由本章章号算出。
    for h in (state.get("hooks") or []):
        hid = h.get("id", "?")
        st = h.get("status") or ("paid_off" if h.get("paid_chapter") else "pending_payoff")
        due = int(h.get("due_chapter") or 0)
        if st not in HOOK_STATES:
            hard.append("伏笔状态非法 %s：「%s」不在 %s 里"
                        % (hid, st, " / ".join(HOOK_STATES)))
            continue
        if st == "paid_off":
            if not h.get("paid_chapter"):
                hard.append("伏笔状态矛盾 %s：status=paid_off，但没有 paid_chapter——"
                            "要么补上兑现在第几章，要么把状态改回 pending_payoff" % hid)
            continue
        if st == "failed":
            if not (h.get("failed_reason") or "").strip():
                soft.append("伏笔判废未写原因 %s：%s——在 failed_reason 里写清为什么这条线不兑了"
                            % (hid, (h.get("text") or "?")[:18]))
            continue
        if due and due < args.chapter:
            hard.append("伏笔超期 %s（%s，当前状态 %s）：应兑第 %d 章，本章第 %d 章——"
                        "本章兑掉，或判 failed 并写原因"
                        % (hid, (h.get("text") or "?")[:16], st, due, args.chapter))
        elif st == "setup" and h.get("planted_chapter") \
                and args.chapter - int(h["planted_chapter"]) >= 10:
            soft.append("伏笔 %s 埋了 10 章仍是「已埋设」（一次没提示过）——"
                        "要么在本章给一次 hinted，要么准备判废" % hid)

    # ---- C 未建档角色的台词（粗查：引号前后出现的人名不在状态里）
    known = set()
    for c in (state.get("characters") or {}).values():
        if c.get("name"):
            known.add(c["name"])
        for a in (c.get("aliases") or []):
            if a.get("name"):
                known.add(a["name"])
    # 只认「姓氏开头 + 双字动作词」，与 写后回写.py 同一套判据。
    # 单字动作（说/问/道/笑/喊）会把「一卷白布说」「了人家要问」整段吞成名字，
    # 制造一屏假警告——假警告多了，真警告就没人看了。
    # 先把已建档的名字挖成占位符：否则「老陈摇了摇头」会被切成「陈摇了」，
    # 每章都报一个人名误判（实测第 002 章就中了一次）。
    masked = draft
    for _nm in sorted(known, key=len, reverse=True):
        if _nm:
            masked = masked.replace(_nm, "〇" * len(_nm))
    said = set(re.findall(
        r"([\u4e00-\u9fff]{2,3})(?=说道|开口|问道|笑道|冷笑|抬头|低头|转身|点头|摇头|叹气|皱眉)",
        masked))
    strangers = sorted(x for x in said
                       if x not in known and x[0] in SURNAME_CHARS)
    # 只提示，不阻断：可能是叙述句而非人名
    if strangers:
        soft.append("以下词疑似说话人但未在 状态.json 建档，请确认是否漏建角色：%s"
                    % "、".join(strangers[:8]))

    # ---- D 篇幅四量
    # 判据不取细纲。细纲是本项目自己写的，写短了就把区间改宽——2026-10-20 实际发生过：
    # 第 008 章 1418 字，我把细纲区间从 2400–3200 改成 1400–3200 让它过关。
    # 判据一旦由被考核对象自己定，它就不是判据。所以这里只认 篇幅基准.json（源书逐章实测）。
    rng = parse_plan_words(root, args.chapter)
    base = _len_base()
    if base:
        m = LEN.four_metrics(LEN.read_draft(args.draft))
        f4, w4, fixes4 = LEN.judge(m, base)
        exempt = parse_length_exempt(root, args.chapter)
        for x in f4:
            if exempt:
                soft.append("篇幅·%s（细纲已声明篇幅豁免：%s）" % (x, exempt))
            else:
                hard.append("篇幅·" + x)
        for x in w4:
            soft.append("篇幅·" + x)
        if fixes4:
            soft.append("篇幅处方：" + "；".join(fixes4))
        # 细纲区间若比源书带还宽，说明它被改松了——只提示，不改判（判据已在上面生效）
        if rng:
            lo, hi = rng
            b_lo, b_hi = int(base["hanzi"]["p10"]), int(base["hanzi"]["p90"])
            if lo < b_lo * 0.95 or hi > b_hi * 1.05:
                soft.append("细纲字数区间 %d–%d 宽于源书实测带 %d–%d：区间被放松了。"
                            "判据以源书带为准，请把细纲改回窄带（否则下一章还会写短）"
                            % (lo, hi, b_lo, b_hi))
    elif rng:
        # 没有基准时退回旧逻辑：只对细纲区间做 ±20% 容差
        lo, hi = rng
        if cjk_n < lo * 0.8 or cjk_n > hi * 1.2:
            hard.append("字数严重偏离细纲：实测 %d 汉字，细纲范围 %d–%d（±20%% 容差）"
                        % (cjk_n, lo, hi))
        elif cjk_n < lo or cjk_n > hi:
            soft.append("字数略偏离：实测 %d，细纲 %d–%d" % (cjk_n, lo, hi))
    else:
        soft.append("未找到 篇幅基准.json，也未读到细纲字数范围：篇幅未受校验。"
                    "先跑 篇幅校准.py --build 建立基准")

    # ---- 输出
    if no_kw:
        soft.append("有 %d 条在途伏笔没填 reveal_keywords，无法检查是否提前兑现（%s）——"
                    "在 状态.json 的 hooks 里补上「答案会用到的那几个词」"
                    % (len(no_kw), "、".join((h.get("id") or "?") for h in no_kw[:6])))
    print("追踪校验 · 第 %03d 章 · %d 汉字" % (args.chapter, cjk_n))
    print("  状态 revision %s · 角色 %d · 事实 %d · 伏笔 %d"
          % (state.get("revision", 0), len(state.get("characters") or {}),
             len(facts), len(state.get("hooks") or [])))
    print()
    if not hard and not soft:
        print("结论：无冲突。")
        return 0
    for x in hard:
        print("[FAIL] " + x)
    for x in soft:
        print("[WARN] " + x)
    print()
    if hard:
        print("结论：%d 项阻断 + %d 项警告。阻断项必须改，否则正文与状态冲突。"
              % (len(hard), len(soft)))
        return 1
    print("结论：%d 项警告，无阻断。可提交。" % len(soft))
    return 0


if __name__ == "__main__":
    sys.exit(main())
