#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""立书：把「一句话种子」降成一屏选择题。

为什么需要这个工具：
  原来 `项目/种子` 是一个空框，要求「用一句话讲清这本书」，门槛最高——
  写不出来的人就卡在第一步，然后误以为「这套东西出不了书」。
  实际三九开书也不是从一句话开始的：他先有一个**职业**，再有一个**这行的麻烦**。

三层问答（照 GitHub 高星项目的做法收敛成 8 题）：
  Layer 1 必答 3 题：题材创意 / 主角设定 / 核心冲突
  Layer 2 可选 5 题：世界观底色 / 叙事视角 / 核心主题 / 读者定位 / 章节数量
  Layer 2 每题都可以随机——想不出来就抽一个，抽完能改。

判据（每题自带，不是事后才说合格不合格）：
  1 主角必须有**职业**——三九每个主角都有（守夜人/挂号病人/收尸人/网格员）。
    没有职业，故事就落不到「每天必须做的动作」上，设定会写成布景。
  2 核心冲突必须四要素齐全：`谁` / `为了什么` / `不得不做什么` / `代价是什么`。
  3 核心冲突与故事核里不许出现 成长/逆袭/守护/变强/称霸——出现就退回，那是口号不是故事。
  4 核心主题必须收成一个词（一卷一个词），超过 4 个字说明还没想清。
  5 章节数量决定卷数：每卷 20–30 章。算出来的卷数不是整数就提示调整。

用法：
  python 工具/立书.py --init                      # 写一份带判据的模板 项目/种子.json
  python 工具/立书.py --random                    # 随机抽一个能用的种子（抽完可以改）
  python 工具/立书.py --check                     # 校验现有 种子.json
  python 工具/立书.py --random --out 项目/_候选种子.md

退出码：0 = 通过（可能有警告）｜1 = 有不合格项｜3 = 输入不合法
"""
from __future__ import annotations

import argparse
import io
import json
import os
import random
import re
import sys

BAN_WORDS = ("成长", "逆袭", "守护", "变强", "称霸", "崛起")

# 四要素的检测词：每格至少命中一个
CONFLICT_PARTS = {
    "谁": ("他", "她", "主角", "一个"),
    "为了什么": ("为了", "想", "要", "得", "必须"),
    "不得不做什么": ("不得不", "只能", "被迫", "必须", "要么", "代价是", "最后"),
    "代价是什么": ("代价", "换来", "失去", "付出", "否则"),
}

# 随机池：职业都带「每天要做的动作」，这是三九主角的共同点
JOB_POOL = [
    ("社区网格员", "管一片区的月度签收", "每月要给几十户签字，人得对上"),
    ("殡仪馆整容师", "给遗体做最后一道修复", "每一具都得对上号才能烧"),
    ("夜班公交司机", "跑凌晨两点那条环线", "每一站都得停，不停就算脱班"),
    ("档案馆编目员", "给旧卷宗重新编号", "每卷只能有一个号，错一个全库要重排"),
    ("老旧小区抄表员", "逐户抄水表气表", "表数对不上就得自己垫"),
    ("急救中心调度员", "接电话派车", "每一单都得有出车记录"),
    ("殡葬用品店店主", "卖纸扎、写挽联", "名字写错一个字，家属会砸店"),
    ("身份证办理窗口", "拍照采指纹", "每一张都得跟本人对上"),
]

CONFLICT_POOL = [
    "为了把一个不该消失的人留在他该在的位置，不得不动用他仅有的一次机会，代价是他自己会从记录里淡掉一点",
    "为了查清一批对不上的号，不得不把台账上的错认下来，代价是他从此成了那个出错的人",
    "为了让每个名字都落到真人头上，不得不一件件翻开旧档，代价是每翻开一份，就有人在记忆里少他一点",
    "为了保住自己签过的字不作废，不得不去证明自己当年签得没错，代价是越证明越像在替别人遮掩",
]

WORLD_POOL = [
    ("制度型", "这个世界没有怪物，只有手续。所有异常都在合规流程里发生"),
    ("低温恐怖", "异常从不解释自己，只留下一处对不上的细节"),
    ("民俗底子", "规矩比人老，人只是照规矩办事的那个"),
    ("档案悬疑", "真相一直在纸面上，只是没人把两页放在一起看"),
]

POV_POOL = ["第三人称限知（跟主角）", "第一人称（主角自述）", "第三人称双线（主角 / 对手）"]

AUDIENCE_POOL = ["男频都市异能读者", "悬疑惊悚读者", "无限流读者", "现实向怪谈读者"]

THEME_POOL = ["名分", "编号", "签收", "封存", "补录", "对不上", "归位"]


# ---------------------------------------------------------------- 基础设施

def project_root(arg):
    if arg:
        return os.path.abspath(arg)
    here = os.path.dirname(os.path.abspath(__file__))
    return os.path.dirname(here)


def load_json(path):
    with io.open(path, encoding="utf-8") as f:
        return json.load(f)


def save_json(path, obj):
    d = os.path.dirname(path)
    if d and not os.path.isdir(d):
        os.makedirs(d)
    with io.open(path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
        f.write("\n")


# ---------------------------------------------------------------- 模板

def blank_seed():
    return {
        "_schema": "story-seed/v1",
        "_readme": "三层问答的答案。必答 3 题不能空；可选 5 题留空则由 推演.py 用默认值并标 TODO。",
        "layer1": {
            "题材创意": {
                "value": "",
                "hint": "一句话说清：什么职业的人，碰上什么不该他碰的事。不要写世界观，写动作。",
                "criterion": "必须能读出一个「每天必须做的动作」；只写氛围判不合格。",
            },
            "主角设定": {
                "value": {"姓名": "", "年龄": "", "职业": "", "单位": "", "日常动作": ""},
                "hint": "五个格子。职业是硬要求——没有职业，设定会写成布景。",
                "criterion": "职业与日常动作必须成对出现；只写性格判不合格。",
            },
            "核心冲突": {
                "value": "",
                "hint": "按四要素写：谁 / 为了什么 / 不得不做什么 / 代价是什么。",
                "criterion": "四要素缺一退回；出现 成长/逆袭/守护/变强/称霸 直接判不合格。",
            },
        },
        "layer2": {
            "世界观底色": {"value": "", "hint": "制度型 / 低温恐怖 / 民俗底子 / 档案悬疑，四选一或自拟", "criterion": "一句话，不写编年史"},
            "叙事视角": {"value": "", "hint": "第三人称限知最稳；换视角要能说出换的理由", "criterion": "全书不换"},
            "核心主题": {"value": "", "hint": "收成一个词（一卷一个词）", "criterion": "超过 4 个字说明还没想清"},
            "读者定位": {"value": "", "hint": "写给谁看", "criterion": "影响爽点密度，不填默认男频都市"},
            "章节数量": {"value": 60, "hint": "整数。每卷 20–30 章", "criterion": "÷25 应接近整数；余数太大提示调"},
        },
    }


# ---------------------------------------------------------------- 判据

def val_of(item):
    if isinstance(item, dict):
        return item.get("value")
    return item


def is_blank(v):
    """空字符串、空 dict、所有值都空的 dict、None 都算空。"""
    if v is None:
        return True
    if isinstance(v, str):
        return not v.strip()
    if isinstance(v, dict):
        return not any(str(x).strip() for x in v.values())
    return False


def check_seed(seed):
    """返回 (fails, warns)。每条都带「怎么改」，不只是说不对。"""
    fails, warns = [], []
    l1 = seed.get("layer1") or {}
    l2 = seed.get("layer2") or {}

    # --- Layer 1 必答
    for k in ("题材创意", "主角设定", "核心冲突"):
        if is_blank(val_of(l1.get(k))):
            fails.append("必答「%s」空着——这是三层问答的第一层，不能跳。" % k)

    # --- 判据 1：主角必须有职业 + 日常动作
    p = val_of(l1.get("主角设定")) or {}
    if isinstance(p, dict):
        job = str(p.get("职业") or "").strip()
        act = str(p.get("日常动作") or "").strip()
        if not job:
            fails.append("主角没有职业。三九每个主角都有职业（守夜人/挂号病人/收尸人/网格员）——"
                         "没有职业，世界规则就落不到「每天必须做的动作」上，设定会写成布景。")
        if job and not act:
            fails.append("主角有职业（%s）但没写「日常动作」。职业必须落成一个具体动作，"
                         "否则它只是个标签。" % job)

    # --- 判据 2：冲突四要素
    conflict = str(val_of(l1.get("核心冲突")) or "")
    if conflict.strip():
        miss = [k for k, words in CONFLICT_PARTS.items()
                if not any(w in conflict for w in words)]
        # 「代价是什么」最容易被漏，单独强调
        if miss:
            fails.append("核心冲突缺要素：%s。按「谁 / 为了什么 / 不得不做什么 / 代价是什么」"
                         "四段写，缺任何一段都会写成情节摘要，不是冲突。" % "、".join(miss))

    # --- 判据 3：禁词
    for scope, text in (("核心冲突", conflict),
                        ("题材创意", str(val_of(l1.get("题材创意")) or ""))):
        hit = [w for w in BAN_WORDS if w in text]
        if hit:
            fails.append("%s 出现禁词：%s。这类词是口号不是故事——它描述「读者会爽」，"
                         "不描述「主角要做什么」。" % (scope, "、".join(hit)))

    # --- 判据 4：主题一个词
    theme = str(val_of(l2.get("核心主题")) or "").strip()
    if theme:
        cjk = len(re.findall(r"[\u4e00-\u9fff]", theme))
        if cjk > 4:
            warns.append("核心主题「%s」有 %d 个汉字。主题要能收成一个词（三九的写法是"
                         "「归纳成两个词」），超过 4 个字说明还没想清。" % (theme, cjk))
    else:
        warns.append("核心主题空着。它决定卷末那句台词说什么，空着也能写，但卷末会散。")

    # --- 判据 5：章数 → 卷数
    n = val_of(l2.get("章节数量"))
    try:
        n = int(n)
    except (TypeError, ValueError):
        n = 0
    if n <= 0:
        warns.append("章节数量没填或不是整数，卷划分推不出来。")
    else:
        # 判据不是「必须是 25 的倍数」——68 章切成 20/25/23 三卷是合规的。
        # 真正的判据是：存在某个卷数 k，使 20k ≤ 章数 ≤ 30k。
        ok = [k for k in range(2, 9) if 20 * k <= n <= 30 * k]
        if not ok:
            warns.append("章节数量 %d 切不出「每卷 20–30 章」的整数卷（试过 2–8 卷）。"
                         "最近的合规值是 %d 章（3 卷）或 %d 章（4 卷）。"
                         % (n, 3 * 20, 4 * 20))

    # --- 可选题空着：只提醒，不阻断
    for k in ("世界观底色", "叙事视角", "读者定位"):
        if not str(val_of(l2.get(k)) or "").strip():
            warns.append("可选「%s」空着——推演时用默认值并标 TODO，不影响往下走。" % k)

    return fails, warns


# ---------------------------------------------------------------- 随机

def random_seed(rng, chapters=60):
    job_name, job_act, job_rule = rng.choice(JOB_POOL)
    topic = "一个%s，%s。%s。" % (job_name, job_act, job_rule)
    person = {
        "姓名": "",  # 名字留给推演阶段定，避免随机出来的名字跟设定撞
        "年龄": rng.choice([26, 27, 28, 29, 31]),
        "职业": job_name,
        "单位": "",
        "日常动作": job_act,
    }
    world_kind, world_line = rng.choice(WORLD_POOL)
    return {
        "_schema": "story-seed/v1",
        "_readme": "随机抽出来的种子，可以改。改完跑 --check。",
        "layer1": {
            "题材创意": {"value": topic},
            "主角设定": {"value": person},
            "核心冲突": {"value": rng.choice(CONFLICT_POOL)},
        },
        "layer2": {
            "世界观底色": {"value": "%s——%s" % (world_kind, world_line)},
            "叙事视角": {"value": rng.choice(POV_POOL)},
            "核心主题": {"value": rng.choice(THEME_POOL)},
            "读者定位": {"value": rng.choice(AUDIENCE_POOL)},
            "章节数量": {"value": chapters},
        },
    }


# ---------------------------------------------------------------- 输出

def render(seed, fails, warns, path):
    l1, l2 = seed.get("layer1") or {}, seed.get("layer2") or {}
    p = val_of(l1.get("主角设定")) or {}
    rows = []

    def add(label, value, item):
        v = value
        if isinstance(v, dict):
            v = "／".join("%s:%s" % (k, x) for k, x in v.items() if str(x).strip())
        rows.append("| %s | %s | %s |" % (label, (str(v) or "（空）").replace("\n", " "),
                                          (item or {}).get("criterion", "")))

    add("题材创意", val_of(l1.get("题材创意")), l1.get("题材创意"))
    add("主角设定", p, l1.get("主角设定"))
    add("核心冲突", val_of(l1.get("核心冲突")), l1.get("核心冲突"))
    for k in ("世界观底色", "叙事视角", "核心主题", "读者定位", "章节数量"):
        add(k, val_of(l2.get(k)), l2.get(k))

    n = val_of(l2.get("章节数量"))
    try:
        n = int(n)
        ks = [k for k in range(2, 9) if 20 * k <= n <= 30 * k]
        vol_line = ("%d 章，可切 %s 卷（每卷 20–30 章）"
                    % (n, "／".join(str(k) for k in ks) if ks else "不出任何整数"))
    except (TypeError, ValueError):
        vol_line = "章数未定，卷划分推不出来"

    out = ["# 种子校验 · %s" % os.path.basename(path), "",
           "> 由 `工具/立书.py --check` 生成。判据见每行末列，改法见下方不合格项。", "",
           "## 一、八个答案", "",
           "| 题 | 答案 | 判据 |", "|---|---|---|"]
    out += rows
    out += ["", "**卷划分**：%s" % vol_line, "",
            "## 二、不合格（%d 项）" % len(fails), ""]
    out += ["%d. %s" % (i + 1, x) for i, x in enumerate(fails)] or ["（无）"]
    out += ["", "## 三、提醒（%d 项）" % len(warns), ""]
    out += ["- %s" % x for x in warns] or ["（无）"]
    out += ["", "## 四、下一步", "",
            "种子过了，接着跑 `工具/推演.py`：它把种子 + `设定/设定.json` 按八个台阶推成"
            "大纲、卷划分、地点树，缺什么直接报出来。", ""]
    return "\n".join(out)


# ---------------------------------------------------------------- 骨架
#
# 为什么要有这一段（2026-10-23）：
#   README 第 3 步写「校验通过后按种子建 项目/设定、大纲、正文、追踪」，
#   但这支脚本从来只有 --init / --random / --check 三条路，**没有建目录的代码**。
#   实测后果：跑 `立书.py` 返回 0、屏幕上打印「种子合格」，磁盘上什么都没变；
#   接着跑 推演.py 直接报「缺输入：项目/设定/设定.json、项目/大纲/大纲.md」；
#   设定校验 / 追踪校验 / 追踪提交 全部 EXIT=3，还互相指向不存在的文件。
#   买家照文档走到第三步就卡死，而这一步的失败是**静默的**（成功退出码不等于干了活）。
#
# 三条约束：
#   ① 建出来的文件要能直接喂给校验器 —— 第一次跑应当是「TODO 未填」的 FAIL / 待补，
#      不是缺键崩掉；
#   ② 不替人编内容：所有内容位一律 TODO / 空，让 推演.py 逐阶报出来；
#   ③ 已有文件一律不覆盖（除非 --force）。

def length_quota(root):
    """读 作品/作品-01/篇幅基准.json 的四量区间。

    不自己定区间：篇幅判据只认源书逐章实测（篇幅校准.py 同一份基准）。
    细纲里另写一套数，就是两套口径。
    """
    fallback = {"hanzi": (2600, 3200), "paras": (78, 112),
                "para_mean": (30.0, 37.0), "quote": (18, 52)}
    p = os.path.join(root, "作品", "作品-01", "篇幅基准.json")
    if not os.path.isfile(p):
        return fallback, "兜底值（包内没有 篇幅基准.json）"
    try:
        d = load_json(p)

        def rng(key):
            o = d.get(key) or {}
            lo, hi = o.get("p10"), o.get("p90")
            if lo is None or hi is None:
                return None
            return (round(float(lo), 1), round(float(hi), 1))

        out = {}
        for src, dst in (("hanzi", "hanzi"), ("paras", "paras"),
                         ("para_mean", "para_mean"), ("quote_paras", "quote")):
            r = rng(src)
            if r:
                out[dst] = r
        for k, v in fallback.items():
            out.setdefault(k, v)
        return out, os.path.relpath(p, root)
    except Exception:
        return fallback, "兜底值（篇幅基准.json 读不了）"


def split_volumes(chapters):
    """按「每卷 20–30 章」切卷；切不出合规卷数就取最接近的（与 推演.py 同一算法）。"""
    if chapters <= 0:
        return []
    ks = [k for k in range(2, 9) if 20 * k <= chapters <= 30 * k]
    k = ks[0] if ks else max(2, int(round(chapters / 25.0)))
    base, extra = divmod(chapters, k)
    vols, cur = [], 1
    for i in range(k):
        size = base + (1 if i < extra else 0)
        vols.append({"no": i + 1, "from": cur, "to": cur + size - 1, "size": size})
        cur += size
    return vols


def tpl_setting(book, chapters):
    def rule(i, kind):
        return {
            "id": "r%d" % i,
            "text": "TODO：铁律/行规写成「动作 + 期限或数量」；禁令写「不许出现什么」",
            "type": "hard",
            "kind": kind,
            "check": {"kind": "forbid_pattern", "pattern": ""},
            "absurd": False,
            "why_not_changed": "",
            "breaks_if_removed": "",
        }

    return {
        "_schema": "story-setting/v1",
        "_readme": ("设定八台阶的机读形态。type=hard 的每条必须自带 check（正文里能查），"
                    "否则 设定校验.py 拒收。所有 TODO 都是占位符：跑 推演.py 会逐阶告诉你缺哪格。"),
        "book": book,
        "meta": {
            "chapters_planned": chapters,
            "note": "这个数要与 种子.json 的「章节数量」、大纲末章 三处一致（推演 X1 会核对）",
        },
        # 铁律要 3 条（推演 S3 判据：删一条另两条会崩，少于 3 条凑不出互锁），
        # 再加 1 条行规供 S2 挑「最不讲理的那一条」。
        "rules": [rule(1, "law"), rule(2, "law"), rule(3, "law"), rule(4, "rule")],
        "abilities": [{
            "id": "abil-001",
            "name": "TODO：主能力名",
            "once": False,
            "layer": 1,
            "duration_sec": None,
            "per_day": None,
            "total": None,
            "cost": "TODO：代价类型（时间／寿数／记忆／别人的东西）",
            "cost_steps": [],
            "cost_note": [],
        }],
        "tiers": [],
        "locations": [],
        "factions": [],
        "entities": [],
        "self_check": {
            "can_explain_by_paperwork": "",
            "punishes_protagonist": "",
            "removing_law_breaks": "",
        },
    }


def tpl_setting_md(book):
    return """# 设定 · %s

> 人读版；机读版是同目录的 `设定.json`。**两处必须一致**——校验器和推演只认 json。
> 由 `工具/立书.py --scaffold` 生成。TODO 是占位符，填一格删一格。

## S1 职业 → 行规

- 主角每天必须做的动作：见 `种子.json` 的「日常动作」
- 由它长出来的 3–5 条世界规则：TODO

判据：每条都写成「动作 + 期限或数量」。写不出动作的是氛围，不是规则。

## S2 最不讲理的那一条

TODO：一条所有人都照做、谁也不改的规矩。

填进 `设定.json` 时要补两个字段：`"absurd": true` 与
`"why_not_changed": "改了要担什么责、重查哪些历史记录"`。
**不能写「因为大家都怕」**——那是情绪不是制度，推演 S2 判 FAIL。

## S3 三条铁律互锁

| ID | 铁律 | 删掉它，哪条会崩 |
|---|---|---|
| r1 | TODO | TODO |
| r2 | TODO | TODO |
| r3 | TODO | TODO |

判据：删任意一条，另外两条会崩。做不到就是三句并列的口号。

## S4 铁律 → 能力代价

| 项 | 值 |
|---|---|
| 能力名 | TODO |
| 单次持续（秒） | TODO |
| 每日次数 | TODO |
| 总次数 | TODO |
| 代价类型 | TODO |
| 代价分档 | TODO（递增，末档＝总次数） |

判据：算不出「还剩几次」的是形容词，不是代价。

## S5 代价 → 层级

| 层 | 名字（世界原生词） | 新解锁的一件事 | 加哪一档代价 |
|---|---|---|---|
| 1 | TODO | TODO | TODO |
| 2 | TODO | TODO | TODO |
| 3 | TODO | TODO | TODO |

三层是下限。层级只是名字的话，读者感觉不到「升级」。

## S6 规则 → 地点

| ID | 地点 | 父节点 | 它担哪件事（删掉它哪一章写不了） |
|---|---|---|---|
| loc_001 | TODO（城市根） | — | TODO |
| loc_002 | TODO | loc_001 | TODO |

5–7 个场景地点 + 恰好 1 个根。

## S7 地点 → 组织

| ID | 组织 | 出什么文书 | 多久一次 | 谁签批 |
|---|---|---|---|---|
| fac_001 | TODO | TODO | TODO | TODO |

只写名字的组织是背景板；写清「它出什么表、多久一次、谁签字」，它才开始咬人。

## S8 三条自检（机器只验有没有答，答得对不对要人判）

1. **能自证**：这个世界的异常，能不能只用「手续」解释一遍，不用鬼神？
2. **会惩罚主角**：他每用一次能力，世界有没有具体地找他一次麻烦（谁来找、要什么、几天内）？
3. **删了会崩**：把三条铁律逐条删掉，故事还成立吗？成立说明它是装饰。

答案写进 `设定.json` 的 `self_check`。
""" % book


def tpl_outline(seed, chapters, vols):
    core = str(val_of((seed.get("layer1") or {}).get("核心冲突")) or "").strip() or "TODO：与种子.json 的核心冲突逐字一致"
    rows = []
    for v in vols:
        rows.append("| 第%02d卷 | %03d–%03d | TODO：这卷解决什么 | TODO：卷末不可逆的事 | 待写 |"
                    % (v["no"], v["from"], v["to"]))
    arc_rows = ["| 第%02d卷 | | | |" % v["no"] for v in vols]
    return """# 大纲

> 由 `工具/立书.py --scaffold` 生成。**TODO 是占位符不是内容**：填一格删一格，
> 填完跑 `python 工具/推演.py --out 项目/_推演报告.md`，它逐阶告诉你还差哪格。
> 表格的列数不要改——`推演.py` 按列位读（卷 / 章区间 / 这卷解决什么 / 卷末不可逆 / 状态）。

## 一、故事核

%s

> 必须与 `种子.json` 的「核心冲突」逐字一致。两处说法不同，卷纲会照着另一版走（O1 会比对）。

## 二、三问互锁（主角）

- 要什么（wants）：TODO
- 怕什么（fears）：TODO
- 不能承认什么（cannot_admit）：TODO

因果链：为了 A（wants）→ 必须 B（fears）→ 查到 C（cannot_admit）→ 一旦承认，A 自毁。
这条链写不出来，三问就是三个标签。三格的真值在 `追踪/状态.json` 的 `characters.char_001`。

## 三、主角的弧光

| 阶段 | 起始信什么 | 发生什么 | 之后信什么 |
|---|---|---|---|
%s

每段必须有一次「他信的东西被证伪」。只是变强不算弧光。

## 四、卷划分

| 卷 | 章区间 | 这卷解决什么 | 卷末不可逆的事 | 状态 |
|---|---|---|---|---|
%s

> 章数 %d，切 %d 卷（每卷 20–30 章）。这个总数要与 `种子.json` 的「章节数量」和
> `设定.json` 的 `meta.chapters_planned` 一致（X1 会核对三处）。

**卷末判定**：TODO —— 每卷一处不可逆：写完这卷，哪件事再也回不去。
""" % (core, "\n".join(arc_rows), "\n".join(rows), chapters, len(vols) or 0)


def tpl_detail_001(root, quota, src):
    h = quota.get("hanzi", (2600, 3200))
    p = quota.get("paras", (78, 112))
    pm = quota.get("para_mean", (30.0, 37.0))
    q = quota.get("quote", (18, 52))
    return """# 第 001 章 细纲

> 六必填项 + 第七节回填。**这四节的标题字不要改**——`追踪提交.py` 从「必须发生 / 禁止发生 /
> 停笔点」抽摘要，`追踪校验.py` 从「字数范围 / 篇幅豁免」读判据。

## 一、本章目的

TODO 一句话：这章读完，读者多了哪条信息、情绪走到哪。

## 二、必须发生

1. TODO（本章非发生不可的事，写动作不写状态）
2. TODO
3. TODO

## 三、禁止发生

1. TODO（本章不许碰的：不许揭的谜、不许出场的人、不许用的招式）
2. TODO

## 四、停笔点

TODO 断在哪一句。写具体句子（「他推开门，看见——」），不写「留悬念」。

## 五、字数范围

| 项 | 值 | 依据 |
|---|---|---|
| 字数范围 | %d–%d | `%s` 的 p10–p90 |
| 段数 | %d–%d | 同上 |
| 段均 | %.1f–%.1f | 同上 |
| 引号段 | %d–%d | 同上 |

## 六、篇幅豁免

| 篇幅豁免 | 理由 |
|---|---|
| （本章不申请） | 只有开篇章这类天然超长的章才填；理由写清「为什么这一章必须超长」。填了它，`追踪校验.py` 与 `篇幅校准.py` 会把**汉字数**这一项降为 WARN 并原样打印理由，段数/段均/引号段照常判 |

## 七、写完后回填

| 项 | 值 |
|---|---|
| 实际汉字数 | |
| 文风审计 | |
| 篇幅校准 | |
| 追踪校验 | |
| 提交版本 | |
""" % (h[0], h[1], src, p[0], p[1], pm[0], pm[1], q[0], q[1])


def tpl_state(book, seed):
    p = val_of((seed.get("layer1") or {}).get("主角设定")) or {}
    name = str((p or {}).get("姓名") or "").strip() if isinstance(p, dict) else ""
    return {
        "_schema": "story-state/v1",
        "_readme": ("追踪层唯一可写真相。上下文.md / 伏笔.md / 角色状态/ 都是它渲染出来的派生物，"
                    "手改会被 追踪提交.py check 抓出来。"
                    "**char_001.name 现在空着**：种子里的姓名为空（随机种子不造人名），"
                    "先把主角真名填进 characters.char_001.name，否则 追踪提交.py check 会报「缺 name」。"),
        "book": {"title": book, "started": ""},
        "revision": 0,
        "clock": {"last_chapter": 0, "story_day": 1, "last_tail": ""},
        "characters": {
            "char_001": {
                "name": name,
                "tier": "主角",
                "faction": "",
                "location": "",
                "wants": "",
                "fears": "",
                "cannot_admit": "",
                "knows": [],
                "aliases": [],
            }
        },
        "relations": [],
        "facts": {},
        "hooks": [],
        "factions": {},
        "locations": {},
    }


def tpl_context_stub():
    return """# 上下文卡 · 尚未提交任何章

> 这是 `追踪/状态.json` 渲染出来的派生物，**不要手改**。
> 写完第 001 章并跑 `python 工具/追踪提交.py --root 项目 commit --chapter 1 --draft 项目/正文/第001章.md --tail "本章最后一句"`
> 之后，本文件会被正式替换成状态卡（在场角色、未兑伏笔、上一章尾巴）。
"""


def scaffold(root, seed, chapters, book, force=False):
    """建 项目/设定、大纲、追踪、正文 四层骨架。返回 (新建, 已存在跳过)。"""
    proj = os.path.join(root, "项目")
    made, kept = [], []

    def put(rel, text):
        p = os.path.join(proj, rel)
        if os.path.exists(p) and not force:
            kept.append(rel)
            return
        d = os.path.dirname(p)
        if d and not os.path.isdir(d):
            os.makedirs(d)
        with io.open(p, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        made.append(rel)

    quota, src = length_quota(root)
    put(os.path.join("设定", "设定.json"),
        json.dumps(tpl_setting(book, chapters), ensure_ascii=False, indent=2) + "\n")
    put(os.path.join("设定", "设定.md"), tpl_setting_md(book))
    put(os.path.join("大纲", "大纲.md"), tpl_outline(seed, chapters, split_volumes(chapters)))
    put(os.path.join("大纲", "细纲_第001章.md"), tpl_detail_001(root, quota, src))
    put(os.path.join("追踪", "状态.json"),
        json.dumps(tpl_state(book, seed), ensure_ascii=False, indent=2) + "\n")
    put(os.path.join("追踪", "上下文.md"), tpl_context_stub())
    d = os.path.join(proj, "正文")
    if not os.path.isdir(d):
        os.makedirs(d)
        made.append("正文" + os.sep)
    return made, kept


def main():
    ap = argparse.ArgumentParser(description="立书：三层问答 → 种子.json → 项目骨架")
    ap.add_argument("--root", help="交付包根目录（默认脚本上一级）")
    ap.add_argument("--init", action="store_true", help="写一份带判据的模板")
    ap.add_argument("--random", action="store_true", help="随机抽一个种子")
    ap.add_argument("--check", action="store_true", help="只校验现有种子，不建骨架")
    ap.add_argument("--scaffold", action="store_true",
                    help="建 项目/设定、大纲、追踪、正文 骨架（种子合格才建；不覆盖已有文件）")
    ap.add_argument("--chapters", type=int, default=60, help="随机时的章节数量（默认 60）")
    ap.add_argument("--seed", type=int, help="随机种子，同值可复现")
    ap.add_argument("--out", help="把校验报告写到指定 md")
    ap.add_argument("--force", action="store_true", help="--init/--random 时覆盖已有种子")
    args = ap.parse_args()

    root = project_root(args.root)
    path = os.path.join(root, "项目", "种子.json")

    if args.init or args.random:
        if os.path.exists(path) and not args.force:
            print("已有 %s，没覆盖。要重写加 --force。" % path)
            print("只想看现在的答案对不对：python 工具/立书.py --check")
            return 3
        if args.random:
            seed = random_seed(random.Random(args.seed), args.chapters)
            print("随机种子（--seed %s 可复现）" % (args.seed or "随机"))
        else:
            seed = blank_seed()
            print("模板已写，八道题在 layer1 / layer2 里，每题旁边有 criterion")
        save_json(path, seed)
        print("已写 %s" % path)

    if not os.path.exists(path):
        print("没有 %s。先跑 python 工具/立书.py --init" % path)
        return 3

    seed = load_json(path)
    fails, warns = check_seed(seed)

    print()
    print("种子校验 · %s" % path)
    print("  必答 %d/3 · 可选 %d/5"
          % (sum(1 for k in ("题材创意", "主角设定", "核心冲突")
                 if not is_blank(val_of((seed.get("layer1") or {}).get(k)))),
             sum(1 for k in ("世界观底色", "叙事视角", "核心主题", "读者定位", "章节数量")
                 if not is_blank(val_of((seed.get("layer2") or {}).get(k))))))
    print()
    for x in fails:
        print("[FAIL] %s" % x)
    for x in warns:
        print("[WARN] %s" % x)
    print()
    chapters = 0
    try:
        chapters = int(val_of((seed.get("layer2") or {}).get("章节数量")) or 0)
    except (TypeError, ValueError):
        chapters = 0
    book = str(val_of((seed.get("layer2") or {}).get("核心主题")) or "").strip() or "未命名"

    if fails:
        print("结论：%d 项不合格，%d 项提醒。不合格项改完再往下。" % (len(fails), len(warns)))
        if args.scaffold:
            print()
            print("没建骨架：骨架里的章数、卷划分、故事核都从种子来——种子不合格，建出来是空壳。")
            print("先改种子，再跑 python 工具/立书.py --scaffold")
    else:
        print("结论：种子合格。")
        # 不带任何模式参数时也建（与 项目/README.md 第 3 步一致）；--check 只读不建。
        if args.scaffold or not (args.init or args.random or args.check):
            made, kept = scaffold(root, seed, chapters, book, args.force)
            print()
            print("项目骨架 · %s" % os.path.join(root, "项目"))
            for x in made:
                print("  [建] %s" % x)
            for x in kept:
                print("  [在] %s（已存在，没覆盖；要重建加 --force）" % x)
            if not made:
                print("  什么都没建——文件都在了。要重建加 --force。")
            else:
                print()
                print("下一步：python 工具/推演.py --out 项目/_推演报告.md")
                print("  报告里的 FAIL / 待补 / 待判 就是骨架里还没填的格。填完再写正文。")
        else:
            # --random / --init 也走这一支，只是没建骨架——写「只读校验」会被读成
            # 「刚才什么都没写」，而它其实刚写完种子。
            why = "这是只读校验（--check）" if args.check else "这次只写了种子"
            print("骨架没建（%s）。建骨架：python 工具/立书.py --scaffold" % why)

    text = render(seed, fails, warns, path)
    if args.out:
        p = args.out if os.path.isabs(args.out) else os.path.join(root, args.out)
        d = os.path.dirname(p)
        if d and not os.path.isdir(d):
            os.makedirs(d)
        with io.open(p, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        print("报告已写 %s" % p)

    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
