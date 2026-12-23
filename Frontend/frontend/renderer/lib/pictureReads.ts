/**
 * Every picture the chat shows comes through one queue for the whole window. The main process serves two
 * binary reads at once and answers the others `busy` (MODEL_READ_MAX_IN_FLIGHT, main/helpers/file-security.ts);
 * a card asks for up to nine. One read at a time here leaves the second place to the preview panel.
 */
interface Read { path: string; workspacePath: string; first: boolean; wanted: () => boolean; done: (bytes: BlobPart | null) => void }

const waiting: Read[] = [];
let working = false;

/** Somebody else holds both places: asked again after these waits, about six seconds in all. */
const BUSY_WAITS_MS = [40, 80, 160, 320, 640, 1000, 1000, 1000, 2000];

/** An answer that never comes must not hold up every other picture. */
const ANSWER_MS = 8000;

async function ask(path: string, workspacePath: string) {
  let timer: ReturnType<typeof setTimeout>;
  const late = new Promise<null>(resolve => { timer = setTimeout(() => resolve(null), ANSWER_MS); });
  try { return await Promise.race([(window as any).ipc?.invoke?.('read-image-file', path, workspacePath), late]); }
  finally { clearTimeout(timer!); }
}

async function read({ path, workspacePath, wanted }: Read): Promise<BlobPart | null> {
  for (let tries = 0; ; tries++) {
    if (!wanted()) return null;
    const answer = await ask(path, workspacePath);
    if (answer?.data) return answer.data;
    if (answer?.error !== 'busy' || tries >= BUSY_WAITS_MS.length) return null;
    await new Promise(resolve => setTimeout(resolve, BUSY_WAITS_MS[tries]));
  }
}

async function work() {
  working = true;
  try {
    while (waiting.length) {
      const next = waiting.splice(Math.max(0, waiting.findIndex(r => r.first)), 1)[0];
      let bytes: BlobPart | null = null;
      try { bytes = await read(next); } catch { /* the same as no picture */ }
      next.done(bytes);
    }
  } finally { working = false; }
}

/** The bytes, or null when there is no picture to show. `first`: a large one, before the small ones that wait. */
export const readPictureFile = (path: string, workspacePath: string, { first = false, wanted = () => true }: { first?: boolean; wanted?: () => boolean } = {}) =>
  new Promise<BlobPart | null>(done => {
    waiting.push({ path, workspacePath, first, wanted, done });
    if (!working) void work();
  });
