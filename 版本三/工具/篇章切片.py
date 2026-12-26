# -*- coding: utf-8 -*-
"""篇章切片：把长篇文本按「半部 / 卷 / 集 / 章 / 章内小节」切成可直接派发给批次 Agent 的切片。

用法
----
    # 1) 只做结构侦察，不写任何文件
    python 篇章切片.py --source 书.txt --list

    # 2) 按「分区序号:章号范围」切片，逗号分隔可多段（推荐）
    python 篇章切片.py --source 书.txt --span "1:1-283,2:1-20" --out 切片目录

    # 3) 或按全局序号切片
    python 篇章切片.py --source 书.txt --from-index 1 --to-index 303 --out 切片目录

    # 4) 同时写出机器可读事实源（章节映射.json + 作品清单.单书.json）
    python 篇章切片.py --source 书.txt --from-index 1 --to-index 303 --out 切片目录 --manifest-out 工程目录

`--span` 的「分区序号」就是 `--list` 分区表第 1 列（1 起）；章号用**原文章号**，
不是全局序号。要跨分区请用 `--from-index/--to-index`（全局序号，全书唯一）。

为什么必须是常驻工具，而不是每次现写脚本
--------------------------------------------
切章是每本书都要走的一步，而它踩过的坑已经出现过多次：

1. 编码不统一——同一批 txt 里 utf-8-sig 与 gb18030 混装。判据必须同时看
   「能否解析出章节标题」和「汉字占比是否正常」，缺一条就会静默退到
   errors="ignore" 并丢掉无法解码的字节。
2. 分区重号——网文常按「卷」或「集」重新编号，同一个「第5章」在全书出现多次。
   全局唯一序号只能由本工具生成，不能假定原文编号唯一。
3. 索引区与章内小节——部分 txt 在正文后附「章节索引」，会在同一分区内造成编号
   回退与重号（曾被误当正文，把一个批次切成上百万字）；另有 txt 把
   「后记（一）～（八）」「番外」压在末章的标题块里，单块可达数万汉字。
4. 「集」被误当「章」——部分作品用「集」作为章内子分区（如《无限恐怖》37 集），
   集内章号各自从「第一章」重启。若忽略「集」，章号会在每集开头回退，
   单调递增判据会把后续所有章误判为「索引行」而全部剔除。
5. 不写卷标题的换卷——有些 txt 一个「第 X 卷」都不写，只在每卷开始时把章号重置
   为 1。这种重置是**有效分区边界**，不能像目录回退那样整段丢弃，否则后半本全丢。
6. 目录行缩进混入正文——个别 txt 会把下一条目录行缩进写进上一章正文首行
   （如「第091章 卖力的魔镜」正文里又出现「第978章 卖力的魔镜…」）。
   缩进的、且是前章标题前缀的那种章标题行，不是新的章边界。

以上六类都在下面被显式处理并报警，不允许静默通过。

统一结构
--------
`build_index` 返回**扁平分区**：`volumes = [{kind, no, title, half, units}, …]`，
`kind ∈ {half, vol, ji, auto, book}`。半部 / 卷 / 集 / 自动分卷一律是同级分区，
章号单调比较**只在分区内部**进行，所以「分卷重号」「分集重号」都能通过。
消费脚本一律走 `iter_vol_jis(volumes)` 取 `(分区标签, 章单元列表)`，
**不要**直接索引 `vol["units"]`，也不要再各自实现一套切法。
"""

import argparse
import hashlib
import json
import os
import re
import statistics

CJK = re.compile(r"[\u4e00-\u9fff]")

# 必须带 re.M：这两个模式既用于逐行 match，也用于整文本 search 做编码判据。
# 漏掉 re.M 会让整文本 search 只在第 0 行生效，把合格编码误判为不合格。
#
# ⚠️ 2026-10-27 修（严重）：行首的空白必须写成 [ \t\u3000]*，**不能写 \s***。
# Python 的 `^` 在 re.M 下匹配行首，但紧随的 `\s*` 可以继续吃掉换行符，于是
# `^\s*第` 能从「上一行的行尾换行 + 空行 + 正文里的‘第X章’」开始匹配——
# 也就是说，一行正文只要以「第N章/回」开头（作者的话「第三章到了。」「第二章到。」），
# 就会被当成章标题。实测《遮天》有 138 处这类正文行（网文作者常写「第2章到，
# 接着去写第三章」），造成 138 次章号回退，把 1865 个标题行里的 375 章当
# 「索引区」整段剔除（1490/1865），并连带丢掉约 62 万汉字。
# 2026-11-06 扩：加入「幕」。实体书（尤其青春/类型文学单行本）常用
# 「序章 → 第一幕…第N幕」而非「第N章」。原正则只认 章节回，实测《龙族》实体版
# 全书 88 个单元只切出 56 个——《火之晨曦》11 个、《悼亡者之瞳》21 个（合计约 55 万汉字，
# 占全书三分之一以上）**一条都没识别**，而 --list 仍打印「报警：无」。
# 章与幕共用同一套编号单调判据，故并入同一字符类，不另立层级。
CHAPTER_RE = re.compile(r"^[ \t\u3000]*第[ \t\u3000]*([0-9０-９一二三四五六七八九十百千零两]+)[ \t\u3000]*([章节回幕])[ \t\u3000]*(.*)$", re.M)
# 行内任意位置的章标记（用于拆「第169章 偷渡 第170章 火焚太上」这类合并标题行）。
# 不能复用 CHAPTER_RE：它带 `^`，finditer 不会从行中间起匹配。
CHAPTER_ANY_RE = re.compile(r"第[ \t\u3000]*([0-9０-９一二三四五六七八九十百千零两]+)[ \t\u3000]*([章节回幕])[ \t\u3000]*([^第]*?)(?=[ \t\u3000]*第[ \t\u3000]*[0-9０-９一二三四五六七八九十百千零两]+[ \t\u3000]*[章节回幕]|$)")
# 「序 章 白帝城」「序 幕 雨落狂流之暗」——序号不是数字，CHAPTER_RE 吃不到。
# 编号固定为 0，排在「第一幕/第一章」之前，不破坏分区内的单调序列。
# 防误杀：行首「序幕拉开…」这类正文句不带标题分隔，靠「标题短且不以句末标点收尾」挡住。
PROLOGUE_RE = re.compile(r"^[ \t\u3000]*序[ \t\u3000]*([章幕])[ \t\u3000]*(.*)$")
# 「第五卷里……」这类正文句不是卷标题；卷号后必须是空白、标题分隔标点或行尾。
VOLUME_RE = re.compile(r"^[ \t\u3000]*第[ \t\u3000]*([0-9０-９一二三四五六七八九十百千零两]+)[ \t\u3000]*卷(?=[ \t\u3000]|$|[：:·—\-])[ \t\u3000]*(.*)$", re.M)
SECTION_RE = re.compile(
    r"^[ \t\u3000]*(后记|番外|外传|完本感言|完结感言|作者的话|写在最后)[ \t\u3000]*"
    r"[（(]?[0-9零一二三四五六七八九十百两]{0,3}[）)]?[ \t\u3000]*[（(]?[完]?[）)]?[ \t\u3000]*$")
# 部分网文用「集」作为章内子分区（如《无限恐怖》37 集），集内章号各自从「第一章」重启。
# 这类文本会被误判为「编号回退」而全部删掉——因此单独识别，作为与「卷」平级的分区。
JICOL_RE = re.compile(r"^[ \t\u3000]*第[ \t\u3000]*([0-9０-９一二三四五六七八九十百千零两]+)[ \t\u3000]*集[ \t\u3000]*(.*)$", re.M)
# 部分作品用「上半部：初始」这类写法作为最高级分区。
HALF_RE = re.compile(r"^[ \t\u3000]*(上|下)(半部|部)[：:][ \t\u3000]*(.*)$", re.M)

# 分区类型 → 显示名。四种分区（半部/卷/集/自动分卷）同级，只有显示名不同。
LEVEL_NAME = {"half": "半部", "vol": "卷", "ji": "集", "auto": "自动分卷", "book": "未分卷"}

FULLWIDTH = "０１２３４５６７８９"
CN_DIGIT = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
            "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
CN_UNIT = {"十": 10, "百": 100, "千": 1000, "万": 10000}


def cn2int(s):
    """中文数字转整数。无法解析返回 None，由调用方按异常处理，不猜。"""
    if not s:
        return None
    s = s.translate(str.maketrans(FULLWIDTH, "0123456789"))
    if s.isdigit():
        return int(s)
    total, cur, seen = 0, 0, False
    for ch in s:
        if ch in CN_DIGIT:
            cur = CN_DIGIT[ch]
            seen = True
        elif ch in CN_UNIT:
            unit = CN_UNIT[ch]
            if ch == "万":
                total = (total + (cur or 1)) * unit
            else:
                total += (cur if cur else 1) * unit
            cur = 0
            seen = True
        else:
            return None
    return (total + cur) if seen else None


def read_source(path):
    """按「能解析出章节标题 + 汉字占比正常」两条判据确定编码。"""
    for enc in ("utf-8-sig", "utf-8", "gb18030", "utf-16"):
        try:
            text = open(path, encoding=enc).read()
        except Exception:
            continue
        if not text:
            continue
        if not (CHAPTER_RE.search(text) or VOLUME_RE.search(text) or JICOL_RE.search(text)):
            continue
        head = text[:400000]
        if len(CJK.findall(head)) / max(1, len(head)) < 0.25:
            continue
        return text, enc
    return open(path, encoding="utf-8", errors="ignore").read(), "utf-8(ignore)"


def scan_marks(lines):
    """识别半部/卷/集/章/小节五级标题。优先级：half > vol > ji > ch > sec。

    部分网文（如《无限恐怖》）用「集」作为章内子分区，集内章号各自从「第一章」重启。
    若把「集」忽略，章号会在每集开头回退，单调递增判据会把后续所有章误判为
    「索引行」而剔除。这里把「集」提升为与「卷」平级的分区标记，让章号单调比较只在
    同一分区内生效。

    另有一类目录残留：个别 TXT 把下一条目录行**缩进**写进上一章正文首行。缩进的、
    且是前章标题前缀的那种章标题行不是新章边界，直接跳过（否则会凭空多出一章，
    并把后续真章挤成「编号回退」而被剔除）。
    """
    # 2026-10-18 修：`第N回` 与 `第N章` 共用 CHAPTER_RE，正文中以「第N回」开头的段落
    # （如「第二回合，许流年挑选了『油门』。」）会被误判为章标题：既触发「自动识别分卷」
    # （「第一回合……」的 1 命中 num==1 分支），又造成编号回退，把后续真章整段当索引区剔除。
    # 实测《十日终焉》：1359 个章标题只切出 775 章，正文字数少了一半。
    # 判据：同一文件里 `章` 标记充足而 `回` 标记稀少（<10% 且不足 3 处）时，说明本书用
    # 「章」做标题、「回」只是正文用语，忽略之；章回体小说（回多章少）仍照常识别。
    _ch_n = _hui_n = 0
    for _l in lines:
        _m = CHAPTER_RE.match(_l)
        if _m:
            if _m.group(2) in ("章", "幕"):
                _ch_n += 1
            else:
                _hui_n += 1
    hui_is_body = _ch_n >= 20 and _hui_n < max(3, _ch_n * 0.1)

    marks = []
    previous_chapter_title = None
    for i, line in enumerate(lines):
        m = HALF_RE.match(line)
        if m:
            # 原文用「上半部：初始」，group(1) 是「上/下」，group(3) 是标题
            half_label = m.group(1)  # "上" 或 "下"
            marks.append((i, "half", 1 if half_label == "上" else 2, m.group(3).strip()))
            previous_chapter_title = None
            continue
        m = VOLUME_RE.match(line)
        if m:
            marks.append((i, "vol", cn2int(m.group(1)), m.group(2).strip()))
            previous_chapter_title = None
            continue
        m = JICOL_RE.match(line)
        if m:
            marks.append((i, "ji", cn2int(m.group(1)), m.group(2).strip()))
            previous_chapter_title = None
            continue
        m = PROLOGUE_RE.match(line)
        if m:
            _pt = m.group(2).strip()
            # 「序幕拉开的时候，天还没亮。」这类正文句：长且以句末标点收尾，不认。
            if len(_pt) <= 30 and (_pt == "" or _pt[-1] not in "。！？!?…～~，,"):
                marks.append((i, "ch", 0, _pt))
                previous_chapter_title = _pt
                continue
        m = CHAPTER_RE.match(line)
        if m:
            if hui_is_body and m.group(2) == "回":
                continue
            title = m.group(3).strip()
            if line[:1].isspace() and previous_chapter_title and title.startswith(previous_chapter_title):
                continue
            # 2026-10-27 修：**缩进的正文段**——网文里作者常写「第三章到了。」
            # 「第二章到，月票和前面的很近……」这类话，且段落用全角空格缩进。
            # 它们形如章标题、又以句末标点收尾，是真正文而不是标题。
            # 判据：以空白/全角空格缩进开头 **且** 以句末标点（。！？…～）」』）结尾
            # → 判为正文段。真正的章标题几乎不以句号收尾（实测三本书标题行无一如此）。
            # 实测《遮天》：此类正文段 138 处，不排除会把 375 章误当索引区剔除。
            if line[:1].isspace() and title and title[-1] in "。！？!?…～~":
                continue
            # 上一判据的补充：作者的话也常不带句末标点（「第二章到」「第三章到」），
            # 但紧跟着一行「——」。这类行同样不是章标题。
            # 判据：缩进 + 标题末尾是「到/完毕/更新/写好/上传」这类作者用语。
            if (line[:1].isspace() and title
                    and (title[-2:] in ("到了", "完毕", "更新", "写好", "上传")
                         or title.endswith("到"))):
                continue
            # 2026-10-27 修：**合并标题行**——部分 TXT 把两章标题连成一行，
            # 如「第169章 偷渡 第170章 火焚太上」。此时第 169 章没有独立正文，
            # 若只认第一个标记，第 169 章的空正文会被判残行、丢弃，进而把
            # 「第170章」当成紧邻它的下一条真章标题，触发后续整段剔除。
            # 判据：同一行内出现 ≥2 个「第N章」且行短 → 按出现顺序拆成多条标记。
            # 拆出的标记 start 相同，正文区间各自为空（真正的正文归最后一条之后）。
            _inner = list(CHAPTER_ANY_RE.finditer(line))
            if len(_inner) >= 2 and len(line.strip()) <= 60:
                for _m2 in _inner:
                    if hui_is_body and _m2.group(2) == "回":
                        continue
                    marks.append((i, "ch", cn2int(_m2.group(1)), _m2.group(3).strip()))
                previous_chapter_title = _inner[-1].group(3).strip()
                continue
            marks.append((i, "ch", cn2int(m.group(1)), m.group(3).strip()))
            previous_chapter_title = title
            continue
        m = SECTION_RE.match(line)
        if m:
            marks.append((i, "sec", None, line.strip()))
    return marks


def build_index(text, min_body):
    """返回 (lines, volumes, warnings)。volumes 是**扁平分区**列表。

    - 半部 / 卷 / 集 / 自动分卷一律作为同级分区（kind = half/vol/ji/auto/book）；
      章号单调比较只在分区内部进行，因此分卷重号、分集重号都能通过。
    - 没有任何卷标题、只在换卷时把章号重置为 1 的作品，由「自动分卷」兜住——
      否则后半本会被整段误判为索引区而丢弃（2026-10-12 实测 F3 夹具：4 章只剩 2 章）。
    - 残行（正文 < min_body 的章标题行）不再静默删除，保留并带 note 标注。
    - 空容器（如只作为包装、下属分区已收纳全部章节的半部）不进入 volumes。
    """
    lines = text.splitlines()
    marks = scan_marks(lines)

    # 过滤掉第一个半部标记之前的简介/目录区，避免它们被误当正文
    first_half = next((k for k, m in enumerate(marks) if m[1] == "half"), None)
    if first_half is not None and first_half > 0:
        # 丢弃第一个半部之前的所有标记（简介/目录区）
        marks = marks[first_half:]

    if not marks:
        # 2026-10-23 修：无任何章节标记时，原实现返回空分区、**零报警**——
        # 侦察打印「可切章节：0 / 正文字数：0 汉字 / 报警：无」，然后切片报
        # 「选定范围为空，请核对 --span」，把「这篇没有章节标记」说成「你参数给错了」。
        # 单篇/短篇（实测 3205 汉字的轻小说短篇）根本走不完链路。
        # 现在：正文够长就**整篇当一章**，并把这件事写进报警；太短才算无效源。
        total = len(CJK.findall(text))
        if total >= max(600, min_body * 3):
            title = next((l.strip() for l in lines if l.strip()), "")
            return lines, [{
                "kind": "book", "no": 1, "title": "（未分卷）", "half": None,
                "units": [{
                    "kind": "ch", "num": 1, "title": title, "is_sec": False,
                    "start": 0, "end": len(lines), "cjk": total,
                    # 早退路径不经过末尾的全局序号分配循环，这两个键必须自己给，
                    # 否则 unit_gno() 抛 KeyError: 'global_no'（2026-10-23 实测踩到）。
                    "global_no": 1, "parent_global": 1,
                    "note": "全文无章节标记，按单章处理",
                }],
            }], ["**未识别到章节标记**（无「第N章/卷/集」行）：按整篇一章处理（%d 汉字）。"
                 "章节级区间带因此退化为单点，只能是粗参照——见 局限与边界.md" % total]
        return lines, [], ["未识别到章节标记，且正文仅 %d 汉字（不足 600）：视为无效源" % total]

    parts = []
    cur_half = None
    last_ch = None  # 当前分区内最后一个「真章」的原文章号

    def new_part(kind, no, title):
        nonlocal last_ch
        parts.append({"kind": kind, "no": no, "title": title,
                      "half": cur_half, "units": []})
        last_ch = None
        return parts[-1]

    for k, (idx, kind, num, title) in enumerate(marks):
        end = marks[k + 1][0] if k + 1 < len(marks) else len(lines)
        if kind == "half":
            cur_half = num
            new_part("half", num, "")
            continue
        if kind == "vol":
            new_part("vol", num, title)
            continue
        if kind == "ji":
            new_part("ji", num, title)
            continue

        # 章 / 章内小节
        if not parts:
            new_part("book", 1, "（未分卷）")
        elif (kind == "ch" and num in (0, 1) and parts[-1]["units"]
              and last_ch is not None and last_ch >= 1):
            # 无卷标题、只在换卷时把章号重置为 1 —— 有效的分区边界，不能当目录回退丢弃。
            # 2026-11-06 扩：**序章/序幕（num=0）同样是分区边界**。实体书分册常用
            # 「序章 → 第一幕…第N幕」重启编号；序章不是 1，原判据不认，于是它把
            # `last_ch` 直接改写成 0，紧跟其后的「第一幕」就因 `last_ch > 1` 不成立而
            # 落回上一册的分区，整册被并进前一册并触发「编号回退」批量剔除。
            # 实测《龙族》实体版：悼亡者之瞳的序＋前 10 幕（约 20 万汉字）就是这么丢的。
            new_part("auto", len(parts) + 1, "（自动识别分卷）")
        cur = parts[-1]
        body = "\n".join(lines[idx + 1:end])
        u = {
            "kind": kind, "num": num, "title": title,
            "is_sec": kind == "sec",
            "start": idx, "end": end,
            "cjk": len(CJK.findall(body)),
        }
        # 半章/残行：正文字数不足但可能携带重要信息（如目录行误入正文），保留并标注。
        if kind == "ch" and u["cjk"] < min_body:
            u["note"] = "残行（%d 汉字）" % u["cjk"]
        # 2026-10-27：**合并标题行拆出的空头**（正文 0 字、后一条章号紧邻）不是残行，
        # 而是「第N章与第N+1章共用一段正文」的先头标记。标记出来供消费方识别，
        # 不当作独立可读单元统计，也不计入残行报警。
        if (kind == "ch" and u["cjk"] == 0 and cur["units"]
                and cur["units"][-1].get("start") == idx):
            u["note"] = "合并标题行的先头标记（正文并入下一章）"
            u["merged_head"] = True
        cur["units"].append(u)
        if kind == "ch":
            # 存**分区内最大值**而不是最后一条的号：序章（0）夹在册尾与下一册之间时，
            # 直接赋值会把序列高度打回 0，让下一册的「第一章」看起来不像重启。
            last_ch = num if last_ch is None else max(last_ch, num)

    # 分区内部做章号单调递增检查；分区之间互不干扰。
    warnings = []
    volumes = []
    for part in parts:
        kept = list(part["units"])  # 残行与章内小节都保留，只是不参与编号比较
        # 2026-10-27：合并标题行拆出的「先头标记」（cjk=0 且带 merged_head）也是真章，
        # 必须参与单调序列，否则它的章号会让后一条与前面断裂、把整段后续误剔。
        # 2026-11-01 修（严重）：**残行不进入单调序列**。残行的本义是「目录/索引行误入正文」，
        # 它一旦参与 `lastnum` 就会把序列抬到目录的最大章号；随后真正的正文章因为
        # 「编号回退且该章号已有正文」被逐条判为索引行剔除——一处残行可以吞掉其后整段正文。
        # 实测《逆流纯真年代》：81417 行是正文里连载文章的「第一章：…／第四章：…」（正文 0 字，
        # 判残行），紧接其后的 618 章真章全部被剔，793 章塌成 618 章、
        # global_no 711–723 共 4 章正文为空、723 章正文并进 724 章。
        # 残行仍保留在 `kept` 里（信息不丢），只是不参与「谁是索引区」的判定。
        real = [u for u in kept if not u["is_sec"] and u["cjk"] >= min_body]
        # 2026-10-27 改（严重）：原实现遇到「编号回退」就**另起一条新序列，最后只保留最长的
        # 那一条**，把较短的全部当「索引区」剔除。问题是真正的索引区（文末目录）与正文
        # 之间只隔一次回退时，这个「最长序列」判据会选中目录、把整本书的正文挤掉。
        # 实测《遮天》：全书只有 4 处回退（2 处合并标题行、2 处作者的话），原实现却把
        # 开头 1–300 余章整段判为次长序列丢弃，只留 1558 章、缺 306 个章号。
        #
        # 改为**局部跳过**：编号回退的标记单独判为「疑似索引行/重复标题」丢弃，
        # 序号**不回退**，序列继续向下走。只有回退到「已出现过的章号且该章号已有正文」
        # 才丢；否则（如合并标题拆出的空头）照常保留。
        # 这样判据从「全局择优」变成「逐点剔除」，一处异常最多影响一行。
        #
        # 2026-11-01 补：**「先头标记」的识别必须在剔除之后做**。合并标题行拆出的空头
        # （`merged_head`）在剔除阶段只占一个 `start` 位置、正文为 0，参与比较就会把
        # 后续真章的章号判成回退。这里先不认它，等 `real` 序列定下来再按「start 与上一条相同」
        # 判定——原实现在 build 阶段判定，条件 `cur["units"][-1].get("start") == idx` 永远为假
        # （前一条的 start 绝不可能等于本条 idx），该分支从未生效。
        seen_nums = {}
        kept_seq, dropped = [], []
        lastnum = None
        for u in real:
            n = u["num"]
            if lastnum is not None and n < lastnum:
                prev_u = seen_nums.get(n)
                # 回退到已收录的章号：重复标题 / 目录行 → 丢弃
                if prev_u is not None:
                    dropped.append((u, "编号回退且该章号已收录，判为重复标题/索引行"))
                    continue
                # 回退到从未收录过的章号：**这是索引区/目录段的特征**（目录从「第一章」起、
                # 章号远小于正文），整条丢弃；但序列保持原高度继续走，不因它回退。
                # 正文里真正的异常（合并标题空头、上/下配对）已在 `merged_head` 与
                # `cjk < min_body` 两条里排除，不会走到这里。
                dropped.append((u, "编号回退到未收录章号，判为索引区/目录段"))
                continue
            kept_seq.append(u)
            seen_nums.setdefault(n, u)
            lastnum = max(lastnum, n) if lastnum is not None else n
        best = kept_seq
        if dropped:
            detail = "；".join(
                "「第%s章 %s」%s" % (u["num"], (u["title"] or "(无题)")[:14], r)
                for u, r in dropped[:4])
            warnings.append("%s 剔除 %d 个标题行：%s" % (
                part_label(part) or "全书", len(dropped), detail))
        drop_ids = set(id(x) for x, _ in dropped)
        part["units"] = [u for u in kept if id(u) not in drop_ids]
        # 2026-11-01：合并标题行拆出的空头（正文 0 字、start 与上一条相同）在此标记，
        # 供消费方知道「这一章没有独立正文，正文并入下一章」。
        _prev_start = None
        for u in part["units"]:
            if (not u["is_sec"] and u["cjk"] == 0 and _prev_start == u["start"]
                    and not u.get("merged_head")):
                u["note"] = "合并标题行的先头标记（正文并入下一章）"
                u["merged_head"] = True
            _prev_start = u["start"]
        if part["units"]:
            volumes.append(part)

    # 每个「章单元」绑定到唯一分区，分配全局序号（全书唯一，唯一的事实源）。
    gno, parent = 0, None
    for part in volumes:
        for u in part["units"]:
            if u["is_sec"]:
                u["global_no"], u["parent_global"] = None, parent
            else:
                gno += 1
                u["global_no"], u["parent_global"], parent = gno, gno, gno
    return lines, volumes, warnings


def part_label(p):
    """把分区（含所属半部）拼成可读标签，如「第上半部 · 第1集 名为生化」。"""
    bits = []
    half = p.get("half")
    kind = p.get("kind")
    if half is not None and kind != "half":
        bits.append("第%s半部" % ("上" if half == 1 else "下"))
    if kind == "half":
        bits.append("第%s半部" % ("上" if p.get("no") == 1 else "下"))
    elif kind == "ji":
        bits.append(("第%s集 %s" % (p.get("no"), p.get("title") or "")).strip())
    elif kind == "vol":
        bits.append(("第%s卷 %s" % (p.get("no"), p.get("title") or "")).strip())
    elif kind == "auto":
        bits.append("（自动识别分卷）")
    else:
        bits.append(p.get("title") or "（未分卷）")
    return " · ".join(b for b in bits if b)


def iter_vol_jis(volumes):
    """把分区结构统一成 `(分区标签, 章单元列表)` 的迭代——**所有消费脚本必须走本函数**。

    2026-10-08 实测：消费脚本若直接写 `vol["units"]`，遇上三层结构（半部 → 集 → 章）
    会 `KeyError: 'units'` 崩溃、产出全空（单书版 `文风控制台.py` / `排他性检验.py`
    双双踩过）。2026-10-12 起两版 `build_index` 统一为**扁平分区**，本函数仍是唯一
    结构适配点；为兼容历史结构，带 `jis` 的嵌套形态也一并支持。消费脚本一律
    `for label, units in iter_vol_jis(volumes)`，不要直接索引 `vol["units"]` 或 `vol["jis"]`。
    """
    for item in volumes:
        jis = item.get("jis")
        if jis:
            for ji in jis:
                yield part_label(dict(ji, kind="ji", half=item.get("half"))), ji.get("units", [])
        else:
            yield part_label(item), item.get("units", [])


def per_volume_reset(volumes):
    """判断是否存在「分区重新编号」——任一分区（除首个）从第 1 章重新开始即为真。"""
    real = [p for p in volumes if p.get("units")]
    for p in real[1:]:
        first = next((u for u in p["units"] if not u["is_sec"]), None)
        if first is not None and first["num"] == 1:
            return True
    return False


def unit_gno(u):
    return u["global_no"] if u["global_no"] is not None else u["parent_global"]


def unit_label(u, vol):
    """生成可读的单元标题，格式如：第0001章 ｜ 第上半部 · 第1集 名为生化 ｜ 第1章

    残行标记取自 `note`（由 `--min-body` 决定），不再用硬编码阈值——
    否则 `--min-body` 调小时会把正常章也标成残行。
    """
    if u["is_sec"]:
        return "第%04d章 ｜ %s" % (u["parent_global"] or 0, u["title"])
    tail = "（残行）" if u.get("note") else ""
    tag = part_label(vol)
    if tag and tag != "（未分卷）":
        return "第%04d章 ｜ %s ｜ 第%s章%s" % (u["global_no"], tag, u["num"], tail)
    return "第%04d章 ｜ %s%s" % (u["global_no"], u["title"], tail)


def parse_span(span, volumes):
    """`--span` 以「分区序号:章号范围」切片，格式 1:1-283,2:1-20，逗号分隔可多段。

    分区序号 = `--list` 分区表第 1 列（1 起）。章号用**原文章号**，不是全局序号；
    跨分区请改用 `--from-index/--to-index`。旧版「卷号:章范围」写法在本结构下
    等同于「分区序号:章号范围」，因为卷就是分区的一种。
    """
    picked = []
    real = [p for p in volumes if p.get("units")]
    for part in [x.strip() for x in span.split(",") if x.strip()]:
        if ":" not in part:
            raise SystemExit("--span 段格式应为 分区序号:章号范围，例如 1:1-283,2:1-20")
        idx_s, rng = part.split(":", 1)
        idx = cn2int(idx_s.strip())
        if idx is None or not (1 <= idx <= len(real)):
            raise SystemExit("--span 分区序号超出范围：%s（本文件共 %d 个分区）"
                             % (idx_s.strip(), len(real)))
        a = b = None
        if rng.strip():
            if "-" in rng:
                a, b = rng.split("-", 1)
            else:
                a = b = rng
            a, b = cn2int(a.strip()), cn2int(b.strip())
        vol = real[idx - 1]
        cur = None
        for u in vol["units"]:
            if u["is_sec"]:
                # 章内小节跟随其所属章节：只有该章在范围内时才取
                if cur is not None and (a is None or a <= cur <= b):
                    picked.append((vol, u))
            else:
                cur = u["num"]
                if a is None or (a <= u["num"] <= b):
                    picked.append((vol, u))
    return picked


def main():
    ap = argparse.ArgumentParser(description="按分区/章/章内小节切片，供批次 Agent 使用")
    ap.add_argument("--source", required=True, help="原文本文件")
    ap.add_argument("--list", action="store_true", help="只做结构侦察，不写文件")
    ap.add_argument("--span", help="分区序号:章号范围，逗号分隔多段，例如 1:1-283,2:1-20；分区序号见 --list")
    ap.add_argument("--from-index", type=int, help="全局起始章序号（含）")
    ap.add_argument("--to-index", type=int, help="全局结束章序号（含）")
    ap.add_argument("--out", help="切片输出目录；不给则只打印清单")
    ap.add_argument("--per-batch", type=int, default=10,
                    help="每批单元数，默认 10；可按实际字数放宽到 20（再大即滑进规范明确反对的区间）")
    ap.add_argument("--min-body", type=int, default=120,
                    help="正文低于该汉字数视为目录/索引行，默认 120")
    ap.add_argument("--book", help="作品名，用于切片抬头；默认取文件名")
    ap.add_argument("--work-id", default="作品-01", help="作品编号；写入机器可读清单")
    ap.add_argument("--manifest-out", help="输出章节映射与单作品清单 JSON；默认写入 --out")
    args = ap.parse_args()

    log = []
    def out(s=""):
        log.append(s)
        try:
            print(s)
        except Exception:
            pass

    if not os.path.isfile(args.source):
        raise SystemExit("源文件不存在：%s" % args.source)

    text, enc = read_source(args.source)
    lines, volumes, warnings = build_index(text, args.min_body)
    reset = per_volume_reset(volumes)
    book = args.book or os.path.splitext(os.path.basename(args.source))[0]

    all_u = [(p, u) for p in volumes for u in p["units"]]
    ch_units = [(p, u) for p, u in all_u if not u["is_sec"]]
    lens = [u["cjk"] for _, u in ch_units]
    total_cjk = sum(u["cjk"] for _, u in all_u)
    med = statistics.median(lens) if lens else 0

    out("==== 结构侦察 · %s ====" % book)
    out("源文件：%s" % args.source)
    out("编码判定：%s   行数：%d" % (enc, len(lines)))
    out("可切章节：%d   章内小节：%d   分区数：%d   分区重号：%s" % (
        len(ch_units), len(all_u) - len(ch_units),
        len(volumes), "是" if reset else "否"))
    out("正文字数（不含简介与前附）：%d 汉字（约 %.1f 万字）" % (total_cjk, total_cjk / 10000))
    if lens:
        out("章长：平均 %d，中位 %d，最短 %d，最长 %d（汉字）" % (
            round(statistics.mean(lens)), round(med), min(lens), max(lens)))

    # ---------------------------------------------------------------- 2026-11-06 加固
    # ① **正文覆盖率体检**。这治的是本工具最危险的一类失效：**漏了内容却不报警**。
    # 起因：《龙族》实体版用「序章 → 第一幕…第N幕」分节，CHAPTER_RE 只认「章节回」，
    # 全书 88 个单元只切出 56 个——《火之晨曦》11 个 +《悼亡者之瞳》21 个、约 58 万汉字
    # 一条都没识别，而本工具照旧打印「报警：无——编号连续、无回退、无过短标题行」。
    # 根因不是「正则漏了一种写法」（那个已经补了），而是**这里所有统计量都只在已识别
    # 范围内自算**：章长、总数、分区全部分母是「已切出的章」，它看不见自己漏掉的东西。
    # 现在拿全文汉字数当外部分母，低于 85% 直接进报警——整卷/整册/分幕被吞必触发。
    full_cjk = len(CJK.findall(text))
    if full_cjk and total_cjk:
        cov = 100.0 * total_cjk / full_cjk
        out("正文覆盖率：**%.1f%%**（已识别 %d / 全文 %d 汉字）" % (cov, total_cjk, full_cjk))
        if cov < 85.0:
            warnings.append(
                "**正文覆盖率仅 %.1f%%**——已识别 %d 汉字，全文 %d 汉字，尚有 %d 汉字未进入任何章节。"
                "这是「整卷/整册/分幕被吞掉」的典型征兆。派批次之前必须查三件事："
                "①章节标记是否只有「第N章」（本书是否还用「第N幕」「序章/序幕」「第N回」）；"
                "②是否多册各自重排编号、且首章不是「第一章」；"
                "③文末是否有独立番外/后记/完本感言被漏。"
                "另注意第二种形态：漏在**中间**的单元不会让字数变少，会被整段并进前一个"
                "已识别章的末尾——看「超长章候选」里有没有异常膨胀的章。"
                % (cov, total_cjk, full_cjk, full_cjk - total_cjk))
    # ② **前附区告警**。作者自述（扉页献词、卷首题记、创作谈、作者的话）常整块落在
    # 第一个章节标记之前，被本工具当「简介与前附」排除——于是 `Evidence type: 直接自述`
    # 这一整类证据永远进不了批次。实测《龙族》：扉页献词在第 1 章 line_start 之前，
    # 44 批全跑完，第 21 组只捞到 5 条，最关键的献词与《龙族Ⅲ》创作谈都漏了，
    # 只能事后手工补。凡前附区够长就必须单独扫。
    if volumes:
        _first = min(u["start"] for p in volumes for u in p["units"])
        front_cjk = len(CJK.findall("".join(lines[:_first])))
        if front_cjk >= 300:
            out("前附区（第一个章节标记之前）：%d 汉字，未进入任何批次" % front_cjk)
            warnings.append(
                "前附区 %d 汉字未进入任何批次——扉页献词 / 卷首题记 / 创作谈 / 作者的话常落在此处，"
                "属 `Evidence type: 直接自述`，是全书置信度最高的一类证据。"
                "派批次之前须单独扫这一段并逐条记录；若确实只是内容简介与广告页，也请在"
                "批次账本里注明「前附已核，无自述」，不要靠默认略过。" % front_cjk)
    out("")
    out("| # | 分区 | 层级 | 章数 | 小节 | 汉字 |")
    out("|---|---|---|---|---|---|")
    for i, p in enumerate(volumes, 1):
        cus = [u for u in p["units"] if not u["is_sec"]]
        out("| %d | %s | %s | %d | %d | %d |" % (
            i, part_label(p), LEVEL_NAME.get(p.get("kind"), "分区"),
            len(cus), len(p["units"]) - len(cus),
            sum(u["cjk"] for u in p["units"])))
    out("")

    if warnings:
        out("报警与说明（需人工确认；「已剔除」的条目才涉及丢内容）：")
        for w in warnings:
            out("  · " + w)
    else:
        out("报警：无——编号连续、无回退、无过短标题行。")
    out("")

    secs = [(p, u) for p, u in all_u if u["is_sec"]]
    if secs:
        out("章内小节（已在切片中独立成节，避免单块过大）：")
        for _p, u in secs:
            out("  · 第%04d章 ｜ %s（%d 汉字）" % (u["parent_global"] or 0, u["title"], u["cjk"]))
        out("")

    short = [(p, u) for p, u in ch_units if med and u["cjk"] < med / 3]
    if short:
        out("短章候选（不足中位 1/3）——多属作者自述、公告或感言，"
            "对应规格中「直接自述」证据类型，必须逐字阅读：")
        for _p, u in short:
            out("  · 全局第%04d章 ｜ %s：%d 汉字" % (u["global_no"], u["title"], u["cjk"]))
        out("")

    longu = [(p, u) for p, u in ch_units if med and u["cjk"] > med * 3]
    if longu:
        # 2026-11-06：这条不只是「批次预算」提醒。**中间有单元没被识别时，它的正文不会
        # 消失，而是整段灌进前一个已识别章的末尾**——表现就是某一章突然膨胀数倍。
        # 实测夹具：5 个「壹之N」单元被并进第 5 章，该章 396 → 2416 汉字（6.1 倍）。
        # 体积覆盖率抓不到的第二种漏识别形态，要靠这一条抓。
        out("超长章候选（超中位 3 倍）——两种可能，都要核：①真的长，注意批次预算；"
            "②**中间有单元未被识别，正文灌进了前一章**：")
        for _p, u in longu:
            out("  · 全局第%04d章 ｜ %s：%d 汉字" % (u["global_no"], u["title"], u["cjk"]))
        out("")

    if args.span:
        picked = parse_span(args.span, volumes)
    elif args.from_index is not None:
        hi = args.to_index if args.to_index is not None else unit_gno(all_u[-1][1])
        picked = [(p, u) for p, u in all_u if args.from_index <= unit_gno(u) <= hi]
    elif args.list:
        out("（--list 模式，仅侦察，未写切片。）")
        return
    else:
        picked = all_u

    if not picked:
        raise SystemExit("选定范围为空，请核对 --span / --from-index")

    picked_cjk = sum(u["cjk"] for _, u in picked)
    batches = [picked[i:i + args.per_batch] for i in range(0, len(picked), args.per_batch)]
    out("选定范围：%d 个单元（%d 章 + %d 小节），%d 汉字，分 %d 批（每批 %d 单元）" % (
        len(picked), len([1 for _, u in picked if not u["is_sec"]]),
        len([1 for _, u in picked if u["is_sec"]]), picked_cjk, len(batches), args.per_batch))
    est_all = int(picked_cjk * 1.5)
    # 输出/输入比用实测值，不用早期估算：阶段一 31 批 414 条，账本 238.8KB（约 8 万汉字）
    # 对 108.8 万汉字输入，实际比约 0.07。早期估的 0.39 是自由生成的比值，不适用于短结构化账本。
    out("预估批次层输入 token 合计：%d（约 %.2fM）；按实测输出/输入比 0.07 估算输出约 %d" % (
        est_all, est_all / 1e6, int(est_all * 0.07)))
    out("")
    out("| 批次 | 分区 | 单元范围 | 全局序号 | 单元数 | 汉字 | 预估输入 token |")
    out("|---|---|---|---|---|---|---|")

    rows = []
    for bi, batch in enumerate(batches, 1):
        cjk = sum(u["cjk"] for _, u in batch)
        p0 = batch[0][0]
        same = all(x[0] is p0 for x in batch)
        vlabel = part_label(p0) if same else "跨分区"
        # 跨分区批次不能简单取首末章号，否则会出现「第281–7章」这种无意义区间
        segs = []
        for pp, uu in batch:
            if uu["is_sec"]:
                continue
            if segs and segs[-1][0] is pp:
                segs[-1][2] = uu["num"]
            else:
                segs.append([pp, uu["num"], uu["num"]])
        if not segs:
            nrng = "仅小节"
        elif len(segs) == 1:
            nrng = ("第%d–%d章" % (segs[0][1], segs[0][2])) if segs[0][1] != segs[0][2] \
                else ("第%d章" % segs[0][1])
        else:
            nrng = "＋".join(
                ("%s 第%d–%d章" % (part_label(s[0]), s[1], s[2])) if s[1] != s[2]
                else ("%s 第%d章" % (part_label(s[0]), s[1])) for s in segs)
        gn = [unit_gno(u) for _, u in batch]
        out("| 批次-%02d | %s | %s | %d–%d | %d | %d | %d |" % (
            bi, vlabel, nrng, min(gn), max(gn), len(batch), cjk, int(cjk * 1.5)))
        rows.append((bi, vlabel, batch, cjk, nrng, min(gn), max(gn)))

    if not args.out:
        out("")
        out("（未指定 --out，未写任何切片文件。加 --out 目录 即可落盘。）")
        return

    os.makedirs(args.out, exist_ok=True)
    for bi, vlabel, batch, cjk, nrng, g0, g1 in rows:
        head = [
            "# %s · 批次-%02d" % (book, bi),
            "# 范围：全局第%04d–%04d章｜%s｜%s｜%d 个单元 %d 汉字" % (
                g0, g1, vlabel, nrng, len(batch), cjk),
            "# 本文件由 工具/篇章切片.py 生成。正文逐字未改，仅章首标题行加入全局序号前缀。",
            "# 每条条目的 Sources 必须照抄本文件的章首标题（全局序号 + 原文分区章号）。",
            "",
        ]
        for p, u in batch:
            head.append("## " + unit_label(u, p))
            head.append("")
            head.extend(lines[u["start"] + 1:u["end"]])
            head.append("")
        with open(os.path.join(args.out, "批次-%02d.txt" % bi), "w",
                  encoding="utf-8", newline="\n") as f:
            f.write("\n".join(head))
    out("")
    out("已写出 %d 个切片文件到：%s" % (len(rows), args.out))

    man = os.path.join(args.out, "批次清单.md")
    with open(man, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(log) + "\n")
    print("清单已写出：%s" % man)

    # 机器可读事实源：后续覆盖率、来源核对、批次状态机都必须以它为准，
    # 不再各自从自然语言章节标题重新猜一遍。
    manifest_dir = args.manifest_out or args.out
    os.makedirs(manifest_dir, exist_ok=True)
    source_sha = hashlib.sha256(text.encode("utf-8")).hexdigest()
    chapter_map = []
    for p, u in ch_units:
        chapter_map.append({
            "canonical_chapter": u["global_no"], "volume": p.get("no"),
            "part": part_label(p), "part_kind": p.get("kind"),
            "source_chapter": u["num"], "title": u["title"],
            "line_start": u["start"] + 1, "line_end": u["end"],
            "cjk": u["cjk"],
        })
    chapter_map_path = os.path.join(manifest_dir, "章节映射.json")
    with open(chapter_map_path, "w", encoding="utf-8", newline="\n") as f:
        json.dump({"schema_version": "chapter-map/v1", "work_id": args.work_id,
                   "source": os.path.abspath(args.source), "source_sha256": source_sha,
                   "chapters": chapter_map, "warnings": warnings}, f,
                  ensure_ascii=False, indent=2)
        f.write("\n")
    work_manifest = {
        "schema_version": "works-manifest/v1", "author": "待填写",
        "works": [{"work_id": args.work_id, "title": book,
                   "source": os.path.abspath(args.source), "chapter_map": chapter_map_path,
                   "batch_dirs": [os.path.abspath(args.out)],
                   "batches": [{"batch_id": bi, "chapter_range": [
                       unit_gno(u) for _, u in batch if not u["is_sec"]
                   ]} for bi, _, batch, _, _, _, _ in rows]}]
    }
    work_manifest_path = os.path.join(manifest_dir, "作品清单.单书.json")
    with open(work_manifest_path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(work_manifest, f, ensure_ascii=False, indent=2); f.write("\n")
    print("章节映射已写出：%s" % chapter_map_path)
    print("单书清单已写出：%s（多书时合并各作品数组并填写 author）" % work_manifest_path)


if __name__ == "__main__":
    main()
