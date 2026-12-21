export type RemoteFileRequest = {
  signal: AbortSignal;
  priority: () => number | undefined;
  canStart: () => boolean;
  onStart: () => void;
};

type Job = {
  request: RemoteFileRequest;
  start: () => Promise<void>;
  cancel: () => void;
};

export const REMOTE_FILE_HIDDEN = Symbol("remote file left the screen");
const STREAM_IDLE_MS = 45_000;

const waiting: Job[] = [];
let running = false;
let clickOrder = 0;

export function remoteFileClickOrder() {
  return ++clickOrder;
}

function takeNext(): Job | undefined {
  let next = 0;
  let firstClick = Infinity;
  waiting.forEach(({ request }, index) => {
    const priority = request.priority();
    if (priority !== undefined && priority < firstClick) {
      next = index;
      firstClick = priority;
    }
  });
  return waiting.splice(next, 1)[0];
}

async function drain() {
  if (running) return;
  running = true;
  try {
    let job: Job | undefined;
    while ((job = takeNext())) {
      if (job.request.canStart()) await job.start();
      else job.cancel();
    }
  } finally {
    running = false;
  }
}

type LoadStream = (signal: AbortSignal, receivedBytes: () => void) => Promise<Blob>;

async function loadWithIdleLimit(load: LoadStream, signal: AbortSignal): Promise<Blob> {
  const controller = new AbortController();
  const abort = () => controller.abort(signal.reason);
  let idle: ReturnType<typeof setTimeout>;
  const receivedBytes = () => {
    if (controller.signal.aborted) return;
    clearTimeout(idle);
    idle = setTimeout(() => controller.abort(new Error("Remote file stream stalled")), STREAM_IDLE_MS);
  };

  // Release the turn even if fetch is still waiting for the stream-open reply.
  // Its signal also closes the desktop stream as soon as that reply arrives.
  const stopped = new Promise<never>((_, reject) => {
    controller.signal.addEventListener("abort", () => reject(controller.signal.reason), { once: true });
  });
  signal.addEventListener("abort", abort, { once: true });
  receivedBytes();
  try {
    return await Promise.race([stopped, load(controller.signal, receivedBytes)]);
  } finally {
    clearTimeout(idle);
    signal.removeEventListener("abort", abort);
  }
}

export function queueRemoteFile(load: LoadStream, request: RemoteFileRequest): Promise<Blob> {
  return new Promise((resolve, reject) => {
    const { signal } = request;
    signal.throwIfAborted();
    const stopListening = () => signal.removeEventListener("abort", cancel);
    const cancel = () => {
      const index = waiting.indexOf(job);
      if (index >= 0) waiting.splice(index, 1);
      stopListening();
      reject(signal.reason ?? REMOTE_FILE_HIDDEN);
    };
    const job: Job = {
      request,
      cancel,
      start: async () => {
        stopListening();
        try {
          signal.throwIfAborted();
          request.onStart();
          signal.throwIfAborted();
          resolve(await loadWithIdleLimit(load, signal));
        } catch (error) {
          reject(error);
        }
      },
    };
    signal.addEventListener("abort", cancel, { once: true });
    waiting.push(job);
    void drain();
  });
}
