#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""追踪层写入口与派生视图生成器。

设计原则（与 oh-story 同源）：
  一个权威，其余派生。
  `项目/追踪/状态.json` 是唯一可写的真相；本脚本从它确定性地生成
  上下文.md / 角色状态/*.md / 伏笔.md / 时间线/*.md。
  禁止手改派生文件——改了会被 check 抓出来并覆盖。

用法：
  python 工具/追踪提交.py derive
  python 工具/追踪提交.py check
  python 工具/追踪提交.py commit --chapter 12

退出码：
  0 = 正常
  2 = check 发现派生文件与状态不一致
  3 = 状态文件本身不合法（字段缺失 / JSON 错误 / 章号倒退）
"""
from __future__ import annotations

import argparse
import io
import json
import os
import re
import sys

SCHEMA = "story-state/v1"
CTX_LIMIT = 12 * 1024
DEMO_PREFIX = "样例-"
GENERATED_MARK = "> **派生物，不要手改。**"
EMPTY_TAIL_HINT = '（空——commit 时用 --tail「本章最后一句」记下来，下一章靠它接气）'


# ----------------------------------------------------------------- 路径
def project_root(arg: str | None) -> str:
    if arg:
        return os.path.abspath(arg)
    here = os.path.dirname(os.path.abspath(__file__))
    return os.path.join(os.path.dirname(here), "项目")


def tracking_dir(root: str) -> str:
    return os.path.join(root, "追踪")


def state_path(root: str) -> str:
    return os.path.join(tracking_dir(root), "状态.json")


# ----------------------------------------------------------------- 读写
def read_json(path: str):
    with io.open(path, encoding="utf-8") as f:
        return json.load(f)


def write_text(path: str, text: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with io.open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text if text.endswith("\n") else text + "\n")


def safe_name(name: str) -> str:
    s = re.sub(r'[\\/:*?"<>|\s]+', "_", str(name).strip())
    return s or "未命名"


# ----------------------------------------------------------------- 校验状态
def validate(state: dict) -> list[str]:
    problems: list[str] = []
    if state.get("_schema") != SCHEMA:
        problems.append("_schema 应为 %s，实际 %r" % (SCHEMA, state.get("_schema")))
    for key, typ in (("book", dict), ("clock", dict), ("characters", dict),
                     ("relations", list), ("facts", dict), ("hooks", list),
                     ("factions", dict), ("locations", dict)):
        if key not in state:
            problems.append("缺字段 %s" % key)
        elif not isinstance(state[key], typ):
            problems.append("%s 类型应为 %s" % (key, typ.__name__))
    if not isinstance(state.get("revision"), int):
        problems.append("revision 必须是整数")

    for cid, c in (state.get("characters") or {}).items():
        if not isinstance(c, dict):
            problems.append("角色 %s 不是对象" % cid)
            continue
        for f in ("name", "tier"):
            if not str(c.get(f, "")).strip():
                problems.append("角色 %s 缺 %s" % (cid, f))
        if not isinstance(c.get("knows", []), list):
            problems.append("角色 %s 的 knows 必须是数组" % cid)

    known_facts = set((state.get("facts") or {}).keys())
    for cid, c in (state.get("characters") or {}).items():
        for fid in (c.get("knows") or []):
            if fid not in known_facts:
                problems.append("角色 %s 引用了不存在的事实 %s" % (cid, fid))

    ids = set((state.get("characters") or {}).keys())
    for r in (state.get("relations") or []):
        for side in ("from", "to"):
            if r.get(side) not in ids:
                problems.append("关系 %s 的 %s 指向不存在的角色 %r"
                                % (r.get("id", "?"), side, r.get(side)))
    return problems


# ----------------------------------------------------------------- 渲染
def _tier_rank(t: str) -> int:
    return {"主角": 0, "反派": 1, "核心配角": 2, "功能角色": 3}.get(str(t).strip(), 9)


def read_plan(root: str, chapter: int) -> dict:
    """从细纲里摘出「本轮约束」四项。抽不到就返回空，由卡片显示「见细纲」。

    刻意只做**轻量摘要**，不解析结构：细纲是人写的，格式可能变；
    解析失败时降级为「见细纲」比报错好——它不该阻断写作。
    """
    p = os.path.join(root, "大纲", "细纲_第%03d章.md" % chapter)
    out = {"words": "", "must": "", "forbid": "", "stop": "", "file": p}
    if not os.path.isfile(p):
        return out
    try:
        with io.open(p, encoding="utf-8") as f:
            text = f.read()
    except Exception:
        return out

    def section(title: str, limit: int = 3) -> str:
        m = re.search(r"^##[^#\n]*%s(.*?)(?=^## |\Z)" % re.escape(title), text, re.M | re.S)
        if not m:
            return ""
        lines = []
        for ln in m.group(1).split("\n"):
            s = ln.strip()
            if not s or s.startswith("|") or set(s) <= set("-: "):
                continue
            s = re.sub(r"^[0-9]+[.、)]\s*", "", s)
            if s and not s.startswith(">"):
                lines.append(s)
            if len(lines) >= limit:
                break
        return "；".join(lines)

    m = re.search(r"字数范围[^|\n]*\|([^|\n]*)\|", text)
    if m:
        out["words"] = m.group(1).strip()
    out["must"] = section("必须发生")
    out["forbid"] = section("禁止发生")
    out["stop"] = section("停笔点", 2)
    return out


def render_context(state: dict, plan: dict | None = None) -> str:
    book = state.get("book") or {}
    clock = state.get("clock") or {}
    last = int(clock.get("last_chapter") or 0)
    cur = last + 1
    plan = plan or {}
    chars = state.get("characters") or {}
    hooks = [h for h in (state.get("hooks") or [])
             if hook_status(h, cur) not in ("paid_off", "failed")]
    facts = state.get("facts") or {}

    rows = []
    for c in sorted(chars.values(), key=lambda x: (_tier_rank(x.get("tier", "")),
                                                   str(x.get("name", "")))):
        knows = [facts.get(f, {}).get("text", f) for f in (c.get("knows") or [])]
        rows.append("| %s | %s | %s | %s |" % (
            c.get("name", "?"),
            c.get("location") or "未记录",
            c.get("wants") or "未填",
            "；".join(knows) if knows else "（空）"))
    if not rows:
        rows = ["| （空） | | | |"]

    hook_rows = []
    for h in sorted(hooks, key=lambda x: int(x.get("due_chapter") or 10 ** 6)):
        due = int(h.get("due_chapter") or 0)
        _st = hook_status(h, cur)
        state_txt = "**超期**" if _st == "overdue" else HOOK_STATE_CN.get(_st, _st)
        hook_rows.append("| %s | %s | %s | %s |" % (
            h.get("text", "?"), h.get("planted_chapter", "-"),
            due or "-", state_txt))
    if not hook_rows:
        hook_rows = ["| （空） | | | |"]

    tail = (clock.get("last_tail") or "").strip()
    plan_rows = [
        ("字数范围", plan.get("words") or "未设"),
        ("必须发生", plan.get("must") or "未设（见细纲）"),
        ("禁止发生", plan.get("forbid") or "未设（见细纲）"),
        ("停笔点", plan.get("stop") or "未设（见细纲）"),
    ]

    body = f"""# 上下文卡 · 第 {cur:03d} 章

{GENERATED_MARK} 由 `工具/追踪提交.py derive` 从 `状态.json` 生成，上限 12 KB。

## 1 · 当前进度

| 项 | 值 |
|---|---|
| 上一章 | {"—（尚未开始）" if last == 0 else "第 %03d 章" % last} |
| 本章 | 第 {cur:03d} 章 |
| 故事内时间 | 第 {clock.get("story_day", 0)} 天 |
| 状态版本 | revision {state.get("revision", 0)} |

**上一章结尾**：{tail if tail else EMPTY_TAIL_HINT}

## 2 · 本轮约束

| 项 | 内容 |
|---|---|
{chr(10).join("| %s | %s |" % (k, v) for k, v in plan_rows)}

> 这四项来自 `大纲/细纲_第{cur:03d}章.md`。全为「未设」＝这一章还没细纲，**先别写正文**。

## 3 · 在场角色

| 角色 | 当前位置 | 当前目标 | 已知关键信息 |
|---|---|---|---|
{chr(10).join(rows)}

> 写对白前扫这一栏：**表里没有的信息，角色不能说。**

## 4 · 未兑伏笔

| 伏笔 | 埋于 | 应兑于 | 状态 |
|---|---:|---:|---|
{chr(10).join(hook_rows)}

## 5 · 禁令

| 类型 | 内容 |
|---|---|
| 能力限额 | 见 `设定/世界观/力量体系.md` |
| 未揭晓信息 | 见 `时间线/读者已知.md` |
| 禁止设定 | 见 `大纲/大纲.md` 第七节 |

## 6 · 待办

- 锚点回执是否已生成：`项目/正文/开写准备回执.json`
"""
    data = body.encode("utf-8")
    if len(data) > CTX_LIMIT:
        body = body[:CTX_LIMIT // 3] + "\n\n> （本卡超 12 KB，已截断：请收敛未兑伏笔或合并功能角色）\n"
    return body


def render_char_status(state: dict, cid: str) -> str:
    c = (state.get("characters") or {}).get(cid, {})
    facts = state.get("facts") or {}
    rel = []
    for r in (state.get("relations") or []):
        if r.get("from") == cid:
            other = (state.get("characters") or {}).get(r.get("to"), {})
            rel.append("| %s | %s | %s | %s |" % (
                other.get("name", r.get("to")), r.get("surface") or "—",
                r.get("real") or "未明", r.get("type", "—")))
        elif r.get("to") == cid:
            other = (state.get("characters") or {}).get(r.get("from"), {})
            rel.append("| %s（对方→本人） | %s | %s | %s |" % (
                other.get("name", r.get("from")), r.get("surface") or "—",
                r.get("real") or "未明", r.get("type", "—")))
    if not rel:
        rel = ["| （无） | | | |"]

    knows = [facts.get(f, {}).get("text", f) for f in (c.get("knows") or [])]
    knows_rows = ["| %s | | |" % k for k in knows] or ["| （空） | | |"]

    return f"""# {c.get("name", cid)} · 当前状态

{GENERATED_MARK} 由 `状态.json` 生成。
**设定**看 `设定/角色/`，**状态**看这里——两者不能混用。

## 一、当前位置

| 项 | 值 |
|---|---|
| 位置 | {c.get("location") or "未记录"} |
| 所属势力 | {c.get("faction") or "未记录"} |
| 身份 | {"；".join(_txt(x) for x in (c.get("identities") or [])) or "未记录"} |
| 状态 | {"；".join(_txt(x) for x in (c.get("status") or [])) or "未记录"} |

## 二、当前目标

| 项 | 内容 |
|---|---|
| 要什么（wants） | {c.get("wants") or "未填"} |
| 怕什么（fears） | {c.get("fears") or "未填"} |
| 不愿承认（cannot_admit） | {c.get("cannot_admit") or "未填"} |

## 三、当前关系

| 对象 | 表面 | 真实 | 类型 |
|---|---|---|---|
{chr(10).join(rel)}

## 四、已知信息

| 他知道什么 | 何时知道 | 来源 |
|---|---|---|
{chr(10).join(knows_rows)}

> 表里没有的，他不能说。

## 五、语域

| 项 | 内容 |
|---|---|
| 自称 | {(c.get("voice") or {}).get("self_ref") or "未填"} |
| 口头禅 | {(c.get("voice") or {}).get("tic") or "未填"} |
| 弧光锚点 | {c.get("arc_anchor") or "未填"} |
"""


HOOK_STATES = ("setup", "hinted", "pending_payoff", "paid_off", "failed")
HOOK_STATE_CN = {
    "setup": "已埋设", "hinted": "已提示", "pending_payoff": "待兑现",
    "paid_off": "已兑现", "failed": "兑现失败", "overdue": "已超期",
}
EVENT_CN = {
    "introduced": "首次出现", "hinted": "提示", "revealed": "揭示",
    "used": "使用", "transferred": "转移", "lost": "丢失",
    "consumed": "消耗", "damaged": "损坏", "destroyed": "毁坏",
    "recovered": "找回", "failed": "判废", "stale": "待核对",
}


def hook_status(h: dict, cur: int) -> str:
    """返回展示用状态：存储态或派生的 overdue。

    存储态只有 5 个（setup/hinted/pending_payoff/paid_off/failed）；
    overdue 不手填，由「应兑章已过、且仍未兑现/未判废」推出来。
    """
    st = h.get("status")
    if not st:
        st = "paid_off" if h.get("paid_chapter") else "pending_payoff"
    if st in ("paid_off", "failed"):
        return st
    due = int(h.get("due_chapter") or 0)
    if due and due < cur:
        return "overdue"
    return st


def _txt(x) -> str:
    """把一条身份/状态取成文本。

    正典形状是 [{"text": "...", ...}]，但手写状态时常写成 ["..."]——
    直接 x.get("text") 会在字符串上抛 AttributeError，整个 derive 崩掉（2026-10-20 试跑时踩到）。
    两种都接受。
    """
    if isinstance(x, dict):
        return str(x.get("text") or x.get("name") or x.get("value") or "")
    return str(x)


def render_hooks(state: dict) -> str:
    cur = int((state.get("clock") or {}).get("last_chapter") or 0) + 1
    hooks = state.get("hooks") or []
    names = {cid: (c.get("name") or cid)
             for cid, c in (state.get("characters") or {}).items()}

    overdue, active, paid, failed = [], [], [], []
    for h in hooks:
        st = hook_status(h, cur)
        if st == "overdue":
            overdue.append((h, st))
        elif st == "paid_off":
            paid.append((h, st))
        elif st == "failed":
            failed.append((h, st))
        else:
            active.append((h, st))

    def holder(h):
        hid = h.get("holder")
        if not hid:
            return "—"
        return names.get(hid, hid)

    def rows_overdue(items):
        out = []
        for h, st in items:
            due = int(h.get("due_chapter") or 0)
            out.append("| %s | %s | %s | %d | %s | %s |"
                       % (h.get("text", "?"), h.get("planted_chapter", "?"), due,
                          max(0, cur - due), HOOK_STATE_CN.get(st, st), holder(h)))
        return out or ["| （无） | | | | | |"]

    def rows_active(items):
        out = []
        for h, st in sorted(items, key=lambda x: int(x[0].get("due_chapter") or 10 ** 6)):
            due = int(h.get("due_chapter") or 0)
            left = (due - cur) if due else -1
            out.append("| %s | %s | %s | %s | %s | %s |"
                       % (h.get("text", "?"), HOOK_STATE_CN.get(st, st),
                          h.get("planted_chapter", "?"), due or "未定",
                          left if left >= 0 else "—", holder(h)))
        return out or ["| （无） | | | | | |"]

    def rows_paid(items):
        out = []
        for h, st in items:
            paidc = int(h.get("paid_chapter") or 0)
            planted = int(h.get("planted_chapter") or 0)
            out.append("| %s | %s | %s | %d | %d |"
                       % (h.get("text", "?"), planted, paidc,
                          paidc - planted if paidc and planted else 0,
                          len(h.get("events") or [])))
        return out or ["| （无） | | | | |"]

    def rows_failed(items):
        out = []
        for h, st in items:
            out.append("| %s | %s | %s |"
                       % (h.get("text", "?"), h.get("planted_chapter", "?"),
                          h.get("failed_reason") or "（未写原因）"))
        return out or ["| （无） | | |"]

    # 事件流：跨伏笔汇总，按章升序，只留最近 20 条
    ev = []
    for h in hooks:
        for e in (h.get("events") or []):
            ev.append((int(e.get("chapter") or 0), h.get("text", "?"), e.get("type", "?")))
    ev.sort(key=lambda x: x[0])
    ev = ev[-20:]
    ev_rows = ["| %d | %s | %s |" % (c, t[:20], EVENT_CN.get(k, k)) for c, t, k in ev] or ["| （无） | | |"]

    return f"""# 伏笔账

{GENERATED_MARK} 由 `状态.json` 的 `hooks` 生成。
**状态机**：`setup 已埋设` → `hinted 已提示` → `pending_payoff 待兑现` → `paid_off 已兑现` ／ `failed 兑现失败`。
`overdue 已超期` 是**派生状态**（应兑章已过仍未兑），不手填。

## 一、已超期（overdue）

| 伏笔 | 埋于 | 应兑于 | 超期 | 当前状态 | 在谁手里 |
|---|---:|---:|---:|---|---|
{chr(10).join(rows_overdue(overdue))}

> 超期 20 章以上只有两条路：本章兑掉，或判 `failed` 并在 `时间线/作者真相.md` 记「此线已弃」。

## 二、在途（setup / hinted / pending_payoff）

| 伏笔 | 状态 | 埋于 | 应兑于 | 剩余章数 | 在谁手里 |
|---|---|---|---:|---:|---|
{chr(10).join(rows_active(active))}

## 三、已兑现（paid_off）

| 伏笔 | 埋于 | 兑于 | 跨度 | 事件数 |
|---|---:|---:|---:|---:|
{chr(10).join(rows_paid(paid))}

## 四、兑现失败（failed）

| 伏笔 | 埋于 | 判废原因 |
|---|---:|---|
{chr(10).join(rows_failed(failed))}

## 五、事件流（最近 20 条）

| 章 | 伏笔 | 事件 |
|---:|---|---|
{chr(10).join(ev_rows)}

## 三条规则

1. 埋的时候就要定应兑章；只写「以后会用」的不许进账。
2. 在途不超过 3 条。超过，读者会忘，你也兑不过来。
3. 兑的时候给「回收感」，不是给「解释」。
"""


def render_truth(state: dict, reader_view: bool) -> str:
    cur = int((state.get("clock") or {}).get("last_chapter") or 0)
    facts = state.get("facts") or {}
    chars = state.get("characters") or {}
    who = {}
    for c in chars.values():
        for f in (c.get("knows") or []):
            who.setdefault(f, []).append(c.get("name", "?"))

    if reader_view:
        shown = [(f, v) for f, v in facts.items()
                 if int(v.get("revealed_to_reader_chapter") or 0) <= cur
                 and int(v.get("revealed_to_reader_chapter") or 0) > 0]
        hidden = [(f, v) for f, v in facts.items()
                  if f not in dict(shown)]
        title = "时间线 · 读者已知"
        note = ("只列 `revealed_to_reader_chapter ≤ 当前章` 的事实。"
                "**写正文时默认读者只知道这里的这些。**")
        sec1 = "## 已揭晓（读者知道）"
        sec2 = "## 仍未知（读者不知道）"
        r1 = ["| %s | %s | %s |" % (f, v.get("text", ""),
                                    v.get("revealed_to_reader_chapter")) for f, v in shown]
        r2 = ["| %s | %s | %s |" % (f, v.get("text", ""),
                                    v.get("due_reveal_chapter") or "未定") for f, v in hidden]
        h1, h2 = "| ID | 事实 | 揭晓于 |\n|---|---:|---|", "| ID | 事实 | 预计揭晓章 |\n|---|---:|---|"
    else:
        title = "时间线 · 作者真相"
        note = "列出**全部**事实，不管读者知不知道。**这是上帝视角，不要给角色看。**"
        sec1 = "## 事实清单"
        sec2 = ""
        r1 = ["| %s | %s | %s | %s |" % (
            f, v.get("text", ""), v.get("revealed_to_reader_chapter") or "未揭晓",
            "、".join(who.get(f, [])) or "无") for f, v in facts.items()]
        r2 = []
        h1 = "| ID | 事实 | 读者何时知道 | 谁知道 |\n|---|---|---:|---|"
        h2 = ""

    out = [f"# {title}", "", GENERATED_MARK, "", note, "", sec1, "", h1]
    out += r1 or ["| （空） | | | |" if not reader_view else "| （空） | | |"]
    if sec2:
        out += ["", sec2, "", h2]
        out += r2 or ["| （空） | | |"]
    out += [
        "",
        "---",
        "",
        "## 四种组合，对应四种效果",
        "",
        "| 读者 | 角色 | 效果 | 适合 |",
        "|---|---|---|---|",
        "| 已知 | 已知 | 无悬念，正常推进 | 日常、推进段 |",
        "| 已知 | 未知 | **紧张** | 危机铺垫 |",
        "| 未知 | 已知 | **悬念** | 反转前 |",
        "| 未知 | 未知 | 纯等待揭晓 | 主线大谜 |",
        "",
        "四种都要用到。只有第一种＝平铺直叙；只有第四种＝一直吊着不给。",
    ]
    return "\n".join(out)


# ----------------------------------------------------------------- 派生
def build_all(root: str, state: dict) -> dict[str, str]:
    """返回 {相对追踪目录的路径: 内容}"""
    files: dict[str, str] = {}
    tdir = tracking_dir(root)
    cur = int((state.get("clock") or {}).get("last_chapter") or 0) + 1
    files[os.path.join(tdir, "上下文.md")] = render_context(state, read_plan(root, cur))
    files[os.path.join(tdir, "伏笔.md")] = render_hooks(state)
    files[os.path.join(tdir, "时间线", "作者真相.md")] = render_truth(state, False)
    files[os.path.join(tdir, "时间线", "读者已知.md")] = render_truth(state, True)
    for cid, c in (state.get("characters") or {}).items():
        fn = safe_name(c.get("name", cid)) + ".md"
        files[os.path.join(tdir, "角色状态", fn)] = render_char_status(state, cid)
    return files


def cmd_derive(root: str) -> int:
    sp = state_path(root)
    if not os.path.isfile(sp):
        sys.stderr.write("找不到状态文件：%s\n" % sp)
        return 3
    state = read_json(sp)
    problems = validate(state)
    if problems:
        sys.stderr.write("状态文件有问题，未生成派生视图：\n")
        for p in problems:
            sys.stderr.write("  - %s\n" % p)
        return 3
    files = build_all(root, state)
    for p, text in files.items():
        write_text(p, text)
    print("已生成 %d 个派生文件（revision %s）" % (len(files), state.get("revision")))
    return 0


def cmd_check(root: str) -> int:
    sp = state_path(root)
    if not os.path.isfile(sp):
        sys.stderr.write("找不到状态文件：%s\n" % sp)
        return 3
    state = read_json(sp)
    problems = validate(state)
    if problems:
        sys.stderr.write("状态文件有问题：\n")
        for p in problems:
            sys.stderr.write("  - %s\n" % p)
        return 3

    expected = build_all(root, state)
    bad = []
    for p, text in sorted(expected.items()):
        if not os.path.isfile(p):
            bad.append("缺文件：%s" % os.path.relpath(p, root))
            continue
        with io.open(p, encoding="utf-8") as f:
            cur = f.read()
        if cur.strip() != text.strip():
            bad.append("内容不同步：%s" % os.path.relpath(p, root))

    # 角色状态目录下的孤儿（非样例、非 state 内角色）
    cdir = os.path.join(tracking_dir(root), "角色状态")
    if os.path.isdir(cdir):
        expect_names = {os.path.basename(p) for p in expected if os.path.dirname(p) == cdir}
        for fn in sorted(os.listdir(cdir)):
            if not fn.endswith(".md") or fn.startswith(DEMO_PREFIX):
                continue
            if fn not in expect_names:
                bad.append("多余文件（状态里没有这个角色）：角色状态/%s" % fn)

    if bad:
        sys.stderr.write("发现 %d 处不同步：\n" % len(bad))
        for b in bad:
            sys.stderr.write("  - %s\n" % b)
        sys.stderr.write("\n派生文件不要手改。要改内容请改 状态.json，再跑 derive。\n")
        return 2
    print("check 通过：%d 个派生文件与状态一致（revision %s）"
          % (len(expected), state.get("revision")))
    return 0


def cmd_commit(root: str, chapter: int, tail: str = "") -> int:
    sp = state_path(root)
    if not os.path.isfile(sp):
        sys.stderr.write("找不到状态文件：%s\n" % sp)
        return 3
    state = read_json(sp)
    problems = validate(state)
    if problems:
        sys.stderr.write("状态文件有问题，拒绝提交：\n")
        for p in problems:
            sys.stderr.write("  - %s\n" % p)
        return 3

    last = int((state.get("clock") or {}).get("last_chapter") or 0)
    if chapter <= last:
        sys.stderr.write("章号必须递增：当前 last_chapter=%d，传入 %d\n" % (last, chapter))
        return 3
    if chapter > last + 1:
        sys.stderr.write("警告：跳过了第 %d–%d 章（允许，但请确认不是漏记）\n"
                         % (last + 1, chapter - 1))

    state.setdefault("clock", {})["last_chapter"] = chapter
    if tail.strip():
        state["clock"]["last_tail"] = tail.strip()
    state["revision"] = int(state.get("revision") or 0) + 1
    write_text(sp, json.dumps(state, ensure_ascii=False, indent=2))

    files = build_all(root, state)
    for p, text in files.items():
        write_text(p, text)

    chars = state.get("characters") or {}
    hooks = [h for h in (state.get("hooks") or []) if not h.get("paid_chapter")]
    print("已提交第 %03d 章 · revision %d" % (chapter, state["revision"]))
    print("  角色 %d · 在途伏笔 %d · 事实 %d · 派生文件 %d"
          % (len(chars), len(hooks), len(state.get("facts") or {}), len(files)))
    return 0


# ----------------------------------------------------------------- CLI
def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="追踪层：写入口与派生视图")
    ap.add_argument("--root", help="项目目录（默认：脚本所在包的 项目/）")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("derive", help="从状态重建全部派生视图")
    sub.add_parser("check", help="比对派生文件与状态是否一致")
    pc = sub.add_parser("commit", help="提交一章：revision+1 并刷新派生")
    pc.add_argument("--chapter", type=int, required=True)
    pc.add_argument("--tail", default="", help="本章最后一句，供下一章接气")

    args = ap.parse_args(argv)
    root = project_root(args.root)
    if args.cmd == "derive":
        return cmd_derive(root)
    if args.cmd == "check":
        return cmd_check(root)
    if args.cmd == "commit":
        return cmd_commit(root, args.chapter, args.tail)
    return 3


if __name__ == "__main__":
    sys.exit(main())
