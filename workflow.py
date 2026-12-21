"""Project workflow: keep the source timeline intact; select by stable rally ID."""

import re
from bisect import bisect_right


def prepare(info, *, new=False, has_pose=False):
    # Old projects already contain edit handles and may have hand-scored short rallies.
    # Never trim them or silently deselect them when opening an existing recording.
    if 'workflow' in info:
        return info
    rows = info['rallies']
    for i, r in enumerate(rows):
        r.update(uid=f'r{i + 1}', selected=not new or round(r['end'] - r['start'], 6) >= 10,
                 edited=False, reviewed=not new)
    coverage = {}
    if not new:
        for kind in ['tracknet' if info.get('tracking') else 'opencv', 'pose' if has_pose else None]:
            if kind:
                coverage[kind] = {r['uid']: [r['start'], r['end']] for r in rows}
    info['workflow'] = dict(step=2 if new else 5, padding=1 if new else 0,
                            confirmed=not new, scoring=not new, coverage=coverage,
                            names=['', '', '', ''], focus=None, revision=0)
    return info


def chosen(info):
    return [r for r in info['rallies'] if r['selected']]


def active(info):
    rows = chosen(info)
    if not rows:
        raise ValueError('请先勾选至少一个回合')
    return {**info, 'rallies': rows}


def clips(info, rows):
    """Playback handles are independent from the rally lengths used by statistics."""
    pad = info['workflow']['padding']
    for i, r in enumerate(rows):
        start = max(0, r['start'] - pad)
        end = min(info['duration'], r['end'] + pad)
        # Split a short rest between neighbours instead of replaying it twice.
        if i:
            start = max(start, (rows[i - 1]['end'] + r['start']) / 2)
        if i + 1 < len(rows):
            end = min(end, (r['end'] + rows[i + 1]['start']) / 2)
        yield start, end


def validate_rows(info, rows):
    if not isinstance(rows, list) or not 0 < len(rows) <= 5000:
        raise ValueError('至少保留一个回合')
    last, seen = 0, set()
    for r in rows:
        uid = r['uid']
        if not re.fullmatch(r'[\w-]{1,64}', uid, re.ASCII) or uid in seen:
            raise ValueError('回合编号无效或重复')
        seen.add(uid)
        if type(r['selected']) is not bool or not (
            last <= r['start'] < r['end'] <= info['duration'] + 0.001
            and r['end'] - r['start'] >= 0.099999
        ):
            raise ValueError('回合不能重叠，且长度须至少 0.1 秒')
        last = r['end']
        if r['winner'] not in ('A', 'B', '-', '?', ''):
            raise ValueError('无效得分方')
        if r['land'] and (len(r['land']) != 3 or not r['start'] <= r['land'][0] / info['fps'] <= last):
            raise ValueError('落点时间超出回合')
        if 'identity' in r:
            check_identity(r['identity'], info['doubles'])


def check_identity(order, doubles):
    n = 4 if doubles else 2
    if (not isinstance(order, list) or not all(type(i) is int for i in order)
            or sorted(order) != list(range(n)) or any((p ^ order[0] ^ i) % 2 for i, p in enumerate(order))):
        raise ValueError('球员身份需与场上人数和双方对应')


def select(info, patch):
    wf = info['workflow']
    if patch['revision'] != wf['revision']:
        raise ValueError('回合记录已更新，请刷新后重试')
    rows = patch['rallies']
    validate_rows(info, rows)
    wf.update(revision=wf['revision'] + 1, confirmed=False, step=2)
    if not all(r['selected'] for r in rows):
        wf['scoring'] = False
    info['rallies'] = rows


def configure(info, patch):
    wf = info['workflow']
    step = patch.get('step', wf['step'])
    if type(step) is not int or not 1 <= step <= 5:
        raise ValueError('步骤无效')
    if patch.get('confirm'):
        if patch.get('revision') != wf['revision']:
            raise ValueError('所选回合已变化，请刷新后重新确认')
        for r in active(info)['rallies']:
            r['reviewed'] = True
        wf['confirmed'] = True
    if step >= 3 and not wf['confirmed']:
        raise ValueError('请先确认需要分析的回合')
    if 'scoring' in patch:
        if patch['scoring'] and len(chosen(info)) != len(info['rallies']):
            raise ValueError('完整比赛计分需选中全部回合')
        wf['scoring'] = bool(patch['scoring'])
    if 'names' in patch:
        names, focus = patch['names'], patch.get('focus')
        if (not isinstance(names, list) or len(names) != 4 or
                not all(isinstance(s, str) and len(s) <= 16 for s in names)):
            raise ValueError('姓名最多 16 字')
        if focus is not None and (type(focus) is not int or not 0 <= focus < (4 if info['doubles'] else 2)):
            raise ValueError('请选择场上球员')
        wf.update(names=names, focus=focus)
    if 'order' in patch:
        order = patch['order']
        check_identity(order, info['doubles'])
        first = next((i for i, r in enumerate(info['rallies']) if r['uid'] == patch['uid']), None)
        if first is None:
            raise ValueError('回合不存在')
        for r in info['rallies'][first:None if patch.get('following') else first + 1]:
            r['identity'] = order
    wf['step'] = step


def merge_pose(info, previous, result):
    """Never erase other rallies when reprocessing one clip from a legacy match."""
    if not previous or any(previous.get(k) != result.get(k) for k in ('corners', 'camera', 'doubles')):
        return result
    if len(previous['tracks']) != len(result['tracks']):
        return result
    refreshed = set(result['selected'])
    keep = [r for r in info['rallies'] if r['uid'] not in refreshed]
    if not keep:
        return result
    starts = [round(r['start'] * info['fps']) for r in keep]
    ends = [round(r['end'] * info['fps']) for r in keep]

    def combine(old, new):
        by_frame = {r[0]: r for r in new}
        for row in old:
            i = bisect_right(starts, row[0]) - 1
            if i >= 0 and row[0] < ends[i]:
                by_frame[row[0]] = row
        return [by_frame[k] for k in sorted(by_frame)]

    result['tracks'] = [combine(a, b) for a, b in zip(previous['tracks'], result['tracks'])]
    for field in ('events', 'rig'):
        result[field] = combine(previous.get(field, []), result.get(field, []))
    return result


def identify(info, pose):
    """Apply manual slot→player mappings only to the read view, never to cached detections."""
    rows = info['rallies']
    if not pose or pose.get('doubles', False) != info['doubles'] or not any('identity' in r for r in rows):
        return pose
    starts = [round(r['start'] * info['fps']) for r in rows]
    tracks = [[] for _ in pose['tracks']]

    def player(frame, slot):
        i = max(0, bisect_right(starts, frame) - 1)
        return rows[i]['identity'][slot] if 'identity' in rows[i] else slot

    for slot, track in enumerate(pose['tracks']):
        for row in track:
            tracks[player(row[0], slot)].append(row)
    for track in tracks:
        track.sort(key=lambda row: row[0])
    events = [[f, player(f, slot), *rest] for f, slot, *rest in pose.get('events', [])]
    return {**pose, 'tracks': tracks, 'events': events}
