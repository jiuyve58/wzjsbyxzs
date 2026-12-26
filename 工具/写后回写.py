#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""写后回写：从本章正文里抽出状态变化，生成可核对的草稿，再合并进 状态.json。

为什么不是「全自动」：
  从正文推断「谁知道了什么」必然带误差。自动写进权威状态，等于让机器的误判
  变成下一章的既成事实——那比不写更糟。所以本脚本的定位是
  **把人从「从头填」降到「核对勾选」**：机器给候选，人删掉错的，再 merge。

用法：
  python 工具/写后回写.py --draft 项目/正文/第012章.md --chapter 12
  #  → 生成 项目/追踪/回写草稿-第012章.json，逐条带证据，人工核对
  python 工具/写后回写.py --draft ... --chapter 12 --merge
  #  → 幂等合并进 状态.json（已存在的跳过），之后照常 commit

退出码：0 正常；2 草稿有语法错误；3 输入不合法
"""
from __future__ import annotations

import argparse
import io
import json
import os
import re
import sys

CJK = re.compile(r"[\u4e00-\u9fff]")
SENT_SPLIT = re.compile(r"[。！？…\n]+")

# 认知动词：出现这些词，说明句子里有「某人知道了某事」
KNOW_VERBS = ("知道", "发现", "明白", "意识到", "想起", "记起", "认出", "认识",
              "记得", "确认", "原来", "终于懂", "看穿", "猜到", "这才明白")
# 移动动词：位置变化候选
MOVE_VERBS = ("走进", "走进", "离开", "回到", "赶到", "来到", "退到", "逃出",
              "爬上", "进入", "踏进", "退出")
# 伏笔信号
NOT_NAME = set("""老人 老太 老头 老娘 老婆 老公 老板 老师 老实 老家 老远 老半天 老东西
小伙 小姑 小姐 小时 小心 小声 小半 小家伙 小时候 小孩子 小子 小命""".split())
SURNAME_CHARS = set("""赵钱孙李周吴郑王冯陈褚卫蒋沈韩杨朱秦尤许何吕施张孔曹严华金魏陶姜
谢邹喻柏窦章云苏潘葛范彭鲁韦马苗方俞任袁柳鲍史唐薛雷贺倪汤罗毕郝安常傅卞齐康伍余
顾孟平黄穆萧尹姚邵汪毛米贝明戴谈宋庞熊纪舒项祝董梁杜阮蓝闵席季麻强贾路娄江童颜郭
梅盛林钟徐邱骆高夏蔡田樊胡凌霍万卢莫房裘解应宗丁宣邓郁单杭洪包诸左石崔吉龚程邢裴
陆荣翁惠曲封靳段侯全班秋仲伊宫宁仇甘厉祖武符刘景詹束龙叶幸司黎薄印白蒲从鄂索咸赖
卓屠蒙池乔翟谭贡劳姬申扶冉雍桑桂牛寿通边燕冀浦尚农温庄晏柴瞿阎慕连茹艾鱼容向古易
慎戈廖庾居衡步都耿满弘匡国文寇广禄阙东欧沃利蔚越隆师巩聂晁勾敖融冷辛那简饶曾沙鞠
丰巢关相查荆红游权盖益桓""")
HOOK_HINTS = ("还不知道", "不知道的", "没有告诉", "始终没说", "没有解释",
              "留着", "日后", "总有一天", "迟早", "将来", "下一次")


def project_root(arg):
    if arg:
        return os.path.abspath(arg)
    here = os.path.dirname(os.path.abspath(__file__))
    return os.path.join(os.path.dirname(here), "项目")


def load_state(root):
    p = os.path.join(root, "追踪", "状态.json")
    with io.open(p, encoding="utf-8") as f:
        return json.load(f), p


def all_names(state):
    """name -> cid，含别名"""
    m = {}
    for cid, c in (state.get("characters") or {}).items():
        if c.get("name"):
            m[c["name"]] = cid
        for a in (c.get("aliases") or []):
            if a.get("name"):
                m[a["name"]] = cid
    return m


def strip_dialogue(text):
    """去掉引号内的对白。事实来自叙述，不来自人物说的话——
    否则「我不知道」「我记得清清楚楚」会被登记成剧情事实。"""
    return re.sub(r"[「“][^」”]{0,200}[」”]", "", text)


def sentences(text):
    out = []
    for s in SENT_SPLIT.split(text):
        s = s.strip(" \t　")
        if len(CJK.findall(s)) >= 4:
            out.append(s)
    return out


def extract(draft, state, chapter):
    names = all_names(state)
    facts = state.get("facts") or {}
    hooks = state.get("hooks") or []

    present = sorted({cid for nm, cid in names.items() if nm in draft})
    known_texts = {v.get("text", "") for v in facts.values()}

    # ---- 新人名候选
    # 只认「双字以上的动作词」且用 lookahead（不吃掉动作词本身），再加姓氏锚定。
    # 单字动作（说/道/看/走/躺）会把「四仰八叉躺」「胖这才知道」整段吞成名字。
    new_names = []
    # 先把已建档的名字挖成占位符：否则「老陈摇了摇头」会被切成「陈摇了」，
    # 每章都多一个假角色（实测第 002 章就中了一次）。
    masked = draft
    for _nm in sorted(names, key=len, reverse=True):
        if _nm:
            masked = masked.replace(_nm, "〇" * len(_nm))
    for mm in re.finditer(
            r"([\u4e00-\u9fff]{2,3})(?=说道|开口|问道|笑道|冷笑|抬头|低头|转身|点头|摇头|叹气|皱眉"
            r"|走过来|走过来两步|站起来|凑过来|转过身|蹲下|直起身|弯腰|探了探|看了一眼|瞥了一眼)",
            masked):
        nm = mm.group(1)
        if nm in names or nm in known_texts:
            continue
        is_title = bool(re.fullmatch(r"[老小][\u4e00-\u9fff]{1,2}", nm)) and nm not in NOT_NAME
        if not is_title and (nm[0] not in SURNAME_CHARS
                             or nm[0] in "他她它你我这那其该此每各"):
            continue
        if nm in [x["name"] for x in new_names]:
            continue
        new_names.append({"name": nm, "evidence": (nm + "…")[:24]})

    # ---- 认知句 → 事实候选
    # 支持段内代词回指：中文小说里「他认识这张脸」比写全名常见得多。
    # 只在本段内回指，不跨段——跨段回指需要共指消解，规则版做不准。
    fact_cands = []
    for para in [p for p in strip_dialogue(draft).split("\n") if p.strip()]:
        recent = None
        for nm in names:
            if nm in para:
                recent = nm
                break
        for s in sentences(para):
            if not any(v in s for v in KNOW_VERBS):
                continue
            who = [nm for nm in names if nm in s]
            if not who and recent:
                who = [recent]
            if not who:
                continue
            if s in known_texts:
                continue
            fact_cands.append({
                "text": s[:60],
                "knows_by": [names[w] for w in who],
                "evidence": s[:40],
            })

    # ---- 伏笔候选：含伏笔信号，或章末最后两段带悬念标点
    hook_cands = []
    tail = "\n".join([p for p in draft.split("\n") if p.strip()][-2:])
    for s in sentences(draft):
        if any(h in s for h in HOOK_HINTS) and len(CJK.findall(s)) >= 6:
            hook_cands.append({"text": s[:50], "why": "含未解信号"})
    for s in sentences(tail):
        if re.search(r"[？…—]", s) and len(CJK.findall(s)) >= 6:
            if not any(s[:20] == h["text"][:20] for h in hook_cands):
                hook_cands.append({"text": s[:50], "why": "章末悬念"})
    # 两个字段必须人工填：
    #   due_chapter      —— 应兑章（不填会默认 +5，那是占位不是决定）
    #   reveal_keywords  —— 答案会用到的那几个词，追踪校验.py 靠它查「提前兑现」
    for hc in hook_cands:
        hc["function"] = "promise"   # 也可是 clue / proof / key / hidden_card / cost / constraint
        hc["holder"] = ""            # 挂在谁手里（char_00X），不知道就留空
        hc["due_chapter"] = None
        hc["reveal_keywords"] = []
    hook_cands = hook_cands[:5]

    # ---- 位置变化候选
    move_cands = []
    for s in sentences(draft):
        if any(v in s for v in MOVE_VERBS):
            who = [nm for nm in names if nm in s]
            if who:
                move_cands.append({"who": names[who[0]], "text": s[:50]})

    # ---- 未兑伏笔在正文里的兑现线索
    paid_cands = []
    for h in hooks:
        if h.get("paid_chapter"):
            continue
        key = (h.get("text") or "")[:6]
        if key and key in draft:
            paid_cands.append({"hook_id": h.get("id"), "text": h.get("text"),
                               "hit": key})

    return {
        "chapter": chapter,
        "_readme": "核对后删掉不需要的条目，再跑 --merge。留着的会被写进 状态.json。",
        "present_characters": present,
        "new_characters": new_names,
        "facts": fact_cands,
        "hooks": hook_cands,
        "possible_paid": paid_cands,
        "possible_hinted": [],
        "moves": move_cands,
        "unconfirmed": [
            "「新角色」只是从『名字 + 动作』猜的，可能是地名或误抽，核对后再留",
            "「事实」来自含认知动词的句子，需要判断是不是真的「读者也知道了」",
            "「伏笔」的应兑章要自己填，不填则默认 5 章后并标 TODO",
            "「伏笔」的 reveal_keywords 也要自己填（答案会用到的那几个词）。"
            "不填，追踪校验.py 就查不出「提前兑现」——它会跳过并在末尾提示",
            "「伏笔」的 function/holder 要自己填：function 是这条线的功能（promise 伏笔 / "
            "clue 线索 / proof 证据 / hidden_card 底牌 / cost 代价），holder 是它挂在谁手里",
            "本章只「提了一嘴、没兑」的线，填进 possible_hinted（状态会从已埋设变已提示，"
            "不算兑现）；确定不兑的，手改 status=failed 并写 failed_reason",
        ],
    }


def merge(state, draft_obj, chapter):
    changed = {"characters": 0, "facts": 0, "hooks": 0, "knows": 0}

    # 新角色：默认「功能角色」，档位待人工改
    for nc in draft_obj.get("new_characters", []):
        nm = nc["name"]
        if any(c.get("name") == nm for c in (state.get("characters") or {}).values()):
            continue
        cid = "char_%03d" % (len(state.setdefault("characters", {})) + 1)
        state["characters"][cid] = {
            "name": nm, "aliases": [], "tier": "功能角色",
            "identities": [], "status": [{"text": "活跃", "chapter": chapter}],
            "location": "", "faction": "",
            "wants": "", "fears": "", "cannot_admit": "",
            "voice": {"self_ref": "", "tic": ""}, "arc_anchor": "", "knows": [],
        }
        changed["characters"] += 1

    # 事实（去重按 text 前 20 字）
    exist = [v.get("text", "")[:20] for v in (state.get("facts") or {}).values()]
    for fc in draft_obj.get("facts", []):
        if fc["text"][:20] in exist:
            continue
        fid = "fact_%03d" % (len(state.setdefault("facts", {})) + 1)
        state["facts"][fid] = {"text": fc["text"], "revealed_to_reader_chapter": chapter}
        exist.append(fc["text"][:20])
        changed["facts"] += 1
        for cid in fc.get("knows_by", []):
            c = state["characters"].get(cid)
            if c is not None and fid not in c.setdefault("knows", []):
                c["knows"].append(fid)
                changed["knows"] += 1

    # 伏笔（去重按 text 前 10 字）
    def _hook_dup(cand, hs):
        c8 = cand[:8]
        for h in hs:
            t8 = (h.get("text") or "")[:8]
            if c8 and t8 and (c8 in (h.get("text") or "") or t8 in cand):
                return True
        return False

    for hc in draft_obj.get("hooks", []):
        if _hook_dup(hc["text"], state.get("hooks", [])):
            continue
        hid = "hk_%03d" % (len(state.setdefault("hooks", [])) + 1)
        state["hooks"].append({
            "id": hid, "text": hc["text"],
            # function：这条线在故事里是什么功能（promise 伏笔 / clue 线索 /
            # proof 证据 / key 关键凭证 / hidden_card 底牌 / cost 代价 / constraint 限制）
            "function": hc.get("function") or "promise",
            # holder：这条线挂在谁手里（char_00X）。空字符串＝不挂在任何角色身上
            "holder": hc.get("holder") or "",
            "planted_chapter": chapter,
            # 存储态 5 选 1：setup / hinted / pending_payoff / paid_off / failed
            "status": hc.get("status") or "setup",
            "due_chapter": int(hc.get("due_chapter") or (chapter + 5)),
            "hinted_chapters": [],
            "paid_chapter": None,
            "reveal_keywords": [k for k in (hc.get("reveal_keywords") or []) if k],
            "events": [{"chapter": chapter, "type": "introduced"}],
        })
        changed["hooks"] += 1

    # 已兑现标记
    for pc in draft_obj.get("possible_paid", []):
        for h in state.get("hooks", []):
            if h.get("id") == pc.get("hook_id") and not h.get("paid_chapter"):
                h["paid_chapter"] = chapter
                h["status"] = "paid_off"
                h.setdefault("events", []).append({"chapter": chapter, "type": "revealed"})
                changed["hooks"] += 1

    # 已提示标记：提了一嘴但还没兑（状态从 setup → hinted）
    for ph in draft_obj.get("possible_hinted", []):
        for h in state.get("hooks", []):
            if h.get("id") == ph.get("hook_id") and h.get("status") == "setup":
                h["status"] = "hinted"
                h.setdefault("hinted_chapters", []).append(chapter)
                h.setdefault("events", []).append({"chapter": chapter, "type": "hinted"})
                changed["hooks"] += 1

    return changed


def main(argv=None):
    ap = argparse.ArgumentParser(description="写后回写：抽变化 → 草稿 → 合并")
    ap.add_argument("--draft", required=True)
    ap.add_argument("--chapter", type=int, required=True)
    ap.add_argument("--root")
    ap.add_argument("--merge", action="store_true", help="合并进 状态.json（幂等）")
    ap.add_argument("--out", help="草稿输出路径（默认 追踪/回写草稿-第NNN章.json）")
    args = ap.parse_args(argv)

    root = project_root(args.root)
    if not os.path.isfile(args.draft):
        sys.stderr.write("找不到草稿：%s\n" % args.draft)
        return 3
    state, sp = load_state(root)
    with io.open(args.draft, encoding="utf-8") as f:
        draft = f.read()

    out = args.out or os.path.join(root, "追踪", "回写草稿-第%03d章.json" % args.chapter)
    os.makedirs(os.path.dirname(out), exist_ok=True)

    # --merge 必须读「已核对过的草稿」，不能重新抽一遍 ——
    # 否则人工删掉的误抽会被重新生成并合并进去（实测发生过：对话截断与假伏笔被灌回状态）。
    if args.merge and os.path.isfile(out):
        with io.open(out, encoding="utf-8") as f:
            obj = json.load(f)
        print("读入已核对的草稿：%s" % os.path.relpath(out, root))
    else:
        obj = extract(draft, state, args.chapter)
        with io.open(out, "w", encoding="utf-8", newline="\n") as f:
            json.dump(obj, f, ensure_ascii=False, indent=2)

    print("回写草稿：%s" % os.path.relpath(out, root))
    print("  出场角色 %d · 新角色候选 %d · 事实候选 %d · 伏笔候选 %d · 兑现线索 %d · 移动 %d"
          % (len(obj["present_characters"]), len(obj["new_characters"]),
             len(obj["facts"]), len(obj["hooks"]), len(obj["possible_paid"]),
             len(obj["moves"])))

    if not args.merge:
        print("\n下一步：打开草稿删掉错的，再跑同一条命令加 --merge。")
        return 0

    changed = merge(state, obj, args.chapter)
    with io.open(sp, "w", encoding="utf-8", newline="\n") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)
    print("\n已合并：新角色 %d · 新事实 %d · 新伏笔 %d · 已知更新 %d"
          % (changed["characters"], changed["facts"], changed["hooks"], changed["knows"]))
    print("接着跑：python 工具/追踪提交.py commit --chapter %d --tail \"本章最后一句\""
          % args.chapter)
    return 0


if __name__ == "__main__":
    sys.exit(main())
