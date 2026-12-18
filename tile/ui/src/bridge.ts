// The only file that knows whether we are inside Tauri or in a plain browser with the mock.
export interface Bridge {
  mock: boolean;
  invoke<T = unknown>(cmd: string, args?: Record<string, unknown>): Promise<T>;
  /** Listen to a shell event (`bus`, `link`, `layout`, `notice`). */
  listen(event: string, cb: (payload: any) => void): void;
}

interface TauriGlobal {
  core: { invoke: (cmd: string, args?: Record<string, unknown>) => Promise<unknown> };
  event: { listen: (event: string, cb: (e: { payload: unknown }) => void) => Promise<unknown> };
}

let cached: Promise<Bridge> | null = null;

export function getBridge(): Promise<Bridge> {
  if (!cached) {
    const t = (window as unknown as { __TAURI__?: TauriGlobal }).__TAURI__;
    if (t) {
      cached = Promise.resolve<Bridge>({
        mock: false,
        invoke: (cmd, args) => t.core.invoke(cmd, args) as Promise<never>,
        listen: (event, cb) => { void t.event.listen(event, (e) => cb(e.payload)); },
      });
    } else {
      cached = import('./mock').then((m) => m.createMock());
    }
  }
  return cached;
}

/** A request to Jarvis through the shell; rejects with plain words. */
export async function request<T = unknown>(name: string, args: Record<string, unknown> = {}): Promise<T> {
  const b = await getBridge();
  try {
    return await b.invoke<T>('bus_request', { name, args });
  } catch (e) {
    throw new Error(typeof e === 'string' ? e : e instanceof Error ? e.message : 'Something went wrong');
  }
}

export async function command(cmd: string, args: Record<string, unknown> = {}): Promise<void> {
  const b = await getBridge();
  try { await b.invoke(cmd, args); } catch { /* shell commands are best effort from the UI */ }
}

/** What the volume slider controls. Spotify only is the recommendation; "pc_audio" is the other choice. */
export const VOLUME_TARGET: 'spotify' | 'pc_audio' = 'spotify';
