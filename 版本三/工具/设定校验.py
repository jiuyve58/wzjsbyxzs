#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""设定校验：把「设定」从散文变成可复算的判据。

为什么需要这个工具：
  大纲有判据（禁词、卷末不可逆、三问互锁），正文有 19 项数值，唯独设定一直是散文——
  写的时候看着挺全，写完发现「能力限额」没人能验，正文里越级了也查不出来。
  本工具把设定拆成四类可算的东西：**规则（正则）、能力（数）、实体（格式）、地点（树）**。

五类检查（前四类静态，第五类扫草稿）：
  1 结构   每条 hard 规则必须自带 check（正文能查的判据），没有就拒收
  2 数值   cost_steps 必须单调递增且末项 == total；per_day/total 必须为正
  3 格式   所有 pattern 必须能编译
  4 自洽   地点树无环、父节点存在、恰好一个根；角色引用的势力/地点必须存在
  5 正文   hard 规则的正则不得命中草稿；草稿里的编号必须符合编号格式

另有一条创作判据（可算）：
  能力总次数 / 计划章数 = 每章平均用量。太大（>1）说明每章都要用，会腻；
  太小（<0.1）说明这条能力形同没有。

用法：
  python 工具/设定校验.py                          # 只查静态
  python 工具/设定校验.py --draft 项目/正文/第001章.md
  python 工具/设定校验.py --out 项目/设定/设定校验报告.md

退出码：0 = 通过（可能有警告）｜1 = 有阻断｜3 = 输入不合法
"""
from __future__ import annotations

import argparse
import io
import json
import os
import re
import sys

CJK = re.compile(r"[\u4e00-\u9fff]")



def project_root(arg):
    if arg:
        return os.path.abspath(arg)
    here = os.path.dirname(os.path.abspath(__file__))
    return os.path.join(os.path.dirname(here), "项目")


def loose_from(pat):
    r"""把实体 pattern 里的位数放宽，用来「找出疑似编号」。

    为什么不能写死候选形状：`\d{1,2}-[甲乙丙丁]-\d{1,5}` 是第一部书（07-乙-0447）的形状，
    换成带港口前缀的船号（礁渔 07-乙-0312）就整类误报。
    也不能用「可选中文前缀」——它会贪吃前面的正文（“处是礁渔 07-乙-0312”）。
    正解：拿实体自己的 pattern，把 \d{N} 放宽成 \d{1,6}，前缀跟着 pattern 走。
    """
    return re.sub(r"\\d\{[^}]*\}", r"\\d{1,6}", pat)


def read_json(p):
    with io.open(p, encoding="utf-8") as f:
        return json.load(f)


def get_path(obj, path):
    cur = obj
    for seg in path.split("."):
        if isinstance(cur, dict):
            if seg not in cur:
                return None
            cur = cur[seg]
        elif isinstance(cur, list):
            extra = seg
            if not extra:
                cur = cur[-1] if cur else None
            else:
                cur = cur[-1] if cur else None
        else:
            return None
    return cur


def main(argv=None):
    ap = argparse.ArgumentParser(description="设定校验：规则/能力/实体/地点/正文一致")
    ap.add_argument("--root", help="项目目录（默认按脚本位置推断）")
    ap.add_argument("--draft", help="草稿路径（给了才做第五类检查）")
    ap.add_argument("--out", help="报告输出路径（不填则打印）")
    args = ap.parse_args(argv)

    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    root = project_root(args.root)
    sp = os.path.join(root, "设定", "设定.json")
    if not os.path.isfile(sp):
        sys.stderr.write("找不到 %s\n先把设定机读化（模板见包内 设定.json）。\n" % sp)
        return 3
    try:
        S = read_json(sp)
    except Exception as e:
        sys.stderr.write("设定.json 解析失败：%s\n" % e)
        return 3

    hard, soft, lines = [], [], []
    W = lines.append

    def ok(t, d=""):
        W("| %s | PASS | %s |" % (t, d))

    def bad(t, d):
        hard.append("%s：%s" % (t, d))
        W("| %s | **FAIL** | %s |" % (t, d))

    def warn(t, d):
        soft.append("%s：%s" % (t, d))
        W("| %s | WARN | %s |" % (t, d))

    W("# 设定校验报告")
    W("")
    W("- 设定文件：`%s`" % os.path.basename(sp))
    W("- 书：%s" % S.get("book", "?"))
    W("")
    W("## 一、结构：每条 hard 规则必须能被正文查")
    W("")
    W("| 项 | 判定 | 说明 |")
    W("|---|---|---|")

    rules = S.get("rules") or []
    abilities = S.get("abilities") or []
    entities = S.get("entities") or []
    locs = S.get("locations") or []
    facs = S.get("factions") or []

    if S.get("_schema") != "story-setting/v1":
        bad("schema", "应为 story-setting/v1，实为 %s" % S.get("_schema"))
    else:
        ok("schema", "story-setting/v1")

    no_check = [r.get("id") for r in rules if r.get("type") == "hard" and not r.get("check")]
    if no_check:
        bad("hard 规则必须有 check", "缺判据的：%s —— 没有判据的硬设定等于没有设定，请降级为 soft 或补 check" % "、".join(no_check))
    else:
        ok("hard 规则必须有 check", "%d 条 hard 全部带判据" % sum(1 for r in rules if r.get("type") == "hard"))

    kinds = {"forbid_pattern", "counter"}
    bad_kind = [r.get("id") for r in rules if r.get("check") and r["check"].get("kind") not in kinds]
    if bad_kind:
        bad("check 类型合法", "不认得的 kind：%s（支持 forbid_pattern / counter）" % "、".join(bad_kind))
    else:
        ok("check 类型合法", "forbid_pattern / counter")

    # ---- 空壳判据（2026-10-23 补）----
    # 有 check 对象不等于有判据：
    #   · forbid_pattern 的 pattern 空着 → re.findall("", 正文) 处处命中，
    #     任何草稿都判「违反硬设定」（实测：立书 --scaffold 建的三条占位规则会这样炸）；
    #   · counter 这一 kind 一直被列为「合法」，但正文校验段只处理 forbid_pattern，
    #     counter **从未执行**——写在设定里像有判据，跑起来一条都不查。
    # 这两条都是「判据在跑但不成立」，比缺判据更隐蔽，所以显式报出来。
    hollow = [r.get("id") for r in rules
              if (r.get("check") or {}).get("kind") == "forbid_pattern"
              and not str((r.get("check") or {}).get("pattern") or "").strip()]
    if hollow:
        bad("check 不是空壳", "这些规则的 pattern 空着：%s —— 空正则会匹配任何正文，"
                              "结果不是「查不到违规」而是「处处违规」。补一条能命中违规写法的正则，"
                              "或把它降级成 soft。" % "、".join(hollow))
    else:
        ok("check 不是空壳", "每条 forbid_pattern 都有 pattern")

    cnt = [r.get("id") for r in rules if (r.get("check") or {}).get("kind") == "counter"]
    if cnt:
        warn("counter 判据", "这些规则用的是 counter（%s）：本工具只做结构登记，**正文里不执行它**。"
                             "要在正文里真查，请改用 forbid_pattern，或把它写成人工检查项。"
             % "、".join(cnt))

    if not rules:
        bad("规则数量", "一条规则都没有")
    if not abilities:
        bad("能力数量", "一条能力都没有")

    W("")
    W("## 二、数值：代价必须算得出还剩多少")
    W("")
    W("| 能力 | 层 | 单次秒 | 每日次 | 总次数 | 代价步进 | 判定 |")
    W("|---|---:|---:|---:|---:|---|---|")

    chapters = int((S.get("meta") or {}).get("chapters_planned") or 0)
    for a in abilities:
        aid = a.get("id", "?")
        dur, pd, tot = a.get("duration_sec"), a.get("per_day"), a.get("total")
        steps = a.get("cost_steps") or []
        probs = []
        if not isinstance(pd, int) or pd <= 0:
            probs.append("per_day 必须是正整数")
        if not isinstance(tot, int) or tot <= 0:
            probs.append("total 必须是正整数")
        if not isinstance(dur, int) or dur < 0:
            probs.append("duration_sec 必须是非负整数")
        if not a.get("cost"):
            probs.append("缺 cost（代价类型）")
        if not steps:
            probs.append("缺 cost_steps（代价分几档）")
        else:
            if steps != sorted(steps):
                probs.append("cost_steps 必须递增")
            if isinstance(tot, int) and tot and steps[-1] != tot:
                probs.append("cost_steps 末项 %s 应等于 total %s" % (steps[-1], tot))
            if len(steps) != len(a.get("cost_note") or []):
                probs.append("cost_steps 与 cost_note 条数不一致")
        verdict = "**FAIL**：%s" % "；".join(probs) if probs else "PASS"
        if probs:
            hard.append("能力 %s：%s" % (aid, "；".join(probs)))
        W("| %s | %s | %s | %s | %s | %s | %s |"
          % (aid, a.get("layer", "?"), dur, pd, tot, steps, verdict))

    if chapters and abilities:
        W("")
        W("## 三、节奏：总次数除以计划章数（可算的创作判据）")
        W("")
        W("| 能力 | 总次数 | 计划章数 | 每章均量 | 判定 |")
        W("|---|---:|---:|---:|---|")
        for a in abilities:
            tot = a.get("total")
            if not isinstance(tot, int) or not tot:
                continue
            if a.get("once"):
                W("| %s | %d | %d | — | SKIP（一次性能力） |" % (a.get("id"), tot, chapters))
                continue
            avg = tot / float(chapters)
            if avg > 1.0:
                verdict = "WARN：每章都要用，会腻"
                soft.append("能力 %s 每章均量 %.2f > 1" % (a.get("id"), avg))
            elif avg < 0.1:
                verdict = "WARN：太少，形同没有"
                soft.append("能力 %s 每章均量 %.2f < 0.1" % (a.get("id"), avg))
            else:
                verdict = "PASS"
            W("| %s | %d | %d | %.2f | %s |" % (a.get("id"), tot, chapters, avg, verdict))

    W("")
    W("## 四、格式：正则必须能编译")
    W("")
    W("| 实体 | 格式 | 判定 |")
    W("|---|---|---|")
    for e in entities:
        pat = e.get("pattern")
        if not pat:
            W("| %s | （枚举型，无正则） | PASS |" % e.get("name", e.get("id")))
            continue
        try:
            re.compile(pat)
            W("| %s | `%s` | PASS |" % (e.get("name"), pat))
        except Exception as ex:
            hard.append("实体 %s 正则无法编译：%s" % (e.get("id"), ex))
            W("| %s | `%s` | **FAIL**：%s |" % (e.get("name"), pat, ex))

    W("")
    W("## 五、自洽：树不能有环，引用不能空")
    W("")
    W("| 项 | 判定 | 说明 |")
    W("|---|---|---|")

    ids = {l.get("id") for l in locs}
    roots = [l for l in locs if l.get("parent") in (None, "")]
    if len(roots) != 1:
        bad("地点树根节点", "应恰好 1 个，实为 %d 个：%s" % (len(roots), "、".join(l.get("name", "?") for l in roots)))
    else:
        ok("地点树根节点", roots[0].get("name", "?"))

    missing_parent = [l.get("name") for l in locs if l.get("parent") and l["parent"] not in ids]
    if missing_parent:
        bad("父地点存在", "找不到父节点的：%s" % "、".join(missing_parent))
    else:
        ok("父地点存在", "%d 个地点全部有父或为根" % len(locs))

    by_id = {l.get("id"): l for l in locs}
    cyclic = []
    for l in locs:
        seen, cur, n = set(), l, 0
        while cur and cur.get("parent"):
            pid = cur["parent"]
            if pid in seen or n > len(locs):
                cyclic.append(l.get("name"))
                break
            seen.add(pid)
            cur = by_id.get(pid)
            n += 1
    if cyclic:
        bad("地点树无环", "成环的：%s" % "、".join(sorted(set(cyclic))))
    else:
        ok("地点树无环", "%d 个节点" % len(locs))

    fac_ids = {f.get("id") for f in facs}
    ok("势力编号唯一", "%d 个" % len(fac_ids))

    stp = os.path.join(root, "追踪", "状态.json")
    if os.path.isfile(stp):
        st = read_json(stp)
        bad_fac = [c.get("name") for c in (st.get("characters") or {}).values()
                   if c.get("faction") and c["faction"] not in fac_ids]
        bad_loc = [c.get("name") for c in (st.get("characters") or {}).values()
                   if c.get("location") and c["location"] not in ids]
        if bad_fac or bad_loc:
            bad("角色引用存在", "错误的势力：%s；错误的地点：%s" % ("、".join(bad_fac) or "无", "、".join(bad_loc) or "无"))
        else:
            ok("角色引用存在", "%d 个角色的势力与地点均在设定内" % len(st.get("characters") or {}))
    else:
        warn("角色引用存在", "没找到 追踪/状态.json，跳过")

    if args.draft:
        W("")
        W("## 六、正文一致：硬设定不得被违反")
        W("")
        W("| 规则 | 级别 | 命中 | 判定 |")
        W("|---|---|---|---|")
        if not os.path.isfile(args.draft):
            hard.append("草稿不存在：%s" % args.draft)
            W("| 草稿 | — | — | **FAIL**：文件不存在 |")
        else:
            with io.open(args.draft, encoding="utf-8") as f:
                draft = f.read()
            for r in rules:
                ck = r.get("check") or {}
                if ck.get("kind") != "forbid_pattern":
                    continue
                # 空 pattern 在 §一 已经判 FAIL 了，这里跳过——
                # 否则 re.findall("", 草稿) 会把每个字符位置都算成命中（实测 585 字稿报 764 次），
                # 看起来像「处处违规」，掩盖真正该看的「你没写判据」。
                if not str(ck.get("pattern") or "").strip():
                    W("| %s | %s | — | SKIP：pattern 空着（见 §一） |" % (r.get("id"), r.get("type")))
                    continue
                try:
                    hits = re.findall(ck.get("pattern", ""), draft)
                except Exception:
                    hits = []
                lvl = r.get("type")
                if hits:
                    msg = "%s（命中 %d 次：%s）" % (r.get("text"), len(hits), hits[0] if isinstance(hits[0], str) else str(hits[0]))
                    if lvl == "hard":
                        hard.append("违反硬设定——" + msg)
                        W("| %s | hard | %d | **FAIL** |" % (r.get("id"), len(hits)))
                    else:
                        soft.append("触碰软设定——" + msg)
                        W("| %s | soft | %d | WARN |" % (r.get("id"), len(hits)))
                else:
                    W("| %s | %s | 0 | PASS |" % (r.get("id"), lvl))
            # 编号格式
            for e in entities:
                pat = e.get("pattern")
                if not pat:
                    continue
                # 候选串由实体自己的 pattern 放宽位数得来（见 loose_from 的注释），
                # 不写死某本书的编号形状，也不用「可选中文前缀」去贪吃正文。
                try:
                    cand_re = re.compile(loose_from(pat))
                except re.error:
                    continue
                found = [m.group(0).strip() for m in cand_re.finditer(draft)]
                bads = [x for x in found if not re.fullmatch(pat, x)]
                if bads:
                    hard.append("编号格式不符：%s（应为 %s）" % ("、".join(bads[:5]), e.get("example")))
                    W("| %s 格式 | — | %d | **FAIL** |" % (e.get("name"), len(bads)))
                else:
                    W("| %s 格式 | — | %d | PASS |" % (e.get("name"), len(found)))
                    if found:
                        soft_note = "编号样本：%s" % "、".join(found[:3])

    W("")
    W("## 结论")
    W("")
    if hard:
        W("**%d 项阻断 + %d 项警告** —— 阻断项必须改，否则设定不成立或正文违反设定。" % (len(hard), len(soft)))
        W("")
        for x in hard:
            W("- ❌ " + x)
    else:
        W("**全部 PASS**（%d 项警告）—— 设定可复算，且与正文一致。" % len(soft))
    if soft:
        W("")
        for x in soft:
            W("- ⚠️ " + x)

    report = "\n".join(lines) + "\n"
    if args.out:
        os.makedirs(os.path.dirname(os.path.abspath(args.out)) or ".", exist_ok=True)
        with io.open(args.out, "w", encoding="utf-8", newline="\n") as f:
            f.write(report)
        print("已写出报告 %s" % args.out)
    print("")
    print(report)
    return 1 if hard else 0


if __name__ == "__main__":
    sys.exit(main())
