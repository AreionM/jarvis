// @vitest-environment jsdom
import { beforeEach, describe, expect, it } from 'vitest';
import { closeMenu, openMenu } from '../src/menu';
import { Store } from '../src/store';

// The right-click menu must always go away: after any choice, Escape, a click elsewhere (even after a
// click inside it), losing focus, and a layout change from any source. It must never stack two.
function fakeApp() {
  const store = new Store();
  return { store, bridge: { mock: true } } as never;
}
const menus = () => document.querySelectorAll('.menu').length;
const open = async (app: ReturnType<typeof fakeApp>) => {
  await openMenu(10, 10, app, false, async () => {});
  await new Promise((r) => setTimeout(r, 0));
};

describe('right-click menu lifecycle', () => {
  beforeEach(() => { closeMenu(); document.body.replaceChildren(); });

  it('closes on Escape', async () => {
    await open(fakeApp());
    expect(menus()).toBe(1);
    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }));
    expect(menus()).toBe(0);
  });

  it('closes on a click outside, even after a click inside it', async () => {
    await open(fakeApp());
    (document.querySelector('.menu [aria-haspopup]') as HTMLElement).dispatchEvent(new MouseEvent('mousedown', { bubbles: true }));
    expect(menus()).toBe(1);
    document.body.dispatchEvent(new MouseEvent('mousedown', { bubbles: true }));
    expect(menus()).toBe(0);
  });

  it('closes when the window loses focus or is resized', async () => {
    const app = fakeApp();
    await open(app);
    window.dispatchEvent(new Event('blur'));
    expect(menus()).toBe(0);
    await open(app);
    window.dispatchEvent(new Event('resize'));
    expect(menus()).toBe(0);
  });

  it('closes when the layout changes from anywhere', async () => {
    const app = fakeApp() as unknown as { store: Store };
    await open(app as never);
    app.store.dispatch({ t: 'layout', ev: { layout: 'pill', paused: false } });
    app.store.flush();
    expect(menus()).toBe(0);
  });

  it('closes after choosing an item and never stacks two menus', async () => {
    const app = fakeApp();
    await open(app);
    await open(app);
    expect(menus()).toBe(1);
    (document.querySelector('.menu .sub button') as HTMLElement).click();
    expect(menus()).toBe(0);
  });

  it('leaves no listeners behind', async () => {
    const app = fakeApp();
    const added: string[] = [];
    const removed: string[] = [];
    const a = window.addEventListener.bind(window);
    const r = window.removeEventListener.bind(window);
    window.addEventListener = ((t: string, ...x: unknown[]) => { added.push(t); return (a as (...y: unknown[]) => void)(t, ...x); }) as never;
    window.removeEventListener = ((t: string, ...x: unknown[]) => { removed.push(t); return (r as (...y: unknown[]) => void)(t, ...x); }) as never;
    for (let i = 0; i < 5; i++) { await open(app); closeMenu(); }
    window.addEventListener = a as never;
    window.removeEventListener = r as never;
    expect(removed.filter((t) => t === 'blur').length).toBe(added.filter((t) => t === 'blur').length);
  });
});
