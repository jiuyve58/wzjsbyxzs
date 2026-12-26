#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""蒸馏复盘：把每次装配的结果记成台账，并判断「这一条能不能自动修」。

为什么需要它
------------
装配器有 19 道门禁，其中多数失败是 `exit 1 + 一句中文`（只有门禁 7/11/19 用了 2/3/4）。
退出码本身分不出「缺个文件，补一下就好」和「条目丢了，得回批次层重扫」——
人每次都要重新判断一遍，判断完还不留痕，下一本书再踩同一个坑。

本工具做三件事：
1. 跑装配（或读已有报告），把错误文本按规则表分类；
2. 每轮追加一节到 `蒸馏复盘.md`——**这是 skill 自我改进的唯一依据**，不要删历史；
3. 分类落到「未知」的，单独列出来：那些就是规则表还没覆盖的新坑。

分类只有四档，别自欺
--------------------
- `自动可修`   有确定命令能修（缺文件、路径错、格式小错）
- `需重跑`     要回上游重新产内容（条目丢、可追溯率不足）
- `需人工判断` 判据本身或业务决定（授权、专名、组登记）
- `未知`       没匹配上 —— **这条最值钱**，说明要扩规则表

用法
----
    # 跑一轮装配并记账
    python 工具/蒸馏复盘.py --run "python 工具/作者Skill组装.py --merged ... --out ..." --book 书名

    # 已经跑过了，只把报告记进台账
    python 工具/蒸馏复盘.py --report 包目录/装配自检报告.md --exit 1 --book 书名

    # 看累计
    python 工具/蒸馏复盘.py --show
"""
import argparse
import datetime
import io
import os
import re
import subprocess
import sys

LOG_NAME = "蒸馏复盘.md"

# (正则, 分类, 建议动作, 人话说明)
# 顺序有意义：先匹配到的先命中，所以「门禁 19」要排在泛化的「门禁」之前。
RULES = [
    (r"Traceback \(most recent call last\)",
     "需人工判断",
     "装配器自己崩了，不是产物问题。看最后一行的异常类型：TypeError / AttributeError / KeyError "
     "这类是代码缺陷，修 `作者Skill组装.py` 后重跑，并在台账写明修了哪一行；"
     "**不要绕到下游改产物来掩盖崩溃**。（2026-10-27 实例：`limits_markdown` 里 `%s` 与 `%` 落在两条"
     "相邻字符串字面量上，`--author-verify` 一旦给出 EER≥40% 就必崩）",
     "装配器代码缺陷（崩溃）"),
    (r"门禁 ?19|局限与边界",
     "自动可修",
     "直接重跑装配器（正文由 limits_markdown 生成，占位已废）。报「仍留〈待填〉」说明有人手改过文件，"
     "删掉重跑即可；报「闸门状态未定级」说明漏了 --blind（未跑就传空，装配器会写「未跑」）",
     "局限骨架缺失 / 仍有占位 / 闸门未定级"),
    (r"门禁 ?7|文风指纹|样本库|机读指纹",
     "自动可修",
     "python 工具/文风指纹.py --source <原作.txt> --book <书名> --out 文风指纹.md "
     "--samples 样本库.md --json-out 文风指纹.json",
     "第 6/7 件缺失"),
    (r"门禁 ?13|章节映射|chapter-map",
     "自动可修",
     "python 工具/篇章切片.py --source <原作.txt> --manifest-out 章节映射.json",
     "章节映射缺失或不是 v2 格式"),
    (r"门禁 ?18|篇幅基准",
     "自动可修",
     "python 工具/篇幅校准.py --build --source <原作.txt> --out 作品/<作品编号>/篇幅基准.json",
     "篇幅基准没建"),
    (r"输入不存在|No such file",
     "自动可修",
     "核对路径。最常见：--anchors 指到了工程目录的残缺副本，应指交付包内的 作品/<编号>/原文锚点/",
     "路径错"),
    (r"含.*引证.*字段行",
     "自动可修",
     "综合判断.md 不允许出现「引证」字段行，删掉再重跑",
     "综合判断混入引证"),
    (r"门禁 ?16|清单与磁盘",
     "自动可修",
     "重跑装配器（总入口的逐件清单由脚本生成，手改必不一致）",
     "清单与磁盘不一致"),
    (r"门禁 ?10|文风白名单|白名单|审计脚本",
     "自动可修",
     "在包根放一个 `.文风白名单`（可为空文件），或从 skill 的 工具/ 目录复制一份",
     "白名单缺失"),
    (r"没有解析到任何条目",
     "需重跑",
     "回合并层查条目标题格式：应是 4–6 级标题且块内含「章节范围」，只留这类块",
     "合并层格式不对"),
    (r"门禁 ?0|条目守恒|哈希守恒|条目丢失",
     "需重跑",
     "查合并器是否丢条：比对批次条目数与合并层条目数，重新合并",
     "条目丢了"),
    (r"门禁 ?2|可追溯",
     "需重跑",
     "回批次层补「定位 + 逐字引证」，拖到合并阶段才回填的按不可追溯处理",
     "可追溯率不足"),
    (r"门禁 ?12|认知DNA",
     "需重跑",
     "认知DNA 七节不全，回第 7 步补",
     "DNA 结构不全"),
    (r"门禁 ?9|锚点.*汉字|唯一命中|回源",
     "需重摘",
     "按原文锚点规范重摘：8–12 类、每类 1–3 段连续原文、合计 2000–4000 汉字、零改动",
     "锚点不合格"),
    (r"门禁 ?8|场景预设",
     "需人工判断",
     "场景预设每档至少 4 个定量维度，且数值必须落在闸门区间内（不能和审计判据打架）",
     "预设维度不够"),
    (r"门禁 ?11|授权|authorization",
     "需人工判断",
     "对外售卖必须先拿到权利人授权，才能加 --authorization-confirmed；没有就只能 --usage 自用",
     "授权未确认"),
    (r"门禁 ?5|专名重合|proper-nouns",
     "需人工判断",
     "先查是不是漏了 `--design-output`：缺省时门禁 5 会改判包内 `文风控制台.md`，"
     "而它必然含书名/专名 → 必然 FAIL（实测踩过）。给了 `--design-output` 才判真正的 design 产出；"
     "真泄漏就改 design，或补 `--proper-nouns` 后把 design 收干净",
     "原书专名泄漏到 design"),
    (r"门禁 ?17|未登记组|GROUP2DIM",
     "需人工判断",
     "在规范第四节补该组到 GROUP2DIM（这是代码常量，改完要同步两侧 skill）",
     "组未登记"),
    (r"引用了不存在的条目 ID",
     "需人工判断",
     "综合判断.md 里的 ID 与合并层对不上，逐个核：是 ID 写错还是条目被删",
     "条目 ID 失配"),
    (r"综合判断\.md 含未知分节",
     "自动可修",
     "分节名必须是 `## <类别>：<键>`，类别只认 JUDGMENT_SECTIONS 里的 7 个固定键，"
     "外加两个前缀式类别：`维度用法：<维度文件名>`、`创作控制台：旋钮：<旋钮名>`。"
     "实测最常见的三种写错：① 写成裸 `## 维度用法`——缺维度文件名，装配器分发不到 8 个维度文件，"
     "要拆成 `## 维度用法：文风分析` 这样逐维度写；② 把十维用法写成独立节（如 "
     "`## 十维旋钮的联合约束`）——应拆成 `## 创作控制台：旋钮：<旋钮名>` 逐旋钮写，"
     "**且每节正文必须压成一行**（它要落进控制台表格的单元格，带换行会把表格撑坏）；"
     "③ 自造类别（如 `## 写作建议`）——归到上面前缀式类别里去。改分节名即可，正文内容不用重写",
     "综合判断分节名不合约定"),
]

# ---------------------------------------------------------------- 写章侧（--draft）
# 与装配侧的区别：装配失败要么补文件要么回上游；写章失败大多要**改文字**，
# 所以分类换成「可自动修 / 需改稿 / 需人工判断 / 未知」，判据表也要另写一套。
DRAFT_RULES = [
    # 篇幅：先判「能不能靠脚本动」（补段 / 重排），再判「必须删」
    (r"篇幅不足|段数不足|段落偏瘦",
     "可自动修",
     "按处方补段：补的是「段」不是「字」。缺 N 段就补 N 个功能段（一次对白来回 / 一个动作—反应），"
     "每段 28–33 字；**不要补环境描写**，那会把段均拉过上限",
     "篇幅偏短"),
    (r"篇幅处方",
     "可自动修",
     "这是追踪校验给出的补段处方，与篇幅校准的处方同源——直接照它补段，不要另行判断",
     "篇幅偏短（处方）"),
    (r"段数偏多|段落偏肥|引号段偏多",
     "可自动修",
     "python 工具/篇幅校准.py --reflow <草稿> --cap 48（只按已有句号断段，标点一字不改）",
     "段形偏肥"),
    (r"篇幅超限|篇幅贴边",
     "需人工判断",
     "超带只有两条合法出路：① 细纲写 `| 篇幅豁免 | 理由 |`（仅限开篇章）；② 删整段。"
     "**不许改判据、不许靠删标点凑字数**",
     "篇幅超长"),
    # 词表：机械可换
    (r"必现词命中|必现词密度|必现词",
     "可自动修",
     "多挂必现词表头部条目（`作品/<编号>/文风指纹.json` 的 must_list）。**不要用同义词替换**，"
     "那等于把指纹关掉",
     "必现词不足"),
    (r"禁用词命中|禁用词",
     "自动可修",
     "按指纹里「禁用 → 替换」配对逐一换掉",
     "命中禁用词"),
    # 签名保护带（比作者自己 95% 的章用得还多）：不是禁令，是「比他平时多」
    (r"破折号密度|省略号密度|问号密度|三连顿号密度|不是X是Y|相邻句同构|段首零主语",
     "需改稿",
     "签名保护带测的是「像不像他」：WARN 收一收，FAIL 是堆砌。破折号/省略号改逗号或句号，"
     "「不是X是Y」改直陈，三连顿号拆两句。**不许下调阈值来迁就**",
     "签名项偏多"),
    # 设定层的结构缺项（不是正文写错，是 设定.json 还没填全）
    (r"per_day 必须是正整数|total 必须是正整数|duration_sec|cost_steps|缺 cost",
     "需改稿",
     "改 `项目/设定/设定.json` 的 abilities：per_day / total 填正整数，duration_sec 填非负整数，"
     "cost_steps 递增且末项＝total，cost_note 与它条数一致",
     "设定·能力数值缺项"),
    (r"地点树根节点|父地点存在|地点树无环",
     "需改稿",
     "改 `项目/设定/设定.json` 的 locations：恰好 1 个根（无 parent），其余 parent 必须存在，且不成环",
     "设定·地点树"),
    (r"check 不是空壳|pattern 空着",
     "需改稿",
     "给这条 hard 规则补 `check.pattern`（一条能命中违规写法的正则），或降级成 soft。"
     "空 pattern 会匹配任何正文，结果不是「查不到」而是「处处违规」",
     "设定·判据空壳"),
    # 回执链：脚本能补
    (r"回执|绑定草稿|草稿晚于加载|锚点.*哈希|口径一致",
     "可自动修",
     "重跑 `python 工具/开写准备.py --book <编号> --scene <场景> --draft <草稿>`，"
     "再 touch 一次草稿（保证 mtime 晚于回执），然后重跑审计",
     "回执无效"),
    # 抄写：必须改文字
    (r"锚点.*重合|4-gram|连续重合",
     "需改稿",
     "把重合片段整句改写（换词+换语序+换标点三件都做），锚点只用来对齐语感，不得搬运",
     "与锚点重合"),
    # 句子层 / 段落层 / 标点层 / 语感层
    (r"平均句长|句长标准差|长句占比",
     "需改稿",
     "调句长：句子太匀就拆一两个长句、留一个 40 字以上的复句；见 文风控制台「句长」旋钮",
     "句长"),
    (r"段长|短段占比|引号段占比|段数",
     "需改稿",
     "调段形：对白并回叙述段（叙述开头 + 引号对白 + 叙述收尾），并段后必须补等量叙述段",
     "段形"),
    (r"逗号|标点密度|感叹号|问号",
     "需改稿",
     "调标点：照源书密度补/减，**不要靠一口气改标点凑判据**（会同时打崩句长与长句占比）",
     "标点密度"),
    (r"口语|括号|比喻|顶针|文学腔",
     "需改稿",
     "补语感标记：口语词、括号吐槽、比喻标记各补到下限；顶针链别硬凑（原书 0.02/万字）",
     "语感标记"),
    (r"对话动词",
     "需改稿",
     "关键交锋处挂「说道 / 问道 / 开口道」，其余留白——原书 `说道` 2770 次、`问道` 2017 次",
     "对话动词"),
    # 追踪层
    (r"未建档|说话人",
     "可自动修",
     "在 `项目/追踪/状态.json` 的 `characters` 里加一条（`name` / `tier` / `knows`）后再 `追踪提交.py derive`；**角色建档.py 只写 `设定/角色/` 卡，不改状态**",
     "角色未建档"),
    (r"伏笔超期|提前兑现|知情泄漏|提前揭晓|伏笔状态|答案词",
     "需人工判断",
     "作者决定改哪头：改正文（不让他知道 / 不提前点破），或改状态（延期 / 补 paid_chapter）。"
     "**不许靠改 reveal_keywords 让闸门闭嘴**",
     "伏笔 / 知情冲突"),
    (r"设定|能力越级|编号格式|专名|规则",
     "需改稿",
     "查 `项目/设定/设定.json` 的 hard 规则与 abilities 限额；越级就改情节，不改设定",
     "撞设定"),
    # 兜底：字数偏离细纲
    (r"字数严重偏离|字数略偏离",
     "需人工判断",
     "先看是「细纲写松了」还是「本章真写少了」；只有后者才补段。改细纲区间属作弊，"
     "除非能证明细纲与源书基准冲突",
     "字数偏离细纲"),
]


def classify_draft(msg):
    """写章侧的归类。返回 (分类, 动作, 说明)。"""
    for pat, kind, action, note in DRAFT_RULES:
        if re.search(pat, msg, re.I):
            return kind, action, note
    return "未知", "**规则表还没覆盖这类错误** —— 先人工判断，判断完把正则补进 蒸馏复盘.py 的 DRAFT_RULES", "未匹配"


GATE_TAG = re.compile(r"^\[(FAIL|WARN)\]\s*(.+)$")
SET_ROW = re.compile(r"^\|\s*([^|]+?)\s*\|[^|]*\|[^|]*\|\s*\*\*FAIL\*\*\s*\|\s*$")
AUD_TIP = re.compile(r"^- \*\*(.+?)\*\*[：:]\s*(.+)$")


def parse_gate_output(name, out, code):
    """把四道闸门的输出统一成 [{gate, status, text}]。

    四种格式各不一样（实测）：
      篇幅校准 / 追踪校验  → `[FAIL] xxx` / `[WARN] xxx`
      设定校验            → 表格行 `| r1 | hard | 0 | **FAIL** |`，或 `**全部 PASS**`
      文风审计            → 表格 + `## 结论` + `### 重写提示` 的 `- **项**：说明`
    """
    # 文风审计的「结论」有两种形态，同为 `- **项**：见上表` 的条目，级别完全不同：
    #   **全部 PASS，另有 2 项 WARN** —— 这两条是警告
    #   **N 项 FAIL**               —— 这些条目才是阻断
    # 只按条目格式判，会把「全部 PASS」的稿子记成 2 项 FAIL（2026-10-23 实测：
    # 同一份稿直接跑 文风审计是 0 FAIL / 2 WARN，经复盘却报 2 FAIL）。
    # 所以先读结论行定级，再给条目分级。
    # 「见上表」是指针不是描述：结论里的条目只写「见上表」，实测值在下面「走样提示」段。
    # 台账里留一句「见上表」，三周后翻回来看等于没写。
    tip_detail = {}
    for ln in out.split("\n"):
        mm = re.match(r"^-\s*\*\*(.+?)\s*偏多\*\*（(.+?)）", ln.strip())
        if mm:
            tip_detail[mm.group(1).strip()] = "偏多（%s）" % mm.group(2)

    aud_level = None
    if name == "文风审计":
        if re.search(r"\*\*\d+ 项 FAIL", out) or "审计未通过" in out:
            aud_level = "FAIL"
        elif "全部 PASS" in out:
            aud_level = "WARN" if re.search(r"另有\s*\d+\s*项 WARN", out) else "PASS"

    items = []
    for ln in out.split("\n"):
        s = ln.strip()
        m = GATE_TAG.match(s)
        if m:
            items.append({"gate": name, "status": m.group(1), "text": m.group(2)})
            continue
        m = SET_ROW.match(s)
        if m:
            items.append({"gate": name, "status": "FAIL", "text": "设定规则未通过：%s" % m.group(1)})
            continue
        # 设定校验的结论是 `- ❌ 项：说明` / `- ⚠️ 项：说明`（表格列数会变，靠符号最稳）。
        # 只认表格行会漏：结构表是 3 列（项｜判定｜说明），而 SET_ROW 要求 4 列，
        # 于是「3 项阻断」的稿子经复盘记成 0 FAIL（2026-10-23 实测）。
        m = re.match(r"^-\s*\u274c\s*(.+)$", s) if name == "设定校验" else None
        if m:
            items.append({"gate": name, "status": "FAIL", "text": m.group(1)})
            continue
        m = re.match(r"^-\s*\u26a0\ufe0f?\s*(.+)$", s) if name == "设定校验" else None
        if m:
            items.append({"gate": name, "status": "WARN", "text": m.group(1)})
            continue
        m = AUD_TIP.match(s)
        if m:
            if aud_level == "PASS":
                continue
            _nm, _tx = m.group(1), m.group(2).strip()
            if _tx in ("见上表", "见下表"):
                _tx = tip_detail.get(_nm.strip(), _tx)
            items.append({"gate": name, "status": aud_level or "FAIL",
                          "text": "%s：%s" % (_nm, _tx)})
    # 文风审计结论行：几项 FAIL / 几项 WARN
    m = re.search(r"\*\*(\d+) 项 FAIL", out)
    if name == "文风审计" and m and not items:
        items.append({"gate": name, "status": "FAIL", "text": "文风判据 %s 项不达标（明细见审计报告）" % m.group(1)})
    # 上面按 aud_level 已经把「全部 PASS，另有 N 项 WARN」的条目收进 items 了，
    # 这里不再重复扫一遍——旧写法会同一项记两次（一次 FAIL 一次 WARN）。
    # 设定「全部 PASS（N 项警告）」
    if name == "设定校验" and "全部 PASS" in out:
        m = re.search(r"全部 PASS.*?(\d+) 项警告", out)
        if m and int(m.group(1)) > 0:
            items.append({"gate": name, "status": "WARN", "text": "%s 项软规则警告" % m.group(1)})
    return items


ROW_RE = re.compile(r"^\|\s*([0-9]+(?:′)?)\s+([^|]+?)\s*\|\s*(PASS|FAIL|WARN)\s*\|\s*(.*?)\s*\|\s*$")


HEAD_LINE = "| 轮次 | 时间 | 书 | 退出码 | 门禁 PASS/FAIL |"
DRAFT_HEAD_LINE = "| 章 | 时间 | 篇幅 | 文风 | 设定 | 追踪 |"


def merge_key(text):
    """把同一件事的不同说法归成一个键（用于台账去重）。"""
    s = re.sub(r"^(篇幅|设定|追踪|文风)[·.]", "", text)
    if re.search(r"篇幅不足|段数不足|段落偏瘦|篇幅处方", s):
        return "篇幅偏短"
    if re.search(r"段数偏多|段落偏肥|引号段偏多", s):
        return "段形偏肥"
    if re.search(r"篇幅超限|篇幅贴边", s):
        return "篇幅超长"
    if re.search(r"回执|绑定草稿|草稿晚于加载|锚点.*哈希", s):
        return "回执无效"
    return s[:70]


def _row_key(s):
    m = re.match(r"\|\s*(\d+)\s*\|", s)
    return int(m.group(1)) if m else 10 ** 6


def upsert_table_row(text, header_line, new_row):
    r"""在 text 里找到 header_line 开头的表，插入/替换 new_row，按首列数字排序。

    为什么不用正则抓表体：`((?:\|.*\|\n)*)` 在**表体为空**时返回 None 而不是空串
    （实测新建台账第一轮就崩：`'NoneType' object has no attribute 'split'`）。
    行扫描没有这个坑，也不依赖表头的分隔行写法。
    """
    lines = text.split("\n")
    hi = None
    for i, ln in enumerate(lines):
        if ln.strip() == header_line.strip():
            hi = i
            break
    if hi is None:
        return text.rstrip("\n") + "\n" + header_line + "\n" + new_row + "\n"
    start = hi + 1
    if start < len(lines) and lines[start].lstrip().startswith("|"):
        start += 1                      # 跳过分隔行
    k = start
    rows = []
    while k < len(lines) and lines[k].startswith("|"):
        rows.append(lines[k])
        k += 1
    rows = [r for r in rows if _row_key(r) != _row_key(new_row)] + [new_row]
    rows.sort(key=_row_key)
    return "\n".join(lines[:start] + rows + lines[k:])


def classify(msg):
    """把一条错误文本归到四类里。返回 (分类, 动作, 说明)。"""
    for pat, kind, action, note in RULES:
        if re.search(pat, msg, re.I):
            return kind, action, note
    return "未知", "**规则表还没覆盖这类错误** —— 先人工判断，判断完把规则补进 蒸馏复盘.py 的 RULES", "未匹配"


def parse_report(path):
    """从 装配自检报告.md 里抽门禁行。返回 (行列表, pass数, fail数, warn数)。"""
    if not path or not os.path.isfile(path):
        return [], 0, 0, 0
    rows, p_, f_, w_ = [], 0, 0, 0
    for ln in io.open(path, encoding="utf-8", errors="ignore").read().split("\n"):
        m = ROW_RE.match(ln.strip())
        if not m:
            continue
        num, name, status, note = m.group(1), m.group(2).strip(), m.group(3), m.group(4)
        rows.append({"num": num, "name": name, "status": status, "note": note})
        if status == "PASS":
            p_ += 1
        elif status == "FAIL":
            f_ += 1
        else:
            w_ += 1
    return rows, p_, f_, w_


def parse_stderr(text):
    """从装配器的输出里抽错误项。

    装配器失败时是**两段式**：
        装配未通过 12 项校验，未写出任何文件：
          - 作品 作品-01 的锚点 01-xxx.md 正文 66 汉字，门禁 9 要求每类 2000–4000 汉字
          - …
    只抓标题行会丢掉全部明细（实测：12 条明细被压成一句没有信息量的话，
    分类必然落到「未知」）。所以标题行之后的 `- ` 明细要逐条收下来，
    它们每条都自带「门禁 N」，正好能被 RULES 命中。
    """
    out = []
    lines = (text or "").split("\n")
    in_block = False
    for ln in lines:
        s = ln.strip()
        if not s:
            if in_block:
                in_block = False
            continue
        if re.search(r"装配未通过|装配失败.*：$|未写出任何文件", s):
            in_block = True
            continue
        if in_block and re.match(r"^[-·•]\s*", s):
            out.append(re.sub(r"^[-·•]\s*", "", s))
            continue
        in_block = False
        if re.search(r"装配未通过|装配失败|内部错误|Traceback|不能为空", s, re.I):
            out.append(s)
    return out


def brief(cmd, limit=180):
    cmd = re.sub(r"\s+", " ", cmd or "").strip()
    return cmd if len(cmd) <= limit else cmd[:limit] + " …"


def write_section(log_path, book, exit_code, errs, rows, p_, f_, w_, cmd, fixing=""):
    """追加一节到台账，并刷新顶部累计表。返回本轮编号。"""
    now = datetime.datetime.now()
    ts = now.strftime("%Y-%m-%d %H:%M")

    old = io.open(log_path, encoding="utf-8").read() if os.path.isfile(log_path) else ""
    rnd = len(re.findall(r"^### 第 (\d+) 轮", old, re.M)) + 1

    lines = []
    lines.append("### 第 %d 轮 · %s · 《%s》" % (rnd, ts, book or "未命名"))
    lines.append("")
    lines.append("- 退出码：**%s**%s" % (exit_code, "" if str(exit_code) == "0" else "（非 0 = 未通过）"))
    if rows:
        lines.append("- 门禁：**PASS %d / FAIL %d / WARN %d**" % (p_, f_, w_))
    if cmd:
        lines.append("- 命令：`%s`" % brief(cmd))
    lines.append("")

    bucket = {"自动可修": [], "需重跑": [], "需重摘": [], "需人工判断": [], "未知": []}

    if errs:
        # 同类合并：11 篇锚点不足不该刷 11 行，应该显示成「需重摘（11 条）：最小 30 汉字」
        grouped = []
        for e in errs:
            kind, action, note = classify(e)
            bucket.setdefault(kind, []).append(e)
            for g in grouped:
                if g["kind"] == kind and g["action"] == action:
                    g["items"].append(e)
                    break
            else:
                grouped.append({"kind": kind, "action": action, "note": note, "items": [e]})
        lines.append("**装配器报错**（%d 条，同类已合并）" % len(errs))
        lines.append("")
        lines.append("| 条数 | 分类 | 例子 | 建议动作 |")
        lines.append("|---:|---|---|---|")
        for g in grouped:
            lines.append("| %d | **%s** | %s | %s |"
                         % (len(g["items"]), g["kind"],
                            g["items"][0].replace("|", "\\|")[:90], g["action"]))
        lines.append("")

    bad = [r for r in rows if r["status"] in ("FAIL", "WARN")]
    if bad:
        lines.append("**门禁未全通过**")
        lines.append("")
        lines.append("| 门禁 | 项 | 判定 | 报错摘要 | 分类 | 建议动作 |")
        lines.append("|---|---|---|---|---|---|")
        for r in bad:
            kind, action, _note = classify(r["name"] + " " + r["note"])
            bucket.setdefault(kind, []).append(r["name"] + "：" + r["note"][:50])
            lines.append("| %s | %s | %s | %s | **%s** | %s |"
                         % (r["num"], r["name"], r["status"],
                            r["note"].replace("|", "\\|")[:70], kind, action))
        lines.append("")

    if fixing:
        lines.append("- 本轮修复动作：%s" % fixing)
        lines.append("")

    unknown = bucket.get("未知", [])
    if unknown:
        lines.append("> **本轮有 %d 条未匹配规则表。** 这些是最该补的知识：先人工判断，"
                     "再把正则补进 `工具/蒸馏复盘.py` 的 `RULES`，下次就能自动分类。" % len(unknown))
        lines.append("")

    lines.append("**下一轮该做什么**")
    lines.append("")
    order = ["自动可修", "需重摘", "需重跑", "需人工判断", "未知"]
    todo = 0
    for k in order:
        if bucket.get(k):
            todo += 1
            lines.append("%d. `%s`（%d 条）：%s" % (todo, k, len(bucket[k]), bucket[k][0][:100]))

    # 结论要区分三种「没通过」：
    #   ① 报告里有 FAIL            → 正常门禁失败
    #   ② 报告全 PASS 但退出码非 0 → 失败发生在写报告**之前**（如门禁 7 exit 2 直接退），
    #                                 此时报告根本不存在或还是上一轮的，不能当通过
    #   ③ 退出码 0 且无 FAIL        → 真通过
    if not todo:
        if str(exit_code) == "0":
            lines.append("无需修复。装配通过。")
        else:
            lines.append("**退出码非 0，但报告里没有 FAIL 行** —— 说明失败发生在报告生成之前"
                         "（装配器提前退出，没写报告）。`装配自检报告.md` 若存在八成是**上一轮留下的旧文件**，"
                         "不要拿它当结论。先看上面的「装配器报错」。")
    lines.append("")

    body = "\n".join(lines)

    if not old:
        header = ("# 蒸馏复盘\n\n"
                  "> **这份文件是 skill 自我改进的唯一依据。** 每跑一轮装配追加一节，"
                  "不要删历史——「哪些门禁反复失败」「哪些错误只能靠人」都从这里看。\n"
                  "> 维护方式：新坑出现时，把它的正则补进 `工具/蒸馏复盘.py` 的 `RULES`，"
                  "下次同类错误就能自动分类。\n\n"
                  "## 累计\n\n"
                  "| 轮次 | 时间 | 书 | 退出码 | 门禁 PASS/FAIL |\n"
                  "|---:|---|---|---:|---|\n\n"
                  "## 逐轮明细\n\n")
        old = header

    # 更新累计表
    gate_cell = ("%d/%d" % (p_, f_)) if rows else "—"
    cum_row = "| %d | %s | 《%s》 | %s | %s |" % (
        rnd, ts, book or "未命名", exit_code, gate_cell)
    # 累计表：读出已有行 → 加新行 → **按轮次号重排整表** → 重写。
    # 只做「追加到表尾」不够：旧台账若已经乱序，新行接在乱序表后面还是乱的（实测 2,1,3）。
    # 每次重排的代价可忽略，换来的是永远能顺着读趋势。
    old = upsert_table_row(old, HEAD_LINE, cum_row)

    io.open(log_path, "w", encoding="utf-8", newline="\n").write(old.rstrip("\n") + "\n\n" + body)
    return rnd


DRAFT_LOG = "写章复盘.md"


def infer_paths(draft):
    """从草稿路径推项目根与包根。

    草稿约定在 `<包根>/项目/正文/第NNN章.md`：
      root = <包根>/项目
      pack = <包根>
    章号从文件名「第NNN章」取；取不到就要求显式 --chapter。
    """
    d = os.path.abspath(draft)
    body = os.path.dirname(d)                 # .../项目/正文
    root = os.path.dirname(body)              # .../项目
    pack = os.path.dirname(root)              # 包根
    ch = 0
    m = re.search(r"第\s*(\d+)\s*章", os.path.basename(d))
    if m:
        ch = int(m.group(1))
    return pack, root, ch


def run_one(name, cmd, cwd=None):
    p = subprocess.run(cmd, capture_output=True, encoding="utf-8", errors="replace", cwd=cwd)
    return name, p.returncode, (p.stdout or "") + (p.stderr or "")


def run_draft_gates(draft, chapter, pack, root):
    """依次跑四道闸门。返回 (items, gate_status)。

    顺序照 INSTALL：篇幅 → 文风 → 设定 → 追踪。
    缺依赖（指纹/锚点/回执）时不硬跑，记一条「跳过」并说明缺什么——
    硬跑出来的 FAIL 是假的，会误导人改稿。
    """
    items, status = [], {}
    td = os.path.join(pack, "工具")

    gates = []
    # ① 篇幅
    c = [sys.executable, os.path.join(td, "篇幅校准.py"), "--check", draft]
    if chapter:
        c += ["--chapter", str(chapter)]
    gates.append(("篇幅校准", c))

    # ② 文风（依赖指纹 + 锚点 + 回执）
    fp = os.path.join(pack, "作品", "作品-01", "文风指纹.json")
    ad = os.path.join(pack, "作品", "作品-01", "原文锚点")
    rc = os.path.join(root, "正文", "开写准备回执-第%03d章.json" % chapter) if chapter else ""
    if not os.path.isfile(fp):
        items.append({"gate": "文风审计", "status": "SKIP", "text": "缺 %s" % fp})
        status["文风审计"] = "SKIP"
    elif not os.path.isdir(ad):
        items.append({"gate": "文风审计", "status": "SKIP", "text": "缺锚点目录 %s" % ad})
        status["文风审计"] = "SKIP"
    else:
        c = [sys.executable, os.path.join(td, "文风审计.py"), "--draft", draft,
             "--fingerprint", fp, "--anchors", ad]
        if rc and os.path.isfile(rc):
            c += ["--receipt", rc]
        gates.append(("文风审计", c))

    # ③ 设定
    gates.append(("设定校验", [sys.executable, os.path.join(td, "设定校验.py"), "--draft", draft]))

    # ④ 追踪
    if chapter:
        gates.append(("追踪校验", [sys.executable, os.path.join(td, "追踪校验.py"),
                                   "--draft", draft, "--chapter", str(chapter), "--root", root]))

    for name, cmd in gates:
        if not os.path.isfile(cmd[1]):
            items.append({"gate": name, "status": "SKIP", "text": "工具不存在：%s" % cmd[1]})
            status[name] = "SKIP"
            continue
        nm, code, out = run_one(name, cmd)
        got = parse_gate_output(nm, out, code)
        bad = [x for x in got if x["status"] == "FAIL"]
        status[nm] = ("FAIL" if bad else ("WARN" if got else "PASS"))
        if not got:
            items.append({"gate": nm, "status": "PASS", "text": "无问题"})
        items.extend(got)
    return items, status


def write_draft_section(log_path, draft, book, chapter, items, status, fixing=""):
    """追加一章到写章台账。累计表按章号重排。"""
    now = datetime.datetime.now()
    ts = now.strftime("%Y-%m-%d %H:%M")
    rnd = len(re.findall(r"^### 第 .+? 章 ·", io.open(log_path, encoding="utf-8").read(), re.M)) + 1 \
        if os.path.isfile(log_path) else 1

    buckets = {"可自动修": [], "需改稿": [], "需人工判断": [], "已豁免": [], "未知": []}
    lines = ["### 第 %03d 章 · %s · 《%s》" % (chapter, ts, book or "未命名"), ""]

    real = [x for x in items if x["status"] in ("FAIL", "WARN")]
    skips = [x for x in items if x["status"] == "SKIP"]

    # 归并：同一条问题常有多种说法——
    #   篇幅校准报「篇幅不足」「段数不足」，追踪校验报「篇幅·篇幅不足」「篇幅处方」，
    #   四个说法其实是同一件事（段不够 → 字不够 → 给处方）。
    # 不合并的话，一次「写短了」会在台账里刷四行，看着像四个问题。
    _seen, _dedup = {}, []
    for x in real:
        key = merge_key(x["text"])
        if key in _seen:
            _seen[key]["extra"].append(x["text"][:34])
            continue
        item = dict(x)
        item["extra"] = []
        _seen[key] = item
        _dedup.append(item)
    real = _dedup

    gate_line = "｜".join("%s %s" % (k, v) for k, v in status.items())
    lines.append("- 四道闸门：%s" % (gate_line or "—"))
    lines.append("- 草稿：`%s`" % os.path.basename(draft))
    lines.append("")

    if real:
        lines.append("| 闸门 | 判定 | 问题 | 分类 | 建议动作 |")
        lines.append("|---|---|---|---|---|")
        for x in real:
            # 已带豁免声明的「篇幅超限」不该再让作者判断一次：那正是豁免放行的意思。
            if "已声明篇幅豁免" in x["text"] or "已按细纲豁免" in x["text"]:
                kind, action = "已豁免", "细纲已声明豁免并放行，无需处理；**第 2 章起不得再用**"
            else:
                kind, action, _note = classify_draft(x["text"])
            buckets.setdefault(kind, []).append(x["text"])
            note = ""
            if x.get("extra"):
                note = "（另含 %d 条同义报告）" % len(x["extra"])
            lines.append("| %s | %s | %s%s | **%s** | %s |"
                         % (x["gate"], x["status"], x["text"].replace("|", "\\|")[:70],
                            note, kind, action.replace("|", "\\|")))
        lines.append("")
    else:
        lines.append("四道闸门全部通过，无 FAIL / WARN。")
        lines.append("")

    if skips:
        lines.append("**跳过的闸门（依赖缺失，不是通过）**")
        lines.append("")
        for x in skips:
            lines.append("- %s：%s" % (x["gate"], x["text"]))
        lines.append("")

    if fixing:
        lines.append("- 本轮修复动作：%s" % fixing)
        lines.append("")

    if buckets.get("已豁免"):
        lines.append("> 有 %d 条已按细纲豁免放行（开篇章），不计入待办。"
                     % len(buckets["已豁免"]))
        lines.append("")

    unknown = buckets.get("未知", [])
    if unknown:
        lines.append("> **有 %d 条未匹配规则表。** 先人工判断，再把正则补进 `DRAFT_RULES`，"
                     "下次同类问题就能自动分类。" % len(unknown))
        lines.append("")

    lines.append("**下一步**")
    lines.append("")
    order = ["可自动修", "需改稿", "需人工判断", "未知"]   # 「已豁免」是要交代的，不是待办
    n = 0
    for k in order:
        if buckets.get(k):
            n += 1
            lines.append("%d. `%s`（%d 条）：%s" % (n, k, len(buckets[k]), buckets[k][0][:90]))
    if not n:
        lines.append("可提交。" if not skips else "补齐跳过的闸门依赖后重跑。")
    lines.append("")
    body = "\n".join(lines)

    if not os.path.isfile(log_path):
        head = ("# 写章复盘\n\n"
                "> 每章跑完四道闸门追加一节。**它是「这本书哪类问题反复出现」的唯一依据**，不要删历史。\n"
                "> 写法：`python 工具/蒸馏复盘.py --draft 项目/正文/第NNN章.md --book <书名>`\n\n"
                "## 累计\n\n"
                "| 章 | 时间 | 篇幅 | 文风 | 设定 | 追踪 |\n"
                "|---:|---|---|---|---|---|\n\n"
                "## 逐章明细\n\n")
        old = head
    else:
        old = io.open(log_path, encoding="utf-8").read()

    cum = "| %03d | %s | %s | %s | %s | %s |" % (
        chapter, ts, status.get("篇幅校准", "—"), status.get("文风审计", "—"),
        status.get("设定校验", "—"), status.get("追踪校验", "—"))
    old = upsert_table_row(old, DRAFT_HEAD_LINE, cum)

    io.open(log_path, "w", encoding="utf-8", newline="\n").write(old.rstrip("\n") + "\n\n" + body)
    return rnd


def do_show(log_path):
    if not os.path.isfile(log_path):
        print("还没有台账：%s" % log_path)
        return 0
    t = io.open(log_path, encoding="utf-8").read()
    head = t.split("## 逐轮明细")[0]
    print(head.strip())
    total = len(re.findall(r"^### 第 (\d+) 轮", t, re.M))
    oks = len(re.findall(r"退出码：\*\*0\*\*", t))
    print("\n共 %d 轮，其中通过 %d 轮、未通过 %d 轮。" % (total, oks, total - oks))
    unknown = t.count("规则表还没覆盖")
    if unknown:
        print("有 %d 处「未匹配规则表」——这些是要补的知识点。" % unknown)
    return 0


def main():
    ap = argparse.ArgumentParser(description="蒸馏复盘：把每轮装配记成台账，并判断错误能不能自动修")
    ap.add_argument("--run", default="", help="要执行的装配命令（整条，含引号），跑完记账")
    ap.add_argument("--report", default="", help="已有的 装配自检报告.md，只解析记账不执行")
    ap.add_argument("--exit", dest="exit_code", default="", help="配合 --report 用：当时的退出码")
    ap.add_argument("--book", default="", help="书名（台账里显示）")
    ap.add_argument("--log", default="", help="台账路径（默认 ./%s）" % LOG_NAME)
    ap.add_argument("--fixing", default="", help="本轮做了什么修复（写进台账）")
    ap.add_argument("--show", action="store_true", help="打印累计表")
    ap.add_argument("--draft", default="", help="写章模式：传草稿路径，依次跑四道闸门并记写章台账")
    ap.add_argument("--chapter", type=int, default=0, help="写章模式：章号（默认从文件名推断）")
    ap.add_argument("--pack", default="", help="写章模式：包根（默认从草稿路径推断）")
    ap.add_argument("--no-run", action="store_true", help="只解析不执行（--run 给了也跳过）")
    args = ap.parse_args()

    # ---- 写章模式：跑四道闸门，记 写章复盘.md
    if args.draft:
        if not os.path.isfile(args.draft):
            sys.stderr.write("草稿不存在：%s\n" % args.draft)
            return 2
        pack0, root0, ch0 = infer_paths(args.draft)
        pack = args.pack or pack0
        root = root0
        ch = args.chapter or ch0
        if not ch:
            sys.stderr.write("推不出章号，请加 --chapter N\n")
            return 2
        log_path = args.log or os.path.join(root, DRAFT_LOG)
        print("写章复盘 · 第 %03d 章 · %s" % (ch, os.path.basename(args.draft)))
        print("  包根：%s" % pack)
        items, status = run_draft_gates(args.draft, ch, pack, root)
        for x in items:
            if x["status"] in ("FAIL", "WARN"):
                print("  [%s] %s：%s" % (x["status"], x["gate"], x["text"][:80]))
        rnd = write_draft_section(log_path, args.draft, args.book, ch, items, status, args.fixing)
        bad = len([x for x in items if x["status"] == "FAIL"])
        warn = len([x for x in items if x["status"] == "WARN"])
        skip = len([x for x in items if x["status"] == "SKIP"])
        print()
        print("台账已更新：%s" % log_path)
        print("第 %03d 章：FAIL %d / WARN %d / 跳过 %d" % (ch, bad, warn, skip))
        if bad:
            print("有阻断项，按台账的「下一步」改，改完重跑本工具。")
        elif warn:
            print("无阻断，有警告可交；建议顺手处理。")
        elif skip:
            print("有闸门被跳过，那不是通过——补齐依赖后重跑。")
        else:
            print("四道闸门全部通过。")
        return 0

    log_path = args.log or os.path.join(os.getcwd(), LOG_NAME)

    if args.show:
        return do_show(log_path)

    if not args.run and not args.report and not args.draft:
        ap.print_help()
        return 2

    errs, exit_code, cmd = [], args.exit_code or "", args.run

    if args.run and not args.no_run:
        print("执行装配：%s" % brief(args.run, 300))
        p = subprocess.run(args.run, shell=True, capture_output=True,
                           encoding="utf-8", errors="replace")
        exit_code = str(p.returncode)
        errs = parse_stderr(p.stderr) or parse_stderr(p.stdout)
        out_tail = [x for x in (p.stdout or "").strip().split("\n") if x.strip()][-6:]
        if out_tail:
            print("--- 输出尾部 ---")
            for x in out_tail:
                print("  " + x)
        print("退出码：%s" % exit_code)

    # 报告：优先从 --report；否则从 --out 猜（如果命令里带 --out）
    report = args.report
    if not report and args.run:
        m = re.search(r"--out\s+\"?([^\"\s]+)\"?", args.run)
        if m:
            cand = os.path.join(m.group(1), "装配自检报告.md")
            if os.path.isfile(cand):
                report = cand
    rows, p_, f_, w_ = parse_report(report)

    if exit_code == "":
        exit_code = "0" if (rows and f_ == 0) else "?"

    rnd = write_section(log_path, args.book, exit_code, errs, rows, p_, f_, w_, cmd, args.fixing)

    print()
    print("台账已更新：%s（第 %d 轮）" % (log_path, rnd))
    if errs or [r for r in rows if r["status"] != "PASS"]:
        bad = len(errs) + len([r for r in rows if r["status"] != "PASS"])
        print("本轮有 %d 条未通过，分类与建议动作已写进台账。" % bad)
    else:
        print("本轮全部通过。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
