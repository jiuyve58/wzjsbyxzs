# -*- coding: utf-8 -*-
"""判据自测：给每一项造一个「必然超限」的样本，看它是不是真的会 FAIL。

为什么需要它
------------
2026-10-22 到 10-23 连续发现三例「判据在算、在报数、但不拦」：
  ① `文学腔比喻收尾` 的 compute_metrics 从未计算它 → 恒 0 恒 PASS
  ② 包体自检的清单门禁因为文档改格式而 listed=0 → 一路静默通过
  ③ 去 AI 腔 5 + 故事层 2 被写在同一个循环里，统一 soft=True → 永不 FAIL（超限也只报 WARN）

三次都不是「阈值调错」，是**判据没接上**。人读代码查不出这类错——必须让它真的跑一遍。

用法
----
    python 工具/判据自测.py --fingerprint 作品/作品-01/文风指纹.json
    python 工具/判据自测.py --fingerprint ... --only sim_abs_per_10k,frag_cluster
    python 工具/判据自测.py --fingerprint ... --json 自检结果.json

退出码：0 = 全部判据都能按声明的等级触发；1 = 有判据是「死」的或等级不符；
        3 = 指纹缺基准，部分判据未判定（**不是判据坏了**，先补算语感指标）。

设计约束
--------
- **只验「能不能触发」，不验「阈值合不合理」**。后者要用作者自己的章跑误杀率（见 `局限与边界.md`）。
- 每个样本 600–1800 汉字，够让密度型判据越过上限；碎句化样本必须 ≥1500（判据本身对短稿跳过）。
- 样本会同时触发多项，这是允许的——只看「目标项」的判定。
"""

import argparse
import importlib.util
import io
import json
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
AUDIT = os.path.join(HERE, "文风审计.py")
CJK = re.compile(r"[\u4e00-\u9fff]")


# --------------------------------------------------------------------------
# 样本构造
# --------------------------------------------------------------------------
def n_cjk(s):
    return len(CJK.findall(s))


def fill(sent, target=900, sep="\n\n"):
    """把一句话重复到约 target 个汉字。"""
    out, c = [], 0
    while c < target:
        out.append(sent)
        c += max(1, n_cjk(sent))
    return sep.join(out)


LONG_LINE = (
    "他站在那道被雨水反复冲刷过的石阶最下面一级，抬头看着山门上方那块已经斜挂了很多年、"
    "漆皮一块一块往下掉的旧匾额，忽然想起自己第一次走上这条台阶的那个下午也是这样的天气，"
    "风从山谷里往上灌，把衣角吹得贴在腿上，凉得让人说不出话来，而那时候他什么都不知道。"
)
SHORT_LINE = "他走了。风停了。天亮了。"
FRAG_PARA = "他走了。\n\n风停了。\n\n天亮了。"


def S_long_sent(base=900):
    return fill(LONG_LINE, base)


def S_short_sent(base=900):
    return fill(SHORT_LINE, base)


def S_mixed_sent(base=900):
    """句长忽长忽短 → 标准差大。"""
    unit = LONG_LINE + SHORT_LINE
    return fill(unit, base)


def S_short_para(base=900):
    """段很短（≤12 字），但句子不短 → 只打段长相关项。"""
    return fill("他站在那里看着远处的山。", base)


def S_quote_para(base=900):
    """每段以引号开头 → 引号段占比高。"""
    return fill("「走吧。」他抬手把门推开，走了出去。", base)


def S_dialog(base=900):
    """对白字数占比高。"""
    return fill("「你来了。」\n「我来了。」\n「坐吧。」\n「不坐了。」", base)


def S_comma(base=900):
    """逗号极多、句号极少。"""
    return fill("他看着那扇门，门后的光，光里的影子，影子上的尘，尘落在他的肩上，他没有动，也没有说话，", base)


def S_oral(base=900):
    return fill("他说吧，这事儿啊，你甭管啦，咱也不知道呢，唉，算了吧。", base)


def S_brack(base=900):
    return fill("他抬手（这动作他练过很多遍）把门推开（门轴有点涩），走了出去（外面在下雨）。", base)


def S_excl(base=900):
    return fill("他冲了出去！风很大！雨很大！他什么都看不见！他还在跑！", base)


def S_sim(base=900):
    return fill("他的眼神像刀，像铁，像被磨过的旧铜，像冬天里冻住的河面，像一截断掉的绳子。", base)


def S_sim_lit(base=900):
    return fill("那道剑光宛如一线天光，犹如白练横空，好似要把整座山劈成两半，宛若神明垂目。", base)


def S_long_ratio(base=900):
    return fill(LONG_LINE, base)


def S_dingzhen(base=900):
    return fill("那天的风很平，平得没有起伏。那道光很凉，凉得不像白天。", base)


# ---- 去 AI 腔 + 故事层 ----
def S_fanan(base=900):
    return fill("他不是不想去，而是不敢去。这并非胆怯，而是清醒。与其说他在等，不如说他在拖。", base)


def S_sim_abs(base=900):
    return fill("他沉默下来，像命运一样沉默。他抬起头，像时间一样缓慢，像孤独一样空旷。", base)


def S_de_stack(base=900):
    return fill("他那件洗得发白的旧棉袄的袖口上沾着一点暗红的痕迹。", base)


def S_abs_tail(base=900):
    return fill("他坐了下来。一种说不出的感觉涌上心头，在胸口慢慢弥漫开来，笼罩着整个屋子。", base)


def S_vague(base=900):
    return fill("他心里有一种难以名状的东西，说不清，道不明，是莫名的烦躁，也是说不出的空。", base)


def S_epiphany(base=900):
    return fill("他恍然大悟。他终于明白了。他这才明白过来，瞬间明白了一切，总算明白师父的意思。", base)


def S_coincidence(base=900):
    return fill("正好这时有人路过，恰好带着伞，正巧认得他，凑巧又顺路，没想到还真成了。", base)


# ---- 签名保护带（上限型）----
def S_dash(base=900):
    return fill("他没有回头——不是不想——是不敢——风从背后追上来——把他推着往前走。", base)


def S_ellip(base=900):
    return fill("他张了张嘴……又想说什么……最后还是没说……风停了……雨也停了……", base)


def S_quest(base=900):
    return fill("为什么？他问自己。为什么是我？为什么不能是别人？他做错了什么？谁又能回答？", base)


def S_dun3(base=900):
    return fill("他带了刀、剑、枪、鞭、锤，还有一张弓、两壶箭、三包药、四面旗。", base)


def S_fanan_plain(base=900):
    return fill("不是他不想去，是他不敢去。不是他不懂，是他装不懂。不是没机会，是机会太晚。", base)


def S_stru_same(base=900):
    return fill("他抬手。他转身。他低头。他停住。他呼吸。他等待。他沉默。他离开。", base)


def S_head_low(base=900):
    """段首零主语率要低 → 每段都以「他」起句。"""
    return fill("他抬手把门推开，走了出去。", base)


# ---- 聚集 / 位置 ----
def S_frag(base=1700):
    return fill(FRAG_PARA, base)


def S_multi_mark(base=900):
    """同一段里塞 ≥2 种 AI 标记。"""
    unit = ("他沉默下来，像命运一样沉默。他不是不想说，而是说不出口。"
            "一种难以名状的东西涌上心头。")
    return fill(unit, base)


def S_consecutive(base=900):
    """连续多段各带一种标记。"""
    unit = ("他坐了下来。一种说不出的感觉涌上心头。\n\n"
            "他抬起头。那不是光，而是雾。\n\n"
            "他没有动。心里空得难以名状。\n\n"
            "他闭上眼睛。像时间一样缓慢。")
    return fill(unit, base)


def S_chapter_end(base=900):
    """最后 3 段塞满标记，前面干净。"""
    front = fill("他抬手把门推开，走了出去，风从外面灌进来，衣角贴在腿上。", 700)
    tail = ("\n\n他站了很久。\n\n一种说不出的感觉涌上心头，难以名状。\n\n"
            "他不是不想走，而是走不动。像命运一样。")
    return front + tail


# ---- 词表 ----
def S_half_punct(base=900):
    return fill("他说,这不行.风很大,雨也很大;他还是在跑:一直跑.", base)


def S_banned(banned, base=900):
    """禁用词命中：把禁用词表前几个词轮着用。"""
    words = [w for w in banned if 2 <= len(w) <= 6][:8] or ["眼中闪过一丝"]
    out, i, c = [], 0, 0
    while c < base:
        w = words[i % len(words)]
        s = "他%s，然后转过身去，什么也没有说。" % w
        out.append(s)
        c += n_cjk(s)
        i += 1
    return "\n\n".join(out)


def S_must_low(base=900):
    """必现词命中密度低于下限：通篇不含（尽量）必现词。"""
    return fill("桌上的苹果有点凉，窗外的天气很好，门开着，椅子摆在屋子中间。", base)


def S_dialog_verb(base=900):
    """有对白但不挂作者对话动词。"""
    return fill("「你来了。」\n「我来了。」\n「坐。」\n「不坐。」", base)


# --------------------------------------------------------------------------
# 判据清单：key -> (中文名, 期望等级, 样本构造)
# --------------------------------------------------------------------------
def build_cases(fp):
    banned = (fp.get("banned_list") or []) if isinstance(fp, dict) else []
    return [
        # 16 项节奏量：超区间 → WARN（不阻断）
        ("sent_mean", "平均句长", "WARN", S_long_sent),
        ("sent_sd", "句长标准差", "WARN", S_mixed_sent),
        ("sent_short_ratio", "短句占比", "WARN", S_short_sent),
        ("para_med", "段长中位数", "WARN", S_short_para),
        ("short_para_ratio", "短段占比", "WARN", S_short_para),
        ("punct_per_10k", "！？… 密度", "WARN", S_excl),
        ("dialog_ratio", "对话字数占比", "WARN", S_dialog),
        ("comma_period", "逗号/句号比", "WARN", S_comma),
        ("oral_per_10k", "口语标记密度", "WARN", S_oral),
        ("brack_per_10k", "括号吐槽密度", "WARN", S_brack),
        ("em_per_10k", "感叹号密度", "WARN", S_excl),
        ("sim_per_10k", "比喻标记密度", "WARN", S_sim),
        ("sim_lit_per_10k", "文言比喻词密度", "WARN", S_sim_lit),
        ("sent_long_ratio", "长句占比", "WARN", S_long_ratio),
        ("quote_para_ratio", "引号段占比", "WARN", S_quote_para),
        ("dingzhen_per_10k", "同字接龙密度", "WARN", S_dingzhen),
        # 去 AI 腔 5 + 故事层 2：超区间 → FAIL（必须阻断）
        ("fanan_per_10k", "翻案腔密度", "FAIL", S_fanan),
        ("sim_abs_per_10k", "抽象喻体密度", "FAIL", S_sim_abs),
        ("de_stack_per_10k", "层叠的「的」密度", "FAIL", S_de_stack),
        ("abs_tail_per_10k", "抽象收尾密度", "FAIL", S_abs_tail),
        ("vague_per_10k", "说不清式密度", "FAIL", S_vague),
        ("epiphany_per_10k", "顿悟式转折密度", "FAIL", S_epiphany),
        ("coincidence_per_10k", "巧合标记密度", "FAIL", S_coincidence),
        # 签名保护带：上限型必须 FAIL
        ("dash_per_10k", "破折号密度", "FAIL", S_dash),
        ("ellip_per_10k", "省略号密度", "FAIL", S_ellip),
        ("quest_per_10k", "问号密度", "FAIL", S_quest),
        ("dun3_per_10k", "三连顿号密度", "FAIL", S_dun3),
        ("fanan_plain_per_10k", "「不是X是Y」密度", "FAIL", S_fanan_plain),
        ("stru_same_pct", "相邻句同构率", "FAIL", S_stru_same),
        # 下限型：值低 → WARN
        ("head_nosubj_pct", "段首零主语率", "WARN", S_head_low),
        # 聚集 / 位置
        ("frag_cluster", "碎句化聚集", "FAIL", S_frag),
        ("half_punct", "半角标点混入", "FAIL", S_half_punct),
    ], [
        # 词表三项（名字不同、走另一条代码路径）
        ("禁用词命中", "FAIL", lambda: S_banned(banned)),
        ("必现词命中密度", "FAIL", S_must_low),
        ("对话动词命中", "WARN", S_dialog_verb),
    ]


WORD_CASES = ["段内多标记（≥2 种同段）", "连续聚集（最长连续有标段）", "章末 AI 腔（最后 3 段）"]


# --------------------------------------------------------------------------
# 前置条件：这份指纹里，有没有这 38 项判据要用的基准
#
# 2026-10-24 加。起因：拿一份旧包（生成于 sig_bands 引入之前）的指纹跑自测，
# 14 项报「未出现」，结论写成「判据写了但没接上」——**误诊**。
# 真实原因是那份指纹缺 `sig_bands` 与结构量基准，这 14 项按设计根本没跑
# （`文风审计.py` 会明写「未运行」，那才是正确行为）。
# 判据自测不能把「没基准」说成「判据死」，否则买家拿旧包会以为 skill 坏了。
#
# 两个集合都从 `文风审计.py` 读，不在这里另写一份清单——
# 同一判据两处实现，改一处漏一处正是本项目最常复发的那类缺陷。
# --------------------------------------------------------------------------
def _load_audit_mod():
    spec = importlib.util.spec_from_file_location("_wf_audit_for_probe", AUDIT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def fp_prereq(fp):
    """返回 (缺 sig_bands 的判据 key 集合, 缺结构量基准的判据 key 集合)。"""
    mod = _load_audit_mod()
    sig_keys = [c[0] for c in mod.SIG_CHECKS]
    struct_keys = [c[0] for c in mod.STRUCT_CHECKS]
    sig_bands = (fp or {}).get("sig_bands") or {}
    base = (fp or {}).get("metrics") or {}
    no_sig = set(k for k in sig_keys if not sig_bands.get(k))
    no_band = set(k for k in struct_keys if k not in base)
    return no_sig, no_band


# --------------------------------------------------------------------------
# 执行
# --------------------------------------------------------------------------
def run_audit(draft, fingerprint, tmpdir):
    out = os.path.join(tmpdir, "r.json")
    cmd = [sys.executable, AUDIT, "--draft", draft, "--fingerprint", fingerprint,
           "--json", out]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if not os.path.exists(out):
        return None, (r.stderr or r.stdout or "")[-400:]
    with io.open(out, encoding="utf-8") as f:
        return json.load(f), ""


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    ap = argparse.ArgumentParser()
    ap.add_argument("--fingerprint", required=True)
    ap.add_argument("--only", default="", help="只测这些 key/名称，逗号分隔")
    ap.add_argument("--json", dest="json_out", default="")
    ap.add_argument("--keep", default="", help="保留样本的目录（调试用）")
    a = ap.parse_args()

    fp_path = os.path.abspath(a.fingerprint)
    with io.open(fp_path, encoding="utf-8") as f:
        fp = json.load(f)

    struct_cases, word_cases = build_cases(fp)
    only = set(x.strip() for x in a.only.split(",") if x.strip())

    import tempfile
    tmpdir = a.keep or tempfile.mkdtemp(prefix="selftest_")
    os.makedirs(tmpdir, exist_ok=True)

    rows = []
    no_sig, no_band = fp_prereq(fp)
    for key, name, expect, builder in struct_cases:
        if only and key not in only and name not in only:
            continue
        if key in no_sig or key in no_band:
            rows.append({"key": key, "name": name, "expect": expect,
                         "actual": "未跑", "ok": False, "skipped": True,
                         "note": "指纹缺 sig_bands" if key in no_sig else "指纹缺结构量基准"})
            continue
        text = builder()
        draft = os.path.join(tmpdir, "case_%s.txt" % key)
        with io.open(draft, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        res, err = run_audit(draft, fp_path, tmpdir)
        if res is None:
            rows.append({"key": key, "name": name, "expect": expect,
                         "actual": "运行失败", "ok": False, "note": err})
            continue
        got = None
        for r in res.get("structural", []):
            if r.get("key") == key:
                got = r.get("status")
                break
        rows.append({"key": key, "name": name, "expect": expect,
                     "actual": got or "未出现", "ok": (got == expect),
                     "value": next((r.get("value") for r in res.get("structural", [])
                                    if r.get("key") == key), None)})

    # 词表三项：判据名在 word_lists 里
    for name, expect, builder in word_cases:
        if only and name not in only:
            continue
        text = builder()
        draft = os.path.join(tmpdir, "word_%s.txt" % name[:6])
        with io.open(draft, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        res, err = run_audit(draft, fp_path, tmpdir)
        got = None
        if res:
            for r in res.get("word_lists", []):
                if r.get("name") == name:
                    got = r.get("status")
                    break
        rows.append({"key": name, "name": name, "expect": expect,
                     "actual": got or "未出现", "ok": (got == expect)})

    # 三项位置/聚集判据：样本专用，按名字匹配
    POS_CASES = [
        ("段内多标记（≥2 种同段）", "FAIL", S_multi_mark, "2"),
        ("连续聚集（最长连续有标段）", "FAIL", S_consecutive, "4"),
        ("章末 AI 腔（最后 3 段）", "FAIL", S_chapter_end, "end"),
    ]
    for name, expect, builder, tag in POS_CASES:
        if only and name not in only:
            continue
        text = builder()
        draft = os.path.join(tmpdir, "pos_%s.txt" % tag)
        with io.open(draft, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        res, err = run_audit(draft, fp_path, tmpdir)
        got = None
        if res:
            for r in res.get("word_lists", []):
                if r.get("name") == name:
                    got = r.get("status")
                    break
        rows.append({"key": name, "name": name, "expect": expect,
                     "actual": got or "未出现", "ok": (got == expect)})

    skipped = [r for r in rows if r.get("skipped")]
    dead = [r for r in rows if not r["ok"] and not r.get("skipped")]
    w = sys.stdout.write
    w("判据自测：%d 项（可判定 %d）\n\n" % (len(rows), len(rows) - len(skipped)))
    w("%-26s %-6s %-6s %-6s  %s\n" % ("判据", "期望", "实际", "结论", "备注"))
    w("-" * 74 + "\n")
    for r in rows:
        if r.get("skipped"):
            w("%-26s %-6s %-6s %-6s  %s\n"
              % (r["name"][:26], r["expect"], "未跑", "跳过", (r.get("note") or "")[:40]))
            continue
        mark = "OK" if r["ok"] else "**死**"
        val = ("= %s" % r["value"]) if r.get("value") is not None else ""
        w("%-26s %-6s %-6s %-6s  %s\n"
          % (r["name"][:26], r["expect"], str(r["actual"])[:6], mark,
             (r.get("note") or val)[:40]))
    w("\n")
    if dead:
        w("**%d 项与声明不符** —— 判据写了但没接上：\n" % len(dead))
        for r in dead:
            w("  - %s：期望 %s，实际 %s\n" % (r["name"], r["expect"], r["actual"]))
        if a.json_out:
            with io.open(a.json_out, "w", encoding="utf-8", newline="\n") as f:
                json.dump({"n": len(rows), "rows": rows, "dead": dead,
                           "skipped": skipped}, f, ensure_ascii=False, indent=2)
        sys.exit(1)
    if skipped:
        w("%d 项**未判定**（不是判据坏了）：指纹里没有它们要用的基准，按设计没跑。\n" % len(skipped))
        lack_sig = [r["name"] for r in skipped if r.get("note") == "指纹缺 sig_bands"]
        lack_bd = [r["name"] for r in skipped if r.get("note") == "指纹缺结构量基准"]
        if lack_sig:
            w("  - 缺 `sig_bands`（%d 项）：%s\n" % (len(lack_sig), "、".join(lack_sig)))
        if lack_bd:
            w("  - 缺结构量基准（%d 项）：%s\n" % (len(lack_bd), "、".join(lack_bd)))
        w("\n补齐后重跑：\n")
        w("  python 工具/补算语感指标.py --source <原文> --json <文风指纹.json>\n")
        w("（`文风审计.py` 对同一批项也写作「未运行」——**未跑不等于合格**。\n")
        w(" 已判定的 %d 项全部按声明等级触发。）\n" % (len(rows) - len(skipped)))
        if a.json_out:
            with io.open(a.json_out, "w", encoding="utf-8", newline="\n") as f:
                json.dump({"n": len(rows), "rows": rows, "dead": dead,
                           "skipped": skipped}, f, ensure_ascii=False, indent=2)
        sys.exit(3)
    w("全部 %d 项都能按声明的等级触发。\n" % len(rows))
    w("注意：这只证明「判据接上了」，**不证明阈值合理**——阈值要用作者自己的章跑误杀率。\n")

    if a.json_out:
        with io.open(a.json_out, "w", encoding="utf-8", newline="\n") as f:
            json.dump({"n": len(rows), "rows": rows, "dead": dead,
                       "skipped": skipped}, f, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    main()
