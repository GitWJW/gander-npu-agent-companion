"""Present authoritative task timing and speech-friendly worker messages."""
from __future__ import annotations

import json
import re
import time

TERMINAL = {'completed', 'partial', 'failed', 'cancelled'}


def task_timing(task, runs, *, now_ms=None):
    """Use one server clock and the current generation's native run record.

    Elapsed time is wall time from worker start to worker end (including an
    approval wait), not ASR, browser clock skew or a later speech delivery.
    """
    now = time.time_ns() // 1_000_000 if now_ms is None else now_ms
    candidates = [r for r in runs if r.task_id == task.task_id and r.generation == task.generation]
    run = next((r for r in candidates if r.run_id == getattr(task, 'active_run_id', None)), None)
    if run is None and candidates:
        run = max(candidates, key=lambda r: r.started_at_ms or 0)
    start = run.started_at_ms if run else None
    end = run.ended_at_ms if run else None
    terminal = task.status in TERMINAL
    if start is None and terminal and task.generation == 1:
        start = getattr(task, 'created_at_ms', None)
        end = getattr(task, 'updated_at_ms', None)
    if start is not None and end is None and terminal:
        end = getattr(task, 'updated_at_ms', now)
    return {
        'run_started_at_ms': start,
        'run_ended_at_ms': end,
        'elapsed_ms': max(0, (end if end is not None else now) - start) if start is not None else 0,
        'clock_running': start is not None and end is None and not terminal,
        'timing_as_of_ms': now,
    }


_CODE_FENCE = re.compile(r'(?ms)^\s*(?:```|~~~)[^\n]*\n.*?(?:^\s*(?:```|~~~)[^\n]*$|\Z)')
_LINK = re.compile(r'!?\[([^\]\n]+)\]\([^\)\n]*\)')
_URL = re.compile(r'https?://[^\s<>、，。；]+')
_SEPARATOR = re.compile(r'^\s*:?-{2,}:?\s*$')
_EXTENSIONS = {'md': 'Markdown 文档', 'docx': 'Word 文档', 'doc': 'Word 文档',
               'xlsx': 'Excel 表格', 'xls': 'Excel 表格', 'pptx': '演示文稿',
               'py': 'Python 文件', 'pdf': 'PDF 文档', 'txt': '文本文件', 'csv': 'CSV 文件'}


def _plain_fragment(value):
    value = _LINK.sub(r'\1', value)
    value = _URL.sub('链接（详见任务记录）', value)
    value = re.sub(r'(?<=\d),(?=\d{3}(?:\D|$))', '', value)
    value = re.sub(r'(?i)(\d(?:\.\d+)?)\s*(KiB|KB|MiB|MB|GiB|GB)\b',
                   lambda m: m[1] + {'kib': '千字节', 'kb': '千字节', 'mib': '兆字节',
                                     'mb': '兆字节', 'gib': '吉字节', 'gb': '吉字节'}[m[2].lower()], value)
    value = re.sub(r'\.(' + '|'.join(_EXTENSIONS) + r')\b',
                   lambda m: '（' + _EXTENSIONS[m[1].lower()] + '）', value, flags=re.I)
    value = re.sub(r'(?<=\d)\*(?=\d)', '乘', value)
    value = re.sub(r'\*+|__|`|~~', '', value)
    value = value.replace('|', '，')
    return re.sub(r'\s+', ' ', value).strip(' \t，；')


def _limit(text, limit):
    if len(text) <= limit:
        return text
    # Prefer a sentence/paragraph boundary rather than splitting a number or file name.
    prefix = text[:limit]
    cut = max(prefix.rfind(c) for c in '。！？；\n')
    if cut >= limit // 2:
        prefix = prefix[:cut + 1]
    return prefix.rstrip(' ，；。') + '。详细内容已保存在任务记录中。'


def speech_text(value, limit=420):
    """Flatten Markdown into natural text; no extra inference or raw code narration."""
    text = str(value or '')
    if text.startswith('"') and text.endswith('"'):
        try:
            decoded = json.loads(text)
            if isinstance(decoded, str):
                text = decoded
        except ValueError:
            pass
    text = _CODE_FENCE.sub('\n具体代码请查看任务记录。\n', text)
    lines = text.splitlines()
    paragraphs = []
    headers = None
    for line in lines:
        line = line.strip()
        if not line:
            headers = None
            continue
        if line.startswith('|') and line.count('|') >= 2:
            cells = [cell.strip() for cell in line.strip('|').split('|')]
            if cells and all(_SEPARATOR.fullmatch(c) for c in cells):
                continue
            if headers is None:
                headers = [_plain_fragment(c) for c in cells]
                continue
            def spoken_cell(label, cell):
                # If a separate type column already names the file format,
                # don't repeat that format in the spoken filename.
                if label in {'文件名', '文件名称'} and '类型' in headers:
                    cell = _LINK.sub(r'\1', cell).strip('`* ')
                    cell = re.sub(r'\.(' + '|'.join(_EXTENSIONS) + r')$', '', cell, flags=re.I)
                return f'{label}为{_plain_fragment(cell)}' if label else _plain_fragment(cell)
            row = '，'.join(spoken_cell(label, cell) for label, cell in zip(headers, cells) if cell.strip())
            if row:
                paragraphs.append(row)
            continue
        headers = None
        if re.match(r'^(?:/bin/(?:ba)?sh\b|(?:ba)?sh\s+-[lc]|\$\s+|python\s+-\s*<<)', line):
            paragraphs.append('具体命令请查看任务记录')
            continue
        line = re.sub(r'^(?:#{1,6}\s+|>\s*|[-*+]\s+|\d+[.)、]\s*)', '', line)
        if re.fullmatch(r'[-_=\s]{3,}', line):
            continue
        plain = _plain_fragment(line)
        if plain:
            paragraphs.append(plain)
    result = '。'.join(p.rstrip('。；，') for p in paragraphs if p).strip('。')
    return _limit(result + '。' if result else '', limit)


def permission_speech(message):
    """Keep the requested authority category and purpose; never recite shell code.

    The full prompt remains in the UI and ledger, and this does not decide,
    grant or alter the permission being requested.
    """
    raw = str(message or '')
    action = ('修改工作区文件' if '请求修改工作区文件' in raw else
              '申请额外权限' if '请求额外权限' in raw else '执行一项操作')
    if '请求执行一条命令' in raw:
        action = '执行一条命令'
    reason = raw.rpartition('。原因：')[2] if '。原因：' in raw else ''
    reason = re.sub(r'^(?:是否允许我|是否允许|请允许我|允许我)', '', reason.strip())
    reason = re.sub(r'[。？?\s]*(?:是否允许[？?]?|是否同意[？?]?|可以吗[？?]?)?[。？?\s]*$', '', reason).strip()
    # A reason containing implementation code is not safe or natural to recite;
    # retain it in the visible approval and use the generic request orally.
    if re.search(r'```|/bin/|<<|\b(?:import|exec|python\s+-)\b|[{}]', reason):
        reason = ''
    reason = speech_text(reason, 100).rstrip('。') if reason else ''
    purpose = f'，用途是{reason}' if reason else ''
    return f'后台任务需要{action}{purpose}。详细操作已显示在页面上，请确认是否允许。'


def spoken_delivery(payload, task=None, delivery_id=None):
    """Project native data into a separate voice payload; do not mutate UI data."""
    result = dict(payload)
    content = str(payload.get('content') or '')
    if payload.get('topic') == 'interaction' and (payload.get('interaction') or {}).get('kind') == 'permission':
        result['content'] = permission_speech(content)
    elif payload.get('topic') == 'final':
        raw = str(getattr(task, 'result', '') or getattr(task, 'error', '') or content)
        summary = speech_text(raw) or '具体结果请查看任务记录。'
        # Native worker_delivery already carries the topic, status and task
        # name. Keep only actual result in content; prompting text can be
        # read verbatim by the end-to-end speech model.
        result['content'] = summary
        if delivery_id:
            result['delivery_id'] = delivery_id
    else:
        result['content'] = speech_text(content, 220) or '后台任务有新的消息，请查看任务记录。'
    return result
