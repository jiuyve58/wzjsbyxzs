#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""批次账本渲染（batch-ledger/v1 JSON → 规范要求的 Markdown 镜像）

为什么需要它
------------
`参考规范/批次账本条目规范.md` 写明：**JSON 是一手事实源，Markdown 是人类可读镜像**。
但此前两件都由批次 Agent 手写：同一批证据写两遍，只要有一次只改了 JSON 或只改了 MD，
两份就永久分叉，而校验器只读 JSON —— **MD 漂了没人知道**（2026-10-24 起改为渲染生成）。

用法
----
    python 工具/批次账本渲染.py 项目/批次                # 目录：把其中每个 批次-NN.json 渲染成同名 .md
    python 工具/批次账本渲染.py 项目/批次/批次-01.json    # 单文件
    python 工具/批次账本渲染.py 项目/批次 --check        # 只比对，不写（退出码 1 = 有漂移）

约定
----
- 渲染是**幂等**的：同一份 JSON 反复渲染，字节完全一致（`--check` 依赖这一点）。
- 不覆盖人工补充内容：镜像里只写规范定义的字段；额外说明请在 JSON 里加 `note` 字段，
  渲染时会印在「批次信息」节末尾。
- `--check` 比较的是**条目条数与每条的名称/引证**，不比整篇字节——
  允许人工在 MD 里加注（加注不会被判成漂移），但条目本身不许对不上。
- **跨段引证（2026-11-01 修）**：`引证` 允许取自原文相邻两段，JSON 里带换行。
  旧版渲染把换行原样写进 `- 引证: …` 行，而 `FIELD` 是按行匹配的，镜像只读回第一行
  → 这类条目**永远**报「引证不一致」，`--render` 也修不好（渲染与比对两侧都错）。
  现在渲染把字段值压成单行（连续空白 → 一个空格），比对也按同一口径规范化；
  判据本身没放松：非空白字符必须逐字相同。
"""
import argparse
import io
import json
import os
import re
import sys

ENTRY_HEAD = re.compile(r'^### 条目\s+(\d+)\s*·\s*(.+?)\s*$', re.M)
FIELD = re.compile(r'^-\s*(Sources|引证|Evidence type|主题标签|排他性(?:\([^)]*\))?|描述|Confidence)\s*[:：]\s*(.*)$', re.M)

ORDER = ('sources', 'quote', 'evidence_type', 'tag', 'exclusivity', 'description', 'confidence')


def one_line(s):
    """字段值压成单行：连续空白（含换行、全角缩进）折成一个空格。

    镜像与比对共用同一口径，跨段引证才不会在 `--check` 里永久报漂移。
    """
    return re.sub(r'\s+', ' ', str(s or '')).strip()


def read_json(path):
    with io.open(path, encoding='utf-8') as fh:
        return json.load(fh)


def chapter_label(n):
    try:
        return '第%04d章' % int(n)
    except (TypeError, ValueError):
        return str(n)


def fmt_range(doc):
    rng = doc.get('chapter_range') or []
    if not rng:
        return '（未声明）'
    a, b = min(rng), max(rng)
    return chapter_label(a) if a == b else '%s-%s' % (chapter_label(a), chapter_label(b))


def skipped(doc):
    states = doc.get('chapter_states') or []
    out = []
    for st in states:
        if not isinstance(st, dict):
            continue
        if st.get('read') is False:
            out.append(chapter_label(st.get('canonical_chapter')))
    return out


def render(doc):
    """返回 Markdown 文本（末尾带一个换行）。"""
    batch = doc.get('batch_id') or '批次-??'
    out = []
    w = out.append
    w('# %s 证据账本' % batch)
    w('')
    w('> 本文件由 `工具/批次账本渲染.py` 从 `%s.json` 生成，**不要手改**——'
      '改 JSON 再重渲染，否则两份会分叉（`--check` 会报）。' % batch)
    w('')
    w('## 批次信息')
    w('')
    w('- 章节范围：%s' % fmt_range(doc))
    cjk = sum(int(st.get('cjk') or 0) for st in (doc.get('chapter_states') or [])
              if isinstance(st, dict))
    if cjk:
        w('- 实际汉字数：%d' % cjk)
    w('- 计入条目数：%d' % len(doc.get('entries') or []))
    sk = skipped(doc)
    if sk:
        w('- 跳过章节：%s（未读或判为无信号，原因记在 JSON 的 note 里）' % '、'.join(sk))
    if doc.get('note'):
        w('- 备注：%s' % str(doc['note']).strip())
    w('')
    w('## 条目')
    w('')
    for i, e in enumerate(doc.get('entries') or [], 1):
        if not isinstance(e, dict):
            continue
        w('### 条目 %02d · %s' % (i, str(e.get('name') or '').strip() or '（未命名）'))
        for key in ORDER:
            label = {'sources': 'Sources', 'quote': '引证', 'evidence_type': 'Evidence type',
                     'tag': '主题标签', 'exclusivity': '排他性', 'description': '描述',
                     'confidence': 'Confidence'}[key]
            w('- %s: %s' % (label, one_line(e.get(key))))
        w('')
    return '\n'.join(out).rstrip('\n') + '\n'


def parse_md(text):
    """抽出 [(序号, 名称, 引证)] 与每条字段字典，供 --check 比对。"""
    marks = list(ENTRY_HEAD.finditer(text))
    rows = []
    for i, m in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else len(text)
        block = text[m.start():end]
        f = {}
        for fm in FIELD.finditer(block):
            key = fm.group(1)
            key = 'exclusivity' if key.startswith('排他性') else {
                'Sources': 'sources', '引证': 'quote', 'Evidence type': 'evidence_type',
                '主题标签': 'tag', '描述': 'description', 'Confidence': 'confidence'}.get(key, key)
            f[key] = fm.group(2).strip()
        rows.append((int(m.group(1)), m.group(2).strip(), f))
    return rows


def compare(doc, md_text, md_path):
    """返回问题列表（空 = 一致）。"""
    probs = []
    rows = parse_md(md_text)
    entries = [e for e in (doc.get('entries') or []) if isinstance(e, dict)]
    if len(rows) != len(entries):
        probs.append('%s：镜像 %d 条 / JSON %d 条' % (md_path, len(rows), len(entries)))
    for idx, (no, name, f) in enumerate(rows):
        if idx >= len(entries):
            break
        e = entries[idx]
        if one_line(name) != one_line(e.get('name')):
            probs.append('%s：第 %d 条名称不一致（镜像「%s」/ JSON「%s」）'
                         % (md_path, no, name, e.get('name')))
        if one_line(f.get('quote', '')) != one_line(e.get('quote')):
            probs.append('%s：第 %d 条引证不一致（镜像「%s」/ JSON「%s」）'
                         % (md_path, no, f.get('quote', ''), e.get('quote')))
        for key in ('tag', 'evidence_type', 'confidence'):
            if one_line(f.get(key, '')) != one_line(e.get(key)):
                probs.append('%s：第 %d 条 %s 不一致（镜像「%s」/ JSON「%s」）'
                             % (md_path, no, key, f.get(key, ''), e.get(key)))
    return probs


def main():
    ap = argparse.ArgumentParser(description='把 batch-ledger/v1 JSON 渲染成 Markdown 镜像')
    ap.add_argument('paths', nargs='+', help='批次 JSON 文件或目录')
    ap.add_argument('--check', action='store_true',
                    help='只比对已有 .md 与 JSON 是否一致，不写文件（不一致时退出码 1）')
    ap.add_argument('--stdout', action='store_true', help='渲染结果打到标准输出，不写文件')
    args = ap.parse_args()

    files = []
    for raw in args.paths:
        if os.path.isdir(raw):
            files += [os.path.join(raw, x) for x in sorted(os.listdir(raw))
                      if x.endswith('.json')]
        else:
            files.append(raw)
    if not files:
        sys.exit('没有找到批次 JSON：%s' % ' '.join(args.paths))

    problems, written = [], 0
    for path in files:
        try:
            doc = read_json(path)
        except Exception as exc:
            problems.append('%s：读不出 JSON（%s）' % (path, exc))
            continue
        if doc.get('schema_version') != 'batch-ledger/v1':
            problems.append('%s：schema_version 不是 batch-ledger/v1，拒绝渲染' % path)
            continue
        text = render(doc)
        md_path = os.path.splitext(path)[0] + '.md'
        if args.stdout:
            print(text)
            continue
        if args.check:
            if not os.path.isfile(md_path):
                problems.append('%s：没有 Markdown 镜像（跑一次本工具生成）' % md_path)
                continue
            with io.open(md_path, encoding='utf-8') as fh:
                problems += compare(doc, fh.read(), md_path)
            continue
        with io.open(md_path, 'w', encoding='utf-8', newline='\n') as fh:
            fh.write(text)
        written += 1

    if problems:
        for x in problems:
            print('❌ ' + x, file=sys.stderr)
        sys.exit(1)
    if args.stdout:
        return
    if args.check:
        print('通过：%d 份镜像与 JSON 一致。' % len(files))
    else:
        print('已渲染 %d 份 Markdown 镜像。' % written)


if __name__ == '__main__':
    main()
