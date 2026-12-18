import { describe, expect, it } from 'vitest';
import { errorText } from '../src/dom';
import consoleCap from '../../src-tauri/capabilities/console.json';

describe('errorText', () => {
  it('shows the message Tauri rejects with', () => {
    expect(errorText("That isn't a valid value for alerts_on")).toBe("That isn't a valid value for alerts_on");
    expect(errorText(new Error('Boom'))).toBe('Boom');
    expect(errorText(undefined)).toBe('That did not work.');
  });
});

describe('console window permissions', () => {
  it('may save tile settings from its Settings tab', () => {
    expect(consoleCap.permissions).toContain('allow-set-tile-setting');
  });
});
