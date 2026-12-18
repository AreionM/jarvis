import './style.css';
import { getBridge } from './bridge';

/** Shared start-up: in the browser mock, the dev panel appears in dev builds only. */
export async function boot(): Promise<void> {
  const b = await getBridge();
  if (b.mock && import.meta.env.DEV) {
    const m = await import('./devpanel');
    m.mountDevPanel((b as unknown as { ctl: import('./mock').MockCtl }).ctl);
  }
}
