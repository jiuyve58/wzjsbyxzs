# -*- coding: utf-8 -*-
"""包体自检：对**已生成**的作者 Skill 交付包做产物级检查（不依赖合并产出）。

用途：装配器只能在「产出那一刻」拦人；这个脚本可以对任何一份现成包（包括别人
手里转来的旧包）做同一套检查，判断它是否踩过字段残缺 / 引用断链 / 清单过期。

四项检查：
  1  条目字段完整 —— 每个 `### <组>-NNN · 名称` 必须齐备 7 个必填字段（多书还需「所属作品」），
                    且不得出现「- 归入受控组: X - 所属作品: Y」这种两字段粘连。
  2  引用闭合    —— 包内 `组-NNN` 引用必须在本包出现过的条目 ID 池里；`批次-NNN` 单独统计。
  3  相对链接    —— `](路径)` 形式的相对链接必须能在包内解析。
  4  清单对账    —— `总入口.md`「完整清单」件数 / 条目必须等于包内实际文件。

退出码：0 = 全过；1 = 有问题（打印明细）。
用法：python 工具/包体自检.py <包目录> [--json 结果.json]
"""
import argparse
import collections
import io
import json
import os
import re
import sys

# 同 作者Skill组装.py：单组超 999 条时 ID 为四位（实测 能力机制-1000…），
# 只认三位会把整块条目漏检。
ENTRY_RE = re.compile(r'^### (\S+?)-(\d{3,4}) · (.+?)\s*$', re.M)
FIELD_RE = re.compile(r'^- ([^：:\n]{1,20})[：:]\s*(.*)$')
REQUIRED = ('Sources', '引证', 'Evidence type', '主题标签', '归入受控组',
            '来源批次', '条目哈希')
KNOWN = REQUIRED + ('所属作品', '排他性', '描述', 'Confidence', 'Observation',
                    'Mechanism', 'Transferable principle', 'Controls', 'Limits',
                    '章节范围', '实际汉字数', '计入条目数', '跳过章节', '标签使用', '跨卷说明')
GLUE_RE = re.compile(r'-\s*(?:%s)\s*[：:]' % '|'.join(re.escape(k) for k in KNOWN))
LINK_RE = re.compile(r'\[[^\]]*\]\(((?:[^()]|\([^()]*\))+)\)')
INDEX_HEADING = '## 四、本目录的完整清单'


def key_of(name):
    name = name.strip()
    for k in KNOWN:
        if name == k or name.startswith(k + '(') or name.startswith(k + '（'):
            return k
    return name


def read(p):
    with io.open(p, encoding='utf-8', errors='replace') as fh:
        return fh.read()


def iter_md(root):
    for dp, dn, fn in os.walk(root):
        dn[:] = [d for d in dn if d not in ('__pycache__', '.git')]
        for f in fn:
            if f.endswith('.md'):
                p = os.path.join(dp, f)
                yield os.path.relpath(p, root).replace(os.sep, '/'), read(p)


def check_fields(texts):
    problems, pool, total = [], set(), 0
    for rel, text in texts.items():
        marks = list(ENTRY_RE.finditer(text))
        if not marks:
            continue
        miss = collections.Counter()
        glue = []
        for i, m in enumerate(marks):
            pool.add('%s-%s' % (m.group(1), m.group(2)))
            end = marks[i + 1].start() if i + 1 < len(marks) else len(text)
            block = text[m.start():end]
            cut = block.find('\n## ')
            if cut > 0:
                block = block[:cut]
            got = {}
            for line in block.split('\n')[1:]:
                fm = FIELD_RE.match(line)
                if not fm:
                    continue
                k, v = key_of(fm.group(1)), fm.group(2)
                if GLUE_RE.search(v) and len(glue) < 2:
                    glue.append(line.strip()[:90])
                got[k] = v
            for r in REQUIRED:
                if r not in got:
                    miss[r] += 1
        total += len(marks)
        for k, v in sorted(miss.items()):
            problems.append('%s：%d / %d 条缺字段「%s」' % (rel, v, len(marks), k))
        if glue:
            problems.append('%s：字段粘连（例：%s）' % (rel, ' ／ '.join(glue)))
    return problems, dict(entries=total, pool=len(pool))


def check_refs(texts, pool):
    problems = []
    bad = collections.defaultdict(set)
    n_ref = n_batch = 0
    for rel, text in texts.items():
        masked = re.sub(r'批次-\d{3,4}', '\u3000', text)
        n_batch += len(re.findall(r'批次-\d{3,4}', text))
        for mm in re.finditer(r'([\u4e00-\u9fff]{2,8})-(\d{3,4})', masked):
            eid = '%s-%s' % (mm.group(1), mm.group(2))
            n_ref += 1
            if eid not in pool:
                bad[rel].add(eid)
    for rel, ids in sorted(bad.items()):
        problems.append('%s：引用不存在的条目 %d 个（%s）'
                        % (rel, len(ids), '、'.join(sorted(ids)[:8])))
    return problems, dict(refs=n_ref, batch_refs=n_batch)


def check_links(root, texts):
    problems = []
    have = set(texts)
    for rel, text in texts.items():
        base = os.path.dirname(rel)
        for m in LINK_RE.finditer(text):
            tgt = m.group(1).split('#')[0].strip()
            if not tgt or tgt.startswith(('http://', 'https://', 'mailto:')):
                continue
            norm = os.path.normpath(os.path.join(base, tgt)).replace(os.sep, '/')
            if tgt.startswith('/'):
                norm = tgt.lstrip('/')
            if norm not in have and not os.path.exists(os.path.join(root, norm)):
                problems.append('%s：链接指向不存在的文件 %s' % (rel, tgt))
    return problems, dict(links=sum(1 for t in texts.values() for _ in LINK_RE.finditer(t)))


def check_index(root):
    """清单对账。允许多书版把 `总入口.md` 放在子目录（如 `作者级模型/`），
    此时以它所在目录为对账范围。"""
    cand = [os.path.join(root, '总入口.md')]
    for dp, dn, fn in os.walk(root):
        if '总入口.md' in fn:
            p = os.path.join(dp, '总入口.md')
            if p not in cand:
                cand.append(p)
    p = next((x for x in cand if os.path.isfile(x)), '')
    if not p:
        return ['包内没有 总入口.md，无法对账清单'], {}
    scope = os.path.dirname(p)
    txt = read(p)
    if INDEX_HEADING not in txt:
        return ['%s 里没有「%s」' % (os.path.relpath(p, root), INDEX_HEADING)], {}
    body = txt.split(INDEX_HEADING, 1)[1]
    listed = set(re.findall(r'^- `(.+?)`\s*$', body, re.M))
    actual = set()
    for dp, dn, fn in os.walk(scope):
        dn[:] = [d for d in dn if d not in ('__pycache__', '.git')]
        for f in fn:
            actual.add(os.path.relpath(os.path.join(dp, f), scope).replace(os.sep, '/'))
    problems = []
    if listed != actual:
        only_l = sorted(listed - actual)[:8]
        only_d = sorted(actual - listed)[:8]
        problems.append('清单与磁盘不一致（对账范围 %s）：清单 %d 件 / 磁盘 %d 件；'
                        '清单多出 %s；磁盘多出 %s'
                        % (os.path.relpath(scope, root) or '.',
                           len(listed), len(actual), only_l or '无', only_d or '无'))
    return problems, dict(listed=len(listed), actual=len(actual))


JUNK_DIRS = ('__pycache__',)
JUNK_NAMES = ('.DS_Store', 'Thumbs.db', 'desktop.ini')
JUNK_SUFFIX = ('.pyc', '.pyo', '.log', '.tmp', '.bak', '.orig', '.swp')


def check_hygiene(root):
    """五、交付卫生 —— 包里不许有缓存与临时文件。

    2026-10-23 加：前四个检查的 `os.walk` 都显式跳过 `__pycache__`（为了不扫到缓存里的
    Markdown），结果是**跳过扫描**和**跳过错判**一起生效——v3 交付包里躺着
    `工具/__pycache__/` 21 个 `.pyc`，四道检查全 PASS、清单 105 件也「对得上」（因为
    两边都把它们排除了）。买家解压后看到一堆 `.cpython-313.pyc`，这就是残包。
    「不扫」不等于「没有」，所以这条必须单独立项，扫的就是那些被排除的目录。
    """
    problems = []
    n = 0
    for dp, dn, fn in os.walk(root):
        for d in list(dn):
            if d in JUNK_DIRS:
                cnt = sum(len(f) for _dp, _dn, f in os.walk(os.path.join(dp, d)))
                problems.append('%s/ 是缓存目录（%d 个文件），不得随包分发'
                                % (os.path.relpath(os.path.join(dp, d), root).replace(os.sep, '/'), cnt))
                n += cnt
        for f in fn:
            if f in JUNK_NAMES or f.endswith(JUNK_SUFFIX):
                problems.append('临时/缓存文件：%s'
                                % os.path.relpath(os.path.join(dp, f), root).replace(os.sep, '/'))
                n += 1
    return problems, dict(junk=n)


def iter_docs(root):
    """md + txt。工具引用检查要连 INSTALL(使用说明).txt 一起看——买家最先读的就是它。"""
    for dp, dn, fn in os.walk(root):
        dn[:] = [d for d in dn if d not in ('__pycache__', '.git')]
        for f in fn:
            if f.endswith(('.md', '.txt')):
                p = os.path.join(dp, f)
                yield os.path.relpath(p, root).replace(os.sep, '/'), read(p)


# `工具/xxx.py`，但排除 `<蒸馏工程>/工具/xxx.py` 这种显式指向包外的写法。
TOOL_REF_RE = re.compile(r'(?<!蒸馏工程>/)(?<![A-Za-z0-9_>/])工具/([A-Za-z0-9_\u4e00-\u9fa5]+\.py)')
# 这两支只作为动态依赖被 import，买家不必知道它们能单独敲，允许没被点名。
TOOL_DEP_OK = ('篇章切片.py', '排他性检验.py')


def check_tool_refs(root, texts=None):
    """六、工具引用闭合 —— 文档点名的 `工具/xxx.py` 必须真在包里，反之亦然。

    2026-10-30 加。起因：四个交付包同时出现「总入口写含三支入口脚本、清单列 24 行、
    磁盘却只有 8 支」——装配器把 PACK_TOOLS 从 5 支一路加到 24 支，模板里的数字没跟；
    反过来精简包体时又留下「文档让你跑 工具/风格判别.py，包内根本没这文件」。
    这类不一致单靠人读文档查不出来：每一份文档单看都自洽，错的是文档与磁盘之间。
    """
    td = os.path.join(root, '工具')
    on_disk = set()
    if os.path.isdir(td):
        on_disk = set(f for f in os.listdir(td) if f.endswith('.py'))

    cited = {}
    for name, text in iter_docs(root):
        for m in TOOL_REF_RE.finditer(text):
            cited.setdefault(m.group(1), set()).add(name)

    problems = []
    missing = sorted(f for f in cited if f not in on_disk)
    for f in missing:
        problems.append('文档点名 `工具/%s`（见于 %s），但包内没有这个文件'
                        % (f, '、'.join(sorted(cited[f])[:3])))
    unused = sorted(on_disk - set(cited) - set(TOOL_DEP_OK))
    for f in unused:
        problems.append('包内有 `工具/%s`，但没有任何文档提到它（买家不知道它能用）' % f)
    return problems, dict(on_disk=len(on_disk), cited=len(cited),
                          missing=len(missing), unused=len(unused))


def main():
    ap = argparse.ArgumentParser(description='作者 Skill 交付包产物级自检')
    ap.add_argument('package', help='包目录')
    ap.add_argument('--json', dest='json_out', default='', help='机读结果输出路径')
    args = ap.parse_args()
    root = os.path.abspath(args.package)
    if not os.path.isdir(root):
        sys.exit('目录不存在：%s' % root)

    texts = dict(iter_md(root))
    print('包体自检：%s（%d 份 Markdown）' % (root, len(texts)))
    print('=' * 64)

    f_prob, f_fact = check_fields(texts)
    pool = set()
    for text in texts.values():
        for m in ENTRY_RE.finditer(text):
            pool.add('%s-%s' % (m.group(1), m.group(2)))
    r_prob, r_fact = check_refs(texts, pool)
    l_prob, l_fact = check_links(root, texts)
    i_prob, i_fact = check_index(root)

    h_prob, h_fact = check_hygiene(root)
    t_prob, t_fact = check_tool_refs(root)

    groups = [('一、条目字段完整', f_prob, f_fact),
              ('二、引用闭合', r_prob, r_fact),
              ('三、相对链接', l_prob, l_fact),
              ('四、清单与磁盘', i_prob, i_fact),
              ('五、交付卫生（无缓存/临时文件）', h_prob, h_fact),
              ('六、工具引用闭合', t_prob, t_fact)]
    bad = 0
    for name, probs, fact in groups:
        tag = 'PASS' if not probs else 'FAIL'
        print('[%s] %s  %s' % (tag, name,
                              ' · '.join('%s=%s' % (k, v) for k, v in fact.items())))
        for x in probs[:10]:
            print('       - %s' % x)
        if len(probs) > 10:
            print('       - … 共 %d 条' % len(probs))
        bad += len(probs)
    print('=' * 64)
    print('问题合计 %d 条' % bad)

    if args.json_out:
        with io.open(args.json_out, 'w', encoding='utf-8', newline='\n') as fh:
            fh.write(json.dumps(dict(
                package=root,
                fields=dict(problems=f_prob, facts=f_fact),
                refs=dict(problems=r_prob, facts=r_fact),
                links=dict(problems=l_prob, facts=l_fact),
                index=dict(problems=i_prob, facts=i_fact),
                tools=dict(problems=t_prob, facts=t_fact),
                total=bad), ensure_ascii=False, indent=2) + '\n')
    sys.exit(1 if bad else 0)


if __name__ == '__main__':
    main()
