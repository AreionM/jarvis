import { describe, expect, it } from 'vitest';
import { addRow, applyReply, fromHistory, mergeOlder, nearEnd, oldestTs, windowRange, ROW_H, MAX_ROWS, routeLabel, type Row } from '../src/log';

const row = (ts: string, said = 's'): Row => ({ key: `${ts}|${said}`, ts, said, did: 'd', route: '', tool: '', ok: true, seconds: null, quiet: false, replied: false });

describe('log rows', () => {
  it('keeps newest first and replaces duplicates', () => {
    let rows: Row[] = [];
    rows = addRow(rows, row('2026-12-18T10:00:00Z', 'a'));
    rows = addRow(rows, row('2026-12-18T11:00:00Z', 'b'));
    rows = addRow(rows, row('2026-12-18T10:30:00Z', 'c'));
    expect(rows.map((r) => r.said)).toEqual(['b', 'c', 'a']);
    rows = addRow(rows, { ...row('2026-12-18T11:00:00Z', 'b'), did: 'changed' });
    expect(rows).toHaveLength(3);
    expect(rows[0].did).toBe('changed');
  });
  it('caps the list', () => {
    let rows: Row[] = [];
    for (let i = 0; i < MAX_ROWS + 20; i++) rows = addRow(rows, row(new Date(2026, 0, 1, 0, 0, 0, i).toISOString(), 'x' + i));
    expect(rows).toHaveLength(MAX_ROWS);
    expect(rows[0].said).toBe('x' + (MAX_ROWS + 19));
  });
  it('mergeOlder skips rows that are already there', () => {
    const rows = [row('2026-12-18T11:00:00.000Z', 'b')];
    const out = mergeOlder(rows, [
      { ts: '2026-12-18T11:00:00.000Z', text: 'b' },
      { ts: '2026-12-18T10:00:00.000Z', text: 'a', reply: 'Done', spoken: false },
    ]);
    expect(out.map((r) => r.said)).toEqual(['b', 'a']);
    expect(out[1].quiet).toBe(true);
    expect(oldestTs(out)).toBe('2026-12-18T10:00:00.000Z');
  });
  it('history rows prefer the reply text', () => {
    expect(fromHistory({ ts: 't', text: 'x', result: 'r', reply: 'spoken words', spoken: true }).did).toBe('spoken words');
    expect(fromHistory({ ts: 't', text: 'x', ok: false }).ok).toBe(false);
  });
  it('a reply with no recent command becomes its own row', () => {
    const rows = applyReply([row('2026-12-18T10:00:00.000Z')], { type: 'event', kind: 'reply', text: 'hello', spoken: true, ts: '2026-12-18T12:00:00.000Z' }, 'x');
    expect(rows).toHaveLength(2);
    expect(rows[0].did).toBe('hello');
  });
  it('labels routes', () => {
    expect(routeLabel('claude', 5.1)).toBe('Claude · 5.1 s');
    expect(routeLabel('', null)).toBe('');
  });
});

describe('windowing', () => {
  it('builds only the visible slice plus overscan', () => {
    const r = windowRange(0, 340, 1000);
    expect(r.start).toBe(0);
    expect(r.end).toBeLessThan(20);
    const m = windowRange(500 * ROW_H, 340, 1000);
    expect(m.start).toBeGreaterThan(490);
    expect(m.end - m.start).toBeLessThan(20);
    expect(m.offset).toBe(m.start * ROW_H);
  });
  it('clamps at the end and handles empty', () => {
    expect(windowRange(0, 340, 0)).toEqual({ start: 0, end: 0, offset: 0 });
    expect(windowRange(10 * ROW_H, 340, 12).end).toBe(12);
    expect(windowRange(-50, 340, 5).start).toBe(0);
  });
  it('asks for older rows near the end only', () => {
    expect(nearEnd(0, 340, 100)).toBe(false);
    expect(nearEnd(100 * ROW_H - 340, 340, 100)).toBe(true);
    expect(nearEnd(0, 340, 8)).toBe(true); // short list: already at the end
  });
});
