/** The app's bridge to its main process (main/preload.ts); null where there is none: a test, a plain page. */
export const ipcOf = (): any => (typeof window !== 'undefined' ? (window as any).ipc : null);
