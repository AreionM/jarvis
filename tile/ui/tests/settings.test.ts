import { describe, expect, it } from 'vitest';
import { validate, hotkeyFromKeys, hotkeyLabel, parseHotkey, bySection, choiceValues } from '../src/settings';
import type { SettingItem } from '../src/types';

const item = (over: Partial<SettingItem>): SettingItem => ({ key: 'k', section: 's', label: 'l', help: 'h', type: 'text', ...over });

describe('validate', () => {
  it('ints', () => {
    const i = item({ type: 'int', min: 1, max: 8 });
    expect(validate(i, '4')).toEqual({ ok: true, value: 4 });
    expect(validate(i, '0')).toMatchObject({ ok: false, error: 'Must be 1 or more.' });
    expect(validate(i, '9')).toMatchObject({ ok: false });
    expect(validate(i, '2.5')).toMatchObject({ ok: false, error: 'Use a whole number.' });
    expect(validate(i, 'abc')).toMatchObject({ ok: false });
    expect(validate(i, '')).toMatchObject({ ok: false });
  });
  it('floats accept a comma', () => {
    expect(validate(item({ type: 'float', min: 0, max: 1 }), '0,35')).toEqual({ ok: true, value: 0.35 });
    expect(validate(item({ type: 'float', min: 0, max: 1 }), '1.5')).toMatchObject({ ok: false });
  });
  it('choices must be on the list', () => {
    const i = item({ type: 'choice', choices: ['a', { value: 'b', label: 'B' }] });
    expect(validate(i, 'b')).toEqual({ ok: true, value: 'b' });
    expect(validate(i, 'zzz')).toMatchObject({ ok: false });
    expect(choiceValues(i)).toEqual([{ value: 'a', label: 'a' }, { value: 'b', label: 'B' }]);
  });
  it('lists trim, drop blanks and refuse duplicates', () => {
    const i = item({ type: 'list' });
    expect(validate(i, ' a \n\n b ')).toEqual({ ok: true, value: ['a', 'b'] });
    expect(validate(i, ['x', 'X'])).toMatchObject({ ok: false });
  });
  it('maps need both sides and unique names', () => {
    const i = item({ type: 'map' });
    expect(validate(i, [['hell divers', 'HELLDIVERS 2'], ['', '']])).toEqual({ ok: true, value: { 'hell divers': 'HELLDIVERS 2' } });
    expect(validate(i, [['', 'x']])).toMatchObject({ ok: false });
    expect(validate(i, [['a', '']])).toMatchObject({ ok: false });
    expect(validate(i, [['a', '1'], ['A', '2']])).toMatchObject({ ok: false });
  });
  it('hotkeys need a modifier', () => {
    const i = item({ type: 'hotkey' });
    expect(validate(i, '<ctrl>+<alt>+m')).toEqual({ ok: true, value: '<ctrl>+<alt>+m' });
    expect(validate(i, 'm')).toMatchObject({ ok: false });
    expect(validate(i, '')).toEqual({ ok: true, value: '' }); // off
  });
  it('bools and text', () => {
    expect(validate(item({ type: 'bool' }), 0)).toEqual({ ok: true, value: false });
    expect(validate(item({ type: 'text' }), '  hi ')).toEqual({ ok: true, value: 'hi' });
    expect(validate(item({ type: 'text' }), 'x'.repeat(501))).toMatchObject({ ok: false });
  });
});

describe('hotkeys', () => {
  it('captures and shows keys', () => {
    expect(hotkeyFromKeys({ ctrlKey: true, altKey: true, shiftKey: false, metaKey: false, key: 'J' })).toBe('<ctrl>+<alt>+j');
    expect(hotkeyFromKeys({ ctrlKey: true, altKey: false, shiftKey: false, metaKey: false, key: 'F5' })).toBe('<ctrl>+<f5>');
    expect(hotkeyFromKeys({ ctrlKey: true, altKey: false, shiftKey: false, metaKey: false, key: 'Control' })).toBeNull();
    expect(hotkeyLabel('<ctrl>+<alt>+m')).toBe('Ctrl + Alt + M');
    expect(parseHotkey('<ctrl>+<alt>+m')).toEqual({ mods: ['ctrl', 'alt'], key: 'm' });
  });
});

it('groups by section in schema order', () => {
  const g = bySection([item({ section: 'A', key: '1' }), item({ section: 'B', key: '2' }), item({ section: 'A', key: '3' })]);
  expect(g.map((x) => [x.section, x.items.length])).toEqual([['A', 2], ['B', 1]]);
});

import { byGroup, fold, highlightParts, isDefault, matchScore, screenChoices, shownValue, terms } from '../src/settings';

describe('search', () => {
  const it2 = item({ key: 'record.end_silence_s', section: 'When you talk', group: 'Listening', label: 'Pause that ends a command', help: 'How long you must be quiet.', keywords: ['cut', 'silence'] });
  it('folds case, accents and punctuation', () => {
    expect(fold('Wake-Word  Café!')).toBe('wake word cafe');
    expect(terms('Turn the music down')).toEqual(['turn', 'music', 'down']);
    expect(terms('the')).toEqual(['the']);
  });
  it('needs every word somewhere and ranks the label first', () => {
    expect(matchScore(it2, ['pause'])).toBe(10);
    expect(matchScore(it2, ['silence'])).toBe(6);
    expect(matchScore(it2, ['listening'])).toBe(5);
    expect(matchScore(it2, ['quiet'])).toBe(3);
    expect(matchScore(it2, ['end', 'silence'])).toBeGreaterThan(0);
    expect(matchScore(it2, ['pause', 'banana'])).toBe(0);
    expect(matchScore(it2, ['s'])).toBeGreaterThan(0);
    expect(matchScore(it2, [])).toBe(0);
  });
  it('highlights word starts only', () => {
    expect(highlightParts('Microphone and mic', ['mic'])).toEqual([{ text: 'Mic', hit: true }, { text: 'rophone and ', hit: false }, { text: 'mic', hit: true }]);
    expect(highlightParts('comic', ['mic'])).toEqual([{ text: 'comic', hit: false }]);
    expect(highlightParts('Café', ['cafe'])).toEqual([{ text: 'Café', hit: true }]);
  });
});

describe('defaults and pages', () => {
  it('compares values with the default by kind', () => {
    expect(isDefault(item({ type: 'float', default: 0.5 }), '0.5')).toBe(true);
    expect(isDefault(item({ type: 'float', default: 0.5 }), 0.35)).toBe(false);
    expect(isDefault(item({ type: 'list', default: [] }), null)).toBe(true);
    expect(isDefault(item({ type: 'text', default: '' }), null)).toBe(true);
    expect(isDefault(item({ type: 'map' }), { a: 'b' })).toBe(true); // no default: never "changed"
  });
  it('says values in words', () => {
    expect(shownValue(item({ type: 'bool' }), true)).toBe('On');
    expect(shownValue(item({ type: 'choice', choices: [{ value: 'smart', label: 'Smart' }] }), 'smart')).toBe('Smart');
    expect(shownValue(item({ type: 'hotkey' }), '<ctrl>+<alt>+m')).toBe('Ctrl + Alt + M');
    expect(shownValue(item({ type: 'text' }), '')).toBe('empty');
  });
  it('groups pages in the given order, then the rest', () => {
    const a = item({ key: 'a', group: 'B' }), b = item({ key: 'b', group: 'A' }), c = item({ key: 'c', section: 'Old' });
    expect(byGroup([a, b, c], ['A', 'Missing']).map((g) => g.group)).toEqual(['A', 'B', 'Old']);
  });
  it('lists screens with an automatic choice', () => {
    expect(screenChoices([{ name: 'D1', label: 'Screen 1', primary: true }], true)).toEqual([{ value: '', label: 'Automatic' }, { value: 'D1', label: 'Screen 1 (main)' }]);
  });
});
