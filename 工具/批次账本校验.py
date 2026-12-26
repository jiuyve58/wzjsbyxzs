#!/usr/bin/env python3
"""校验批次账本 JSON（batch-ledger/v1）。Markdown 只作展示，JSON 是合并事实源。"""
import argparse
import hashlib
import json
import os
import sys

REQUIRED_ENTRY = ('name', 'sources', 'quote', 'evidence_type', 'tag',
                  'exclusivity', 'description', 'confidence')
REQUIRED_BATCH = ('schema_version', 'work_id', 'batch_id', 'chapter_range',
                  'chapter_states', 'entries')


_RENDERER = None


def renderer():
    """按路径加载同目录的 批次账本渲染.py（不靠 import 名，中文模块名不可 import）。"""
    global _RENDERER
    if _RENDERER is None:
        import importlib.util
        p = os.path.join(os.path.dirname(os.path.abspath(__file__)), '批次账本渲染.py')
        spec = importlib.util.spec_from_file_location('_ledger_render', p)
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        _RENDERER = m
    return _RENDERER


def fail(errors):
    for x in errors:
        print('❌ ' + x, file=sys.stderr)
    return 2


def canonical_entry(entry):
    return json.dumps({k: entry.get(k, '') for k in REQUIRED_ENTRY},
                      ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def validate(doc, path):
    errors = []
    if doc.get('schema_version') != 'batch-ledger/v1':
        errors.append('%s：schema_version 必须为 batch-ledger/v1' % path)
    for key in REQUIRED_BATCH:
        if key not in doc:
            errors.append('%s：缺少顶层字段 %s' % (path, key))
    if not isinstance(doc.get('chapter_range'), list) or not doc.get('chapter_range'):
        errors.append('%s：chapter_range 必须是非空章节数组' % path)
    if not isinstance(doc.get('chapter_states'), list):
        errors.append('%s：chapter_states 必须是数组' % path)
    else:
        stated = {str(x.get('canonical_chapter')) for x in doc['chapter_states']
                  if isinstance(x, dict) and x.get('canonical_chapter') is not None}
        expected = {str(x) for x in doc.get('chapter_range', [])}
        if expected and stated != expected:
            errors.append('%s：chapter_states 与 chapter_range 不一致（覆盖证据不可用）' % path)
    if not isinstance(doc.get('entries'), list):
        errors.append('%s：entries 必须是数组' % path)
        return errors
    for i, entry in enumerate(doc['entries'], 1):
        if not isinstance(entry, dict):
            errors.append('%s：第 %d 条不是对象' % (path, i)); continue
        miss = [k for k in REQUIRED_ENTRY if not str(entry.get(k, '')).strip()]
        if miss:
            errors.append('%s：第 %d 条缺字段 %s' % (path, i, '、'.join(miss)))
        quote_len = len(''.join(ch for ch in str(entry.get('quote', '')) if '\u4e00' <= ch <= '\u9fff'))
        # 2026-10-27 修：原写法 `if quote_len and not 8 <= quote_len <= 40` 在
        # quote_len == 0 时短路跳过——**引证里一个汉字都没有的情况恒被放行**。
        # 这是最该拦的一类（实测《遮天》批次-01 有一条引证是「※※※」，纯分隔符，
        # 去标点后 0 汉字，校验器报「校验通过」）。规范对下限的理由是「3～7 字在
        # 几百万字里靠巧合即可命中，证据价值为零」，3 字都不算证据，0 字更不算。
        # 改为：非空引证一律校验区间，0 汉字即失败。
        if str(entry.get('quote', '')).strip() and not 8 <= quote_len <= 40:
            errors.append('%s：第 %d 条引证 %d 汉字，不在 8–40 范围' % (path, i, quote_len))
        elif not str(entry.get('quote', '')).strip():
            errors.append('%s：第 %d 条引证为空' % (path, i))
        actual = hashlib.sha256(canonical_entry(entry).encode('utf-8')).hexdigest()
        if entry.get('entry_hash') and entry['entry_hash'] != actual:
            errors.append('%s：第 %d 条 entry_hash 不匹配' % (path, i))
    return errors


def main():
    ap = argparse.ArgumentParser(description='校验 batch-ledger/v1 固定批次账本')
    ap.add_argument('paths', nargs='+', help='批次 JSON 文件或目录')
    ap.add_argument('--write-hash', action='store_true', help='补写缺失 entry_hash（原子写回）')
    ap.add_argument('--render', action='store_true',
                    help='按 JSON 重写同名 .md 镜像（镜像由脚本生成，不要手写）')
    ap.add_argument('--skip-md', action='store_true',
                    help='不检查 Markdown 镜像（默认检查：有 .md 就比对条目名/引证/标签）')
    args = ap.parse_args()
    paths = []
    for raw in args.paths:
        if os.path.isdir(raw):
            paths += [os.path.join(raw, x) for x in os.listdir(raw) if x.endswith('.json')]
        else:
            paths.append(raw)
    errors = []
    for path in sorted(paths):
        try:
            with open(path, encoding='utf-8') as fh: doc = json.load(fh)
        except Exception as exc:
            errors.append('%s：无法读取 JSON：%s' % (path, exc)); continue
        if args.write_hash and isinstance(doc.get('entries'), list):
            for entry in doc['entries']:
                if isinstance(entry, dict):
                    entry['entry_hash'] = hashlib.sha256(canonical_entry(entry).encode('utf-8')).hexdigest()
            tmp = path + '.tmp'
            with open(tmp, 'w', encoding='utf-8', newline='\n') as fh:
                json.dump(doc, fh, ensure_ascii=False, indent=2); fh.write('\n')
            os.replace(tmp, path)
        errors += validate(doc, path)
        # 2026-10-24：JSON 是事实源、MD 是人类镜像。此前两件都靠 Agent 手写，
        # MD 漂了没人知道（校验器只读 JSON）。现在默认比对，并可用 --render 一键重生成。
        if not args.skip_md:
            R = renderer()
            md_path = os.path.splitext(path)[0] + '.md'
            if args.render:
                with open(md_path, 'w', encoding='utf-8', newline='\n') as fh:
                    fh.write(R.render(doc))
            if os.path.isfile(md_path):
                try:
                    with open(md_path, encoding='utf-8') as fh:
                        errors += R.compare(doc, fh.read(), md_path)
                except Exception as exc:
                    errors.append('%s：读不出 Markdown 镜像（%s）' % (md_path, exc))
            elif not args.render:
                errors.append('%s：没有 Markdown 镜像——跑 '
                              '`python 工具/批次账本渲染.py %s` 或本工具加 --render'
                              % (md_path, os.path.dirname(path) or '.'))
    if errors:
        raise SystemExit(fail(errors))
    print('通过：%d 个批次账本均符合 batch-ledger/v1%s。'
          % (len(paths), '' if args.skip_md else '，且镜像与 JSON 一致'))


if __name__ == '__main__':
    main()
