import { describe, expect, it } from 'vitest';
import { addNotice, dismiss, expire, nextExpiry, FADE_MS, MAX_NOTICES, type Shown } from '../src/notices';
import type { Notice } from '../src/types';

const n = (id: string, over: Partial<Notice> = {}): Notice => ({ id, level: 'done', title: id, ...over });

describe('notice stack', () => {
  it('puts the newest on top', () => {
    let s: Shown[] = [];
    s = addNotice(s, n('a'), 0);
    s = addNotice(s, n('b'), 10);
    expect(s.map((x) => x.id)).toEqual(['b', 'a']);
  });
  it('shows at most three, dropping the oldest ordinary one', () => {
    let s: Shown[] = [];
    for (const id of ['a', 'b', 'c', 'd']) s = addNotice(s, n(id), 0);
    expect(s).toHaveLength(MAX_NOTICES);
    expect(s.map((x) => x.id)).toEqual(['d', 'c', 'b']);
  });
  it('never drops a sticky notice for an ordinary one', () => {
    let s: Shown[] = [];
    s = addNotice(s, n('ask', { level: 'confirm', sticky: true }), 0);
    for (const id of ['a', 'b', 'c', 'd']) s = addNotice(s, n(id), 1);
    expect(s.map((x) => x.id)).toContain('ask');
    expect(s).toHaveLength(3);
  });
  it('drops the oldest sticky one only when all are sticky', () => {
    let s: Shown[] = [];
    for (const id of ['e1', 'e2', 'e3', 'e4']) s = addNotice(s, n(id, { level: 'error', sticky: true }), 0);
    expect(s.map((x) => x.id)).toEqual(['e4', 'e3', 'e2']);
  });
  it('fades ordinary notices after about 6 s, never sticky ones', () => {
    let s: Shown[] = [];
    s = addNotice(s, n('a'), 1000);
    s = addNotice(s, n('ask', { level: 'confirm', sticky: true }), 1000);
    expect(nextExpiry(s)).toBe(1000 + FADE_MS);
    expect(expire(s, 1000 + FADE_MS - 1)).toHaveLength(2);
    expect(expire(s, 1000 + FADE_MS).map((x) => x.id)).toEqual(['ask']);
    expect(nextExpiry(expire(s, 1000 + FADE_MS))).toBeNull();
  });
  it('the same id replaces the old one and restarts the clock', () => {
    let s: Shown[] = [];
    s = addNotice(s, n('a', { title: 'one' }), 0);
    s = addNotice(s, n('b'), 100);
    s = addNotice(s, n('a', { title: 'two' }), 5000);
    expect(s.map((x) => x.title)).toEqual(['two', 'b']);
    expect(s[0].until).toBe(5000 + FADE_MS);
  });
  it('an empty non-sticky notice with a sticky one’s id clears it ("fixed")', () => {
    let s: Shown[] = [];
    s = addNotice(s, n('mic', { level: 'error', sticky: true, title: 'Mic lost' }), 0);
    s = addNotice(s, n('mic', { level: 'error', sticky: false, title: '' }), 5);
    expect(s).toHaveLength(0);
  });
  it('dismiss removes by id (an answered confirm)', () => {
    let s: Shown[] = [];
    s = addNotice(s, n('ask', { level: 'confirm', sticky: true }), 0);
    expect(dismiss(s, 'ask')).toHaveLength(0);
    expect(dismiss(s, 'other')).toHaveLength(1);
  });
});
