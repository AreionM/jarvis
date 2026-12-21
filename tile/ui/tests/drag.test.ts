import { describe, expect, it } from 'vitest';
import { edgeFor } from '../src/drag';

describe('edgeFor', () => {
  it('offers top and bottom without a horizontal position', () => {
    expect(edgeFor(5, 0, 1080)).toBe('top');
    expect(edgeFor(1075, 0, 1080)).toBe('bottom');
    expect(edgeFor(500, 0, 1080)).toBeNull();
  });
  it('offers the sides near the left and right edges, top and bottom winning in a corner', () => {
    const side = (x: number) => ({ x, left: 0, width: 1920 });
    expect(edgeFor(500, 0, 1080, 24, side(10))).toBe('left');
    expect(edgeFor(500, 0, 1080, 24, side(1915))).toBe('right');
    expect(edgeFor(500, 0, 1080, 24, side(960))).toBeNull();
    expect(edgeFor(5, 0, 1080, 24, side(10))).toBe('top');
  });
});
