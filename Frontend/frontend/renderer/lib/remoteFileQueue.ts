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

export function queueRemoteFile(load: () => Promise<Blob>, request: RemoteFileRequest): Promise<Blob> {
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
          resolve(await load());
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
