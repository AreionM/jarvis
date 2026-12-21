import { boot } from './boot';
import { startTile } from './tile';
// The tile never scrolls: a focus or scrollIntoView could otherwise push a fixed-height form's top out of the window.
window.addEventListener('scroll', () => { if (window.scrollX || window.scrollY) window.scrollTo(0, 0); });
void boot();
void startTile(document.getElementById('root')!);
