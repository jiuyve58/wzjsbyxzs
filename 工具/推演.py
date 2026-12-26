#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""推演：把「设定八台阶 + 大纲五台阶」从文档变成可执行的检查节点。

为什么需要这个工具：
  台阶写在 md 里，读着像方法，跑起来还是靠人记——
  少跑一阶没人知道，跑歪了也没人报。
  本工具把 13 个台阶变成 13 个节点：每阶给**输入 → 输出 → 判据 → 当前状态 → 缺什么怎么补**。
  能在机器上算的（卷划分、能力节奏、地点树、硬规则清单）直接算出来给你复制；
  算不出的（够不够荒诞、自不自洽）生成问句，标 `人工`，不假装通过。

两类节点：
  自动  —— 判据是数或结构，机器能给 PASS / FAIL
  人工  —— 判据是审美或判断，机器只生成问句，标 `待判`

退出码：0 = 无阻断（可能有 TODO）｜1 = 有 FAIL｜3 = 输入缺失

用法：
  python 工具/推演.py
  python 工具/推演.py --out 项目/_推演报告.md
"""
from __future__ import annotations

import argparse
import io
import json
import os
import re
import sys

CJK = re.compile(r"[\u4e00-\u9fff]")
RANGE = re.compile(r"(\d{3,4})\s*[–\-~—]\s*(\d{3,4})")
VOL_ROW = re.compile(r"^\|\s*第\s*(\d{1,2})\s*卷\s*([^|]*)\|\s*(\d{3,4})\s*[–\-~—]\s*(\d{3,4})\s*\|(.*)$")

PASS, FAIL, TODO, MANUAL, WARN = "PASS", "FAIL", "TODO", "待判", "WARN"
MARK = {PASS: "✅", FAIL: "❌", TODO: "⬜", MANUAL: "🔍", WARN: "⚠️"}

BAN_WORDS = ("成长", "逆袭", "守护", "变强", "称霸", "崛起")
CONFLICT_PARTS = {
    "谁": ("他", "她", "主角", "一个"),
    "为了什么": ("为了", "想", "要", "得", "必须"),
    "不得不做什么": ("不得不", "只能", "被迫", "必须", "要么", "代价是", "最后"),
    "代价是什么": ("代价", "换来", "失去", "付出", "否则"),
}


# ---------------------------------------------------------------- 读

def project_root(arg):
    if arg:
        return os.path.abspath(arg)
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load_json(path, default=None):
    if not os.path.exists(path):
        return default
    with io.open(path, encoding="utf-8") as f:
        return json.load(f)


def read_text(path):
    if not os.path.exists(path):
        return ""
    with io.open(path, encoding="utf-8") as f:
        return f.read()


def val_of(item):
    return item.get("value") if isinstance(item, dict) else item


def is_blank(v):
    if v is None:
        return True
    if isinstance(v, str):
        return not v.strip()
    if isinstance(v, dict):
        return not any(str(x).strip() for x in v.values())
    return False


def table_rows(md, header_kw):
    """取 md 里某一节下的表格数据行。

    表头的判法：分隔行（|---|）**上面**那一行才是表头，通用地丢掉；
    不能靠「第一列是不是『卷』」猜——弧光表的表头第一列是「阶段」。
    """
    out, on, pending, seen_sep = [], False, None, False
    for ln in md.split("\n"):
        s = ln.strip()
        if s.startswith("## "):
            on, pending, seen_sep = (header_kw in s), None, False
            continue
        if not on or not s.startswith("|"):
            continue
        if re.match(r"^\|[\s:\-|]+\|$", s):
            pending = None          # 分隔行：把待定的表头丢掉
            seen_sep = True
            continue
        cells = [c.strip() for c in s.strip("|").split("|")]
        if not seen_sep:
            pending = cells          # 还没到分隔行，这行是表头
            continue
        out.append(cells)
    return out


# ---------------------------------------------------------------- 节点容器

class Node:
    def __init__(self, sid, title, inp, outp, criterion, auto=True):
        self.sid, self.title = sid, title
        self.inp, self.outp = inp, outp
        self.criterion, self.auto = criterion, auto
        self.level = PASS
        self.msgs = []      # (level, text)
        self.derive = ""    # 可直接复制的产物（markdown 片段）

    def set(self, level, text):
        order = {FAIL: 0, WARN: 1, TODO: 2, MANUAL: 3, PASS: 4}
        self.msgs.append((level, text))
        if order[level] < order[self.level]:
            self.level = level

    def ok(self, text):
        self.set(PASS, text)

    def fail(self, text):
        self.set(FAIL, text)

    def todo(self, text):
        self.set(TODO, text)

    def manual(self, text):
        self.set(MANUAL, text)

    def warn(self, text):
        self.set(WARN, text)


# ---------------------------------------------------------------- 设定八台阶

def setting_nodes(seed, setting, ctx):
    rules = setting.get("rules") or []
    abil = setting.get("abilities") or []
    locs = setting.get("locations") or []
    facs = setting.get("factions") or []
    hard = [r for r in rules if (r.get("type") or "") == "hard"]
    # 三类硬规则，靠 kind 字段区分（没写的按文本猜，猜不准就如实标出来）：
    #   law  铁律 —— 世界的物理法则，删一条另外两条会崩（S3 只数这一种）
    #   rule 行规 —— 「所有人都照做、谁也不改」的那条（S2 从那里面挑）
    #   ban  禁令 —— 写作禁令，防写歪，不参与世界观互锁
    def kind(r):
        if r.get("kind"):
            return r["kind"]
        return "ban" if re.search(r"不能|不得|不许|不出现|禁止", r.get("text") or "") else "law"
    laws = [r for r in hard if kind(r) == "law"]
    bans = [r for r in hard if kind(r) == "ban"]
    regs = [r for r in hard if kind(r) == "rule"]

    ns = []

    # ---- S1 职业 → 行规
    n = Node("S1", "职业 → 行规",
             "种子.主角设定.日常动作",
             "3–5 条世界规则，每条落在「他每天要做的动作」上",
             "每条写成「动作 + 期限或数量」；写不出动作的是氛围，不是规则")
    act = ""
    p = val_of((seed.get("layer1") or {}).get("主角设定")) or {}
    if isinstance(p, dict):
        act = str(p.get("日常动作") or "")
    if not act:
        n.fail("种子里没有「日常动作」，第一阶就没有输入。先跑 工具/立书.py 把主角五项填满。")
    else:
        n.ok("输入：%s" % act)

    if len(hard) < 3:
        n.fail("hard 规则只有 %d 条（含禁令 %d 条），撑不起一个世界。至少 3 条铁律。"
               % (len(hard), len(bans)))
    else:
        n.ok("%d 条 hard（铁律 %d ／ 行规 %d ／ 禁令 %d）"
             % (len(hard), len(laws), len(regs), len(bans)))
    # 每条铁律/行规是否含期限或数量（禁令不参与，它管的是别写什么）
    measurable = laws + regs
    measured = [r for r in measurable
                if re.search(r"\d|每|期限|一次|一天|九次|永不|逐", r.get("text") or "")]
    if measurable and len(measured) < len(measurable):
        n.todo("有 %d／%d 条铁律或行规读不出「期限或数量」。行规必须能被数："
               "「看一次淡一分」能数，「代价很大」不能数。"
               % (len(measurable) - len(measured), len(measurable)))
    ns.append(n)

    # ---- S2 最不讲理的一条
    n = Node("S2", "挑出最不讲理的那一条",
             "S1 的行规",
             "一条「所有人都照做、谁也不改」的规矩",
             "必须能回答「为什么没人改」，答案不能是「坏人拦着」，也不能是「大家都怕」")
    absurd = [r for r in hard if r.get("absurd")]
    if not absurd:
        cand = (regs or laws or [None])[0]
        n.todo("`设定.json` 里没有一条规则标了 `absurd: true`——这一阶没跑。"
               "挑一条（建议 %s「%s」），补两个字段：\n"
               "```json\n{\"absurd\": true, \"why_not_changed\": \"改了要担什么责、"
               "重查哪些历史记录——写具体，别写『因为大家都怕』\"}\n```"
               % (cand.get("id", "r?") if cand else "r?",
                  ((cand or {}).get("text") or "")[:24]))
    else:
        for r in absurd:
            why = (r.get("why_not_changed") or "").strip()
            if not why:
                n.todo("r「%s」标了 absurd，但没写 `why_not_changed`——"
                       "这一格是全书动机的根，空着等于没推。" % (r.get("text") or "")[:20])
            elif re.search(r"怕|害怕|恐惧|坏人|有人拦", why) and not re.search(r"重查|担责|责任|追责|复核", why):
                n.fail("r「%s」的 `why_not_changed` 是情绪不是制度：「%s」。"
                       "要写清「改了要付什么代价」，不是「大家不敢」。"
                       % ((r.get("text") or "")[:18], why[:40]))
            else:
                n.ok("r「%s」：%s" % ((r.get("text") or "")[:18], why[:50]))
    ns.append(n)

    # ---- S3 三条铁律互锁
    n = Node("S3", "三条铁律互锁",
             "S2 那条",
             "3 条互相约束的硬规则",
             "**删掉任一条，另外两条会崩**——做不到就是三句并列的口号")
    if len(laws) < 3:
        n.fail("铁律只有 %d 条，凑不出互锁（要 3 条）。" % len(laws))
    elif len(laws) > 5:
        n.warn("铁律 %d 条，多了。读者记不住三条以上，且很难互锁。" % len(laws))
    else:
        n.ok("铁律 %d 条：%s" % (len(laws), " ／ ".join((r.get("text") or "")[:10] for r in laws)))
    missing = [r for r in laws if not (r.get("breaks_if_removed") or "").strip()]
    if missing:
        n.todo("有 %d 条铁律没写 `breaks_if_removed`——互锁是这一阶唯一的判据，"
               "不写就等于没验。给每条补一句：「删掉它，另外哪条会崩」。"
               % len(missing))
    else:
        n.ok("每条都写了「删了会崩哪条」")
    ns.append(n)

    # ---- S4 能力代价
    n = Node("S4", "铁律 → 能力代价",
             "S3 的铁律",
             "能力的代价：可计量、指向主角自己",
             "算不出「还剩几次」的是形容词，不是代价")
    if not abil:
        n.fail("`设定.json` 没有 abilities，主角没有可计量的代价。")
    for a in abil:
        name = a.get("name") or a.get("id")
        tot = a.get("total")
        seed_cost = a.get("cost_steps")
        # 一次性能力（爆点）不需要时长和每日次数——它只用一次。
        # 拿「缺 duration_sec」去判它是错的判据，会把合规的能力判成不合格。
        need = ("total", "cost") if a.get("once") else ("duration_sec", "per_day", "total", "cost")
        lacks = [k for k in need if a.get(k) in (None, "", 0)]
        if lacks:
            n.fail("%s 缺 %s——代价不可计量，正文里写「他感觉很累」就算合规。"
                   % (name, "、".join(lacks)))
            continue
        if a.get("once"):
            n.ok("%s：一次性（%s 次），代价「%s」" % (name, tot, a.get("cost")))
        elif isinstance(seed_cost, list) and seed_cost:
            if seed_cost[-1] != tot:
                n.fail("%s 的 cost_steps 末项是 %s，但 total 是 %s——"
                       "档位和总次数对不上，第 %s 次用完之后没有代价可付。"
                       % (name, seed_cost[-1], tot, seed_cost[-1]))
            elif seed_cost != sorted(seed_cost):
                n.fail("%s 的 cost_steps 不是递增：%s。代价必须越来越重。" % (name, seed_cost))
            else:
                n.ok("%s：%d 次，代价分 %d 档，末档＝总量" % (name, tot, len(seed_cost)))
        else:
            n.todo("%s 有 total 但没写 `cost_steps`（第几次开始变重）。"
                   "不写，读者感觉不到「快到极限了」。" % name)
    ns.append(n)

    # ---- S5 层级
    n = Node("S5", "代价 → 层级",
             "S4 的代价",
             "3–5 层，每层解锁一件事、加一档代价",
             "层级名必须是世界原生词；一个外来词，读者就要多记一次")
    layers = []
    tiers = setting.get("tiers") or []
    if tiers:
        # 正解：设定里有一张顶层层级表，每层带名字、解锁什么、加哪一档代价
        layers = [str(t.get("name") or t.get("id") or t) for t in tiers]
        lacks = [t for t in tiers if not (t.get("unlock") or "").strip()]
        if lacks:
            n.todo("有 %d 层没写 `unlock`（这一层新解锁的一件事）：%s。"
                   "层级只是名字的话，读者感觉不到「升级」。"
                   % (len(lacks), "、".join(str(t.get("name") or "?") for t in lacks)))
    else:
        seen = []
        for a in abil:
            lay = a.get("layer")
            if lay not in (None, "") and str(lay) not in seen:
                seen.append(str(lay))
        layers = seen
    if not layers:
        n.todo("能力没写层级。三九的做法是「编号化 + 分层」（`能力机制-001`）——"
               "本书的三层是「持证可见 / 复检可见 / 封存可见」，补进 abilities[].tiers。")
    elif len(layers) < 3:
        n.todo("层级只有 %d 层（%s）。三层是下限，两层撑不起「每次用都更贵」。" % (len(layers), "／".join(layers)))
    elif len(layers) > 5:
        n.warn("层级 %d 层，多了。读者记不住。" % len(layers))
    else:
        n.ok("%d 层：%s" % (len(layers), "／".join(layers)))
    ns.append(n)

    # ---- S6 地点
    n = Node("S6", "规则 → 地点",
             "S3/S4 的规则",
             "5–7 个地点，每个只担一件事",
             "删掉它，哪一章写不了？答不出就删")
    scen = [l for l in locs if l.get("parent")]
    root = [l for l in locs if not l.get("parent")]
    if not (5 <= len(scen) <= 7):
        n.warn("场景地点 %d 个（不含城市根），建议 5–7 个。%s"
               % (len(scen), "太少，事件会挤在同一处" if len(scen) < 5 else "太多，读者记不住"))
    else:
        n.ok("%d 个场景地点，1 个城市根" % len(scen))
    noduty = [l for l in scen if not (l.get("duty") or "").strip()]
    if noduty:
        n.todo("有 %d 个地点没写 `duty`（它担哪件事）：%s。\n"
               "判据是「删掉它，哪一章写不了」。写不出，说明这个地点是装饰。\n"
               "补法（写进 设定.json 的 locations[]）：\n"
               "```json\n{\"id\": \"%s\", \"duty\": \"只在这里发生的事——一句话\"}\n```"
               % (len(noduty), "、".join(l.get("name", "?") for l in noduty[:5]),
                  noduty[0].get("id", "loc_00X")))
    else:
        n.ok("每个地点都写了它担的那件事")
    if len(root) > 1:
        n.fail("地点树有 %d 个根（%s）。树只能有一个根，否则不构成一个世界。"
               % (len(root), "、".join(l.get("name", "?") for l in root)))
    ns.append(n)

    # ---- S7 组织
    n = Node("S7", "地点 → 组织",
             "S6 的地点",
             "2–3 个组织，只给文书、期限、签批链",
             "组织里不能有一个人「见过异常」——有的话，制度就该被查穿了")
    if not (2 <= len(facs) <= 3):
        n.warn("组织 %d 个，建议 2–3 个。" % len(facs))
    else:
        n.ok("%d 个组织：%s" % (len(facs), "、".join(f.get("name", "?") for f in facs)))
    lack_f = [f for f in facs if not (f.get("documents") or f.get("deadline") or f.get("approval"))]
    if lack_f:
        n.todo("有 %d 个组织没写「文书 / 期限 / 签批」三件里任何一件：%s。\n"
               "只写名字的组织是背景板；写清「它出什么表、多久一次、谁签字」，它才开始咬人。\n"
               "补法：\n```json\n{\"id\": \"%s\", \"documents\": [\"月度签收单\", \"复核表\"], "
               "\"deadline\": \"每月十五号\", \"approval\": \"科员→科长→分管\"}\n```"
               % (len(lack_f), "、".join(f.get("name", "?") for f in lack_f),
                  lack_f[0].get("id", "fac_00X")))
    else:
        n.ok("每个组织都给了文书 / 期限 / 签批")
    ns.append(n)

    # ---- S8 自检（默认人工；写进 setting.self_check 后机器只认「有没有答」，不判答得对不对）
    n = Node("S8", "三条自检", "S1–S7 的产物",
             "能自证 / 会惩罚主角 / 删了会崩",
             "这三条是审美与判断：机器只验「有没有答」，答案本身要人写", auto=False)
    sc = setting.get("self_check") or {}
    Q = [
        ("can_explain_by_paperwork",
         "① **能自证**：这个世界的异常，能不能只用「手续」解释一遍，不用鬼神？"
         "（不能用鬼神解释，就落回怪谈了）"),
        ("punishes_protagonist",
         "② **会惩罚主角**：他每用一次能力，世界有没有具体地找他一次麻烦？"
         "具体到「谁来找他、要什么、几天内」——写不出就是没有惩罚。"),
    ]
    for key, q in Q:
        ans = str(sc.get(key) or "").strip()
        if ans:
            n.ok("%s → %s" % (q.split("：")[0].replace("**", ""), ans[:60]))
        else:
            n.manual(q)
    brk = str(sc.get("removing_law_breaks") or "").strip()
    if brk:
        n.ok("③ 删了会崩 → %s" % brk[:60])
    elif all((r.get("breaks_if_removed") or "").strip() for r in laws):
        n.ok("③ 删了会崩 → 三条铁律的 `breaks_if_removed` 都写了（见 S3）")
    else:
        names = "」「".join((r.get("text") or "")[:16] for r in laws[:2]) or "每条铁律"
        n.manual("③ **删了会崩**：把「%s」逐条删掉，故事还成立吗？"
                 "成立说明它是装饰，只有删了会崩的才算铁律。" % names)
    ns.append(n)
    return ns


# ---------------------------------------------------------------- 大纲五台阶

def outline_nodes(seed, setting, state, outline_md, ctx):
    ns = []
    chapters = ctx.get("chapters") or 0
    vols = ctx.get("vols") or []

    # ---- O1 故事核
    n = Node("O1", "故事核", "种子.核心冲突",
             "一句话：谁 + 为了什么 + 不得不做什么 + 代价是什么",
             "四要素缺一退回；出现 成长/逆袭/守护/变强/称霸 直接判不合格")
    core = str(val_of((seed.get("layer1") or {}).get("核心冲突")) or "")
    if not core:
        n.fail("种子里核心冲突空着。")
    else:
        miss = [k for k, ws in CONFLICT_PARTS.items() if not any(w in core for w in ws)]
        hit = [w for w in BAN_WORDS if w in core]
        if miss:
            n.fail("缺要素：%s" % "、".join(miss))
        if hit:
            n.fail("出现禁词：%s" % "、".join(hit))
        if not miss and not hit:
            n.ok("四要素齐，无禁词")
    # 大纲里的故事核必须与种子一致（不能一处说 A、一处说 B）
    sec = re.search(r"##\s*一、故事核[^\n]*\n+(.+?)(?:\n\n|\n\*\*)", outline_md, re.S)
    if sec:
        body = sec.group(1).replace("\n", "")
        if core and CJK.findall(body) and CJK.findall(core):
            # 粗比对：种子里的关键动作词是否出现在大纲故事核里
            key = [w for w in ("签收", "台账", "注销", "证明", "淡") if w in core]
            miss_key = [w for w in key if w not in body]
            if miss_key:
                n.warn("大纲里的故事核和种子对不上，缺这些词：%s——"
                       "两处说法必须一致，否则卷纲会照着另一版走。" % "、".join(miss_key))
            else:
                n.ok("大纲故事核与种子一致")
    else:
        n.todo("大纲第一节没找到故事核段落。")
    ns.append(n)

    # ---- O2 三问
    n = Node("O2", "三问互锁", "主角的职业",
             "wants / fears / cannot_admit，三格互锁",
             "推法：职业 → 这行的灾（fears）→ 摁住灾的动作（wants）→ 端上这碗饭的代价（cannot_admit）")
    ch = (state.get("characters") or {}).get("char_001") or {}
    slots = {"wants": "要什么", "fears": "怕什么", "cannot_admit": "不能承认什么"}
    empty = [cn for k, cn in slots.items() if is_blank(ch.get(k))]
    if empty:
        n.fail("状态里 char_001 缺 %s——三问不全，主角没有心脏，正文会写成事件流水。"
               % "、".join(empty))
    else:
        n.ok("三格齐：要「%s」／怕「%s」／不能承认「%s」"
             % (ch["wants"][:14], ch["fears"][:14], ch["cannot_admit"][:14]))
        if not (ch.get("wants") and ch.get("cannot_admit")) or ch["wants"] == ch["cannot_admit"]:
            n.fail("wants 与 cannot_admit 是同一件事——那就不互锁，只是重复。")
    if "互锁" in outline_md:
        n.ok("大纲里写了互锁检验一句话")
    else:
        n.todo("大纲里没写「三问互锁检验」。补一句因果链：为了 A（wants）→ 必须 B（fears）→ "
               "查到 C（cannot_admit）→ 一旦承认，A 自毁。写不出这句，三问就是三个标签。")
    ns.append(n)

    # ---- O3 弧光
    n = Node("O3", "主角弧光", "O2 的三问",
             "%d 段（每卷一段）：起始信什么 → 发生什么 → 之后信什么" % (len(vols) or 3),
             "每段必须有一次「他信的东西被证伪」，只是变强不算弧光")
    arc = table_rows(outline_md, "弧光") or table_rows(outline_md, "主角的弧光")
    if not arc:
        n.fail("大纲里没有弧光表。")
    elif len(vols) and len(arc) != len(vols):
        n.warn("弧光 %d 段，卷 %d 个，对不上。" % (len(arc), len(vols)))
    else:
        n.ok("弧光 %d 段，与卷数一致" % len(arc))
        blank = [i + 1 for i, r in enumerate(arc) if any(not c for c in r)]
        if blank:
            n.fail("弧光表第 %s 行有空格。" % "、".join(map(str, blank)))
    ns.append(n)

    # ---- O4 卷划分
    n = Node("O4", "卷划分", "种子的章数 + O3 的弧光",
             "卷号 / 章区间 / 每卷解决什么 / 卷末不可逆",
             "每卷 20–30 章；区间连续无空洞；末章＝总章数；卷末四格至少三格不可逆")
    if not vols:
        n.fail("大纲里没有卷划分表，或者表里读不出「001–020」这种区间。")
    else:
        nums = [v["from"] for v in vols] + [v["to"] for v in vols]
        if vols[0]["from"] != 1:
            n.fail("第一卷不是从第 1 章开始（从 %d 开始）。" % vols[0]["from"])
        gaps = []
        for a, b in zip(vols, vols[1:]):
            if b["from"] != a["to"] + 1:
                gaps.append("第 %d 卷末 %d → 第 %d 卷起 %d" % (a["no"], a["to"], b["no"], b["from"]))
        if gaps:
            n.fail("章区间不连续：%s。" % "；".join(gaps))
        if chapters and vols[-1]["to"] != chapters:
            n.fail("末卷收在 %d 章，但种子写 %d 章——两处对不上，写到后面会多出或短缺。"
                   % (vols[-1]["to"], chapters))
        short = [v for v in vols if not (20 <= v["to"] - v["from"] + 1 <= 30)]
        if short:
            n.warn("这些卷不在 20–30 章：%s"
                   % "、".join("第%d卷(%d章)" % (v["no"], v["to"] - v["from"] + 1) for v in short))
        else:
            n.ok("%d 卷，每卷 20–30 章，区间连续，末章 %d" % (len(vols), vols[-1]["to"]))
        # 卷末不可逆：读「卷末判定」段
        tail = re.search(r"\*\*卷末判定\*\*[：:](.+?)(?:\n\n|\Z)", outline_md, re.S)
        if tail:
            body = tail.group(1)
            irrev = body.count("不可逆")
            if irrev < len(vols):
                n.warn("卷末判定只写了 %d 处「不可逆」，卷有 %d 个——每卷都要有一处不可逆。"
                       % (irrev, len(vols)))
            else:
                n.ok("卷末判定写了 %d 处不可逆" % irrev)
        else:
            n.todo("没找到「卷末判定」段。卷末必须有一件改不回来的事，否则这卷等于白写。")
    ns.append(n)

    # ---- O5 卷主题词
    n = Node("O5", "卷主题词", "O4 的卷",
             "每卷一个词（不是一句话）",
             "三九的写法是卷末把主题归纳成词；超过 2 个词说明还没想清")
    if not vols:
        n.todo("卷划分没出来，主题词无从谈起。")
    else:
        bad = []
        for v in vols:
            name = (v.get("title") or "").strip()
            words = [w for w in re.split(r"[\s·、／/]+", name) if w]
            if len(words) != 1:
                bad.append("第%d卷「%s」" % (v["no"], name))
            elif len(CJK.findall(words[0])) > 4:
                bad.append("第%d卷「%s」（词太长）" % (v["no"], words[0]))
        if bad:
            n.todo("这些卷名不是一个短词：%s。改成「签收」「封存」这种两字词。" % "、".join(bad))
        else:
            n.ok("每卷一个词：%s" % " ／ ".join(v.get("title", "") for v in vols))
    ns.append(n)
    return ns


# ---------------------------------------------------------------- 跨文件一致性

def consistency_nodes(seed, setting, state, outline_md, ctx):
    ns = []
    n = Node("X1", "章数三处一致", "种子 / 设定.meta / 大纲末章",
             "三个地方写同一个数",
             "章数不一致，卷划分、能力节奏、伏笔应兑章全部会算错")
    a = ctx.get("chapters") or 0
    b = (setting.get("meta") or {}).get("chapters_planned") or 0
    c = ctx["vols"][-1]["to"] if ctx.get("vols") else 0
    vals = {"种子": a, "设定.meta": b, "大纲末章": c}
    if len({v for v in vals.values() if v}) > 1:
        n.fail("三处不一致：%s" % "／".join("%s=%s" % (k, v or "—") for k, v in vals.items()))
    elif not all(vals.values()):
        n.todo("有地方没填：%s" % "／".join("%s=%s" % (k, v or "—") for k, v in vals.items()))
    else:
        n.ok("三处都是 %d 章" % a)
    ns.append(n)

    # 能力节奏用哪个章数才对——这是章数错位的直接后果
    n = Node("X2", "能力节奏", "abilities[].total ÷ 章数",
             "每几章用一次",
             ">1 次/章 会腻；<0.1 次/章 形同没有；合理区间 0.15–0.5")
    abil = setting.get("abilities") or []
    rated = [x for x in abil if isinstance(x.get("total"), int) and x.get("total") and not x.get("once")]
    if not abil:
        n.todo("没有能力，跳过。")
    elif not rated:
        n.todo("所有能力都是「一次性」，没有可持续计量的能力。"
               "一次性能力是爆点，不是能力体系——检查是不是漏了主能力。")
    elif not a:
        n.todo("章数未定，节奏算不出。")
    else:
        lines = []
        for x in rated:
            per = x["total"] / float(a)
            flag = "✅" if 0.15 <= per <= 0.5 else ("⚠️ 太密" if per > 0.5 else "⚠️ 太稀")
            lines.append("| %s | %d 次 | %d 章 | **每 %.1f 章一次** | %.3f | %s |"
                         % (x.get("name") or x["id"], x["total"], a, 1 / per if per else 0, per, flag))
            if per > 1:
                n.fail("%s：%d 次撑 %d 章＝每章要 %.1f 次，会腻。要么减次数，要么拉长篇幅。"
                       % (x.get("name") or x["id"], x["total"], a, per))
            elif per < 0.1:
                n.warn("%s：%d 次撑 %d 章＝每 %.0f 章才一次，形同没有。"
                       % (x.get("name") or x["id"], x["total"], a, 1 / per if per else 0))
            else:
                n.ok("%s：每 %.1f 章一次" % (x.get("name") or x["id"], 1 / per))
        n.derive = ("| 能力 | 总次 | 章数 | 间隔 | 次/章 | 判 |\n|---|---:|---:|---|---:|---|\n"
                    + "\n".join(lines))
    ns.append(n)

    # 状态章号 ≤ 总章数
    n = Node("X3", "进度不越界", "状态.clock.last_chapter",
             "已写章号 ≤ 总章数",
             "超过说明大纲该加卷了，或者账本记错了")
    last = int((state.get("clock") or {}).get("last_chapter") or 0)
    if a and last > a:
        n.fail("已写到第 %d 章，大纲只有 %d 章——大纲要加卷，否则没骨架可依。" % (last, a))
    else:
        n.ok("已写 %d／%d 章" % (last, a or 0))
    ns.append(n)
    return ns


# ---------------------------------------------------------------- 派生表

def esc(s):
    """md 表格单元格里的 | 必须转义，否则整张表会被切断。"""
    return str(s).replace("|", "\\|").replace("\n", " ")


def derive_tables(seed, setting, ctx):
    """机器能直接算出来的格子，输出成可复制的 md。"""
    out = []
    a = ctx.get("chapters") or 0
    vols = ctx.get("vols") or []

    # 1 卷划分：大纲里已经切好了就以它为准（机器不覆盖人的决定），只补章数
    if vols:
        # 列必须与 parse_outline 的读法一致：卷 / 章区间 / 这卷解决什么 / 卷末不可逆 / 状态。
        # 旧版多插了一列「章数」，把这张表粘回 大纲.md 时，parser 会把章数读成「这卷解决什么」，
        # 卷末那一格整体错位一格——自己产的表格自己读不回来，等于建议不可执行。
        lines = ["| 卷 | 章区间 | 这卷解决什么 | 卷末不可逆的事 | 状态 |", "|---|---|---|---|---|"]
        for v in vols:
            lines.append("| 第%02d卷 %s | %03d–%03d | %s | %s | %s |"
                         % (v["no"], esc(v.get("title", "")), v["from"], v["to"],
                            esc(v.get("what") or "（空）"),
                            esc(v.get("irreversible") or "（空）"),
                            esc(v.get("status") or "待写")))
        lines.append("")
        lines.append("> 这份是从 `大纲.md` 读出来的，**不是机器拟的**——卷末改什么由 S2 那条规矩决定，"
                     "机器只核对「章数够不够 20–30、区间连不连续」。")
        out.append(("卷划分现状（%d 卷，共 %d 章）" % (len(vols), a), "\n".join(lines)))
    elif a:
        ks = [k for k in range(2, 9) if 20 * k <= a <= 30 * k]
        k = ks[0] if ks else max(2, round(a / 25.0))
        base, extra = divmod(a, k)
        lines = ["| 卷 | 章区间 | 这卷解决什么 | 卷末不可逆的事 | 状态 |", "|---|---|---|---|---|"]
        cur = 1
        for i in range(k):
            size = base + (1 if i < extra else 0)
            lines.append("| 第%02d卷 | %03d–%03d | （由 S2 那条规矩决定，机器填不了） | （同上） | 待写 |"
                         % (i + 1, cur, cur + size - 1))
            cur += size
        out.append(("卷划分建议（%d 章切 %d 卷，每卷 20–30 章）" % (a, k), "\n".join(lines)))

    # 2 地点树
    locs = setting.get("locations") or []
    if locs:
        by_id = {l["id"]: l for l in locs}

        def walk(pid, depth):
            rows = []
            for l in locs:
                if (l.get("parent") or None) == pid:
                    rows.append("%s- %s（%s）%s"
                                % ("  " * depth, l.get("name"), l.get("type") or "—",
                                   "：%s" % l["duty"] if l.get("duty") else ""))
                    rows += walk(l["id"], depth + 1)
            return rows
        tree = walk(None, 0)
        orphan = [l for l in locs if l.get("parent") and l["parent"] not in by_id]
        if orphan:
            tree.append("⚠️ 父节点不存在：%s" % "、".join(l["name"] for l in orphan))
        out.append(("地点树（%d 个节点）" % len(locs), "\n".join(tree) or "（空）"))

    # 3 硬规则清单
    rules = [r for r in (setting.get("rules") or []) if (r.get("type") or "") == "hard"]
    if rules:
        lines = ["| ID | 规则 | 正文怎么查 |", "|---|---|---|"]
        for r in rules:
            ck = r.get("check") or {}
            kind = ck.get("kind") or "—"
            pat = ck.get("pattern") or ck.get("max") or ""
            lines.append("| %s | %s | `%s` %s |"
                         % (r.get("id"), esc((r.get("text") or "")[:26]), kind, esc(str(pat)[:40])))
        out.append(("硬规则清单（%d 条，每条自带正文判据）" % len(rules), "\n".join(lines)))
    return out


# ---------------------------------------------------------------- 主流程

def parse_outline(md):
    vols = []
    for ln in md.split("\n"):
        m = VOL_ROW.match(ln.strip())
        if not m:
            continue
        no, title, f, t, rest = m.groups()
        cells = [c.strip() for c in rest.split("|")]
        vols.append({"no": int(no), "title": title.strip(), "from": int(f), "to": int(t),
                     "what": cells[0] if cells else "",
                     "irreversible": cells[1] if len(cells) > 1 else "",
                     "status": cells[2] if len(cells) > 2 else ""})
    return vols


def main():
    ap = argparse.ArgumentParser(description="推演：13 个台阶变成可执行节点")
    ap.add_argument("--root", help="交付包根目录（默认脚本上一级）")
    ap.add_argument("--out", help="报告输出路径（建议 项目/_推演报告.md）")
    args = ap.parse_args()

    root = project_root(args.root)
    proj = os.path.join(root, "项目")
    seed_p = os.path.join(proj, "种子.json")
    set_p = os.path.join(proj, "设定", "设定.json")
    state_p = os.path.join(proj, "追踪", "状态.json")
    outline_p = os.path.join(proj, "大纲", "大纲.md")

    missing = [p for p in (seed_p, set_p, outline_p) if not os.path.exists(p)]
    if missing:
        print("缺输入：%s" % "、".join(os.path.relpath(p, root) for p in missing))
        print("种子：python 工具/立书.py --init")
        print("设定：见 项目/设定/_设定推演.md")
        return 3

    seed = load_json(seed_p, {})
    setting = load_json(set_p, {})
    state = load_json(state_p, {}) or {}
    outline_md = read_text(outline_p)

    chapters = 0
    try:
        chapters = int(val_of((seed.get("layer2") or {}).get("章节数量")))
    except (TypeError, ValueError):
        chapters = 0
    vols = parse_outline(outline_md)
    ctx = {"chapters": chapters, "vols": vols}

    s_nodes = setting_nodes(seed, setting, ctx)
    o_nodes = outline_nodes(seed, setting, state, outline_md, ctx)
    x_nodes = consistency_nodes(seed, setting, state, outline_md, ctx)
    nodes = s_nodes + o_nodes + x_nodes

    book = (setting.get("book") or val_of((seed.get("layer2") or {}).get("核心主题")) or "未命名")

    # ---- 终端
    print("推演 · %s · %d 章 · %d 卷" % (book, chapters, len(vols)))
    print()
    for n in nodes:
        print("%s %-3s %-12s %s" % (MARK[n.level], n.sid, n.title, n.level))
        for lv, tx in n.msgs:
            tag = "" if lv == PASS else "[%s] " % lv
            for i, line in enumerate(tx.split("\n")):
                print("      %s%s" % ("· " if i == 0 else "  ", tag + line))
    fails = [n for n in nodes if n.level == FAIL]
    todos = [n for n in nodes if n.level == TODO]
    print()
    print("结论：%d 个节点 —— %d 阻断 / %d 待补 / %d 待人工判"
          % (len(nodes), len(fails), len(todos),
             sum(1 for n in nodes if n.level == MANUAL)))
    if fails:
        print("阻断项：%s" % "、".join(n.sid + n.title for n in fails))

    # ---- 报告
    if args.out:
        p = args.out if os.path.isabs(args.out) else os.path.join(root, args.out)
        L = ["# 推演报告 · %s" % book, "",
             "> 由 `工具/推演.py` 生成。**%d 个节点** = 设定八台阶（S1–S8）+ 大纲五台阶（O1–O5）"
             "+ 跨文件核对 %d 条。" % (len(nodes), len(x_nodes)),
             "> 自动节点给 PASS / FAIL；人工节点只生成问句（标「待判」），不假装通过。", "",
             "**一句话**：%d 章 · %d 卷 · %d 个阻断 · %d 个待补 · %d 个待人工判"
             % (chapters, len(vols), len(fails), len(todos),
                sum(1 for n in s_nodes + o_nodes + x_nodes if n.level == MANUAL)), "",
             "## 一、总览", "",
             "| 节点 | 台阶 | 输入 → 输出 | 判据 | 状态 |",
             "|---|---|---|---|---|"]
        for n in nodes:
            L.append("| %s | %s | %s → %s | %s | %s %s |"
                     % (n.sid, n.title, esc(n.inp), esc(n.outp), esc(n.criterion),
                        MARK[n.level], n.level))
        L += ["", "## 二、逐节点明细", ""]
        for n in nodes:
            L += ["### %s %s　`%s`" % (n.sid, n.title, n.level), "",
                  "- **输入**：%s" % n.inp,
                  "- **输出**：%s" % n.outp,
                  "- **判据**：%s" % n.criterion, ""]
            for lv, tx in n.msgs:
                L.append("- %s %s" % (MARK[lv], tx))
            L.append("")
        der = derive_tables(seed, setting, ctx)
        if der:
            L += ["## 三、机器已推出来的格子（可直接复制）", ""]
            for title, body in der:
                L += ["### %s" % title, "", body, ""]
        L += ["## 四、下一步", ""]
        if fails:
            L.append("**先处理阻断项**：%s。这些不修，写出来的正文会和设定/大纲打架。"
                     % "、".join("%s %s" % (n.sid, n.title) for n in fails))
        for n in todos:
            L.append("- `%s %s`：%s" % (n.sid, n.title,
                                        next((t for lv, t in n.msgs if lv == TODO), "")[:60]))
        mans = [n for n in nodes if n.level == MANUAL]
        if mans:
            L.append("**只剩人工判的 %s**——机器不替你答，但也别跳过："
                     "把下面几个问句逐条答一遍，答不出就说明那一阶其实没推完。"
                     % "、".join(n.sid for n in mans))
            for n in mans:
                for lv, tx in n.msgs:
                    if lv == MANUAL:
                        L.append("- %s" % tx.split("\n")[0])
        if not fails and not todos:
            L += ["八台阶与五台阶都过了。接着：",
                  "",
                  "```bash",
                  "python 工具/开写准备.py --book 01 --scene 01 --also 02 --draft 项目/正文/第002章.md",
                  "```",
                  "",
                  "然后按 `项目/写第N章.md` 的八步走。写完的稿子仍要过文风审计（像不像）、"
                  "设定校验（成不成立）、追踪校验（对不对）三关。"]
        L += ["", "——本工具不改你的文件，只告诉你缺什么、按什么判据补。改完再跑一次。", ""]
        d = os.path.dirname(p)
        if d and not os.path.isdir(d):
            os.makedirs(d)
        with io.open(p, "w", encoding="utf-8", newline="\n") as f:
            f.write("\n".join(L))
        print("报告已写 %s" % p)

    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
