import { useEffect, useState } from "react";
import { REMOTE_FILE_HIDDEN, remoteFileClickOrder, type RemoteFileRequest } from "./remoteFileQueue";

export const REMOTE_BASE = "remote://backend";
// Leave room for the envelope of a single remote reply frame.
export const REMOTE_MAX_BYTES = 480000;

export const backendBase = (): Promise<string> =>
  Promise.resolve((window as any).ipc?.invoke?.("get-backend-base-url"))
    .then((base) => (typeof base === "string" ? base.replace(/\/$/, "") : ""))
    .catch(() => "");

function errorCode(error: unknown): string | undefined {
  return (error as { code?: string } | null)?.code;
}

export function fileStatus(error: unknown): number | undefined {
  const err = error as { status?: number; response?: { status?: number } } | null;
  return err?.status ?? err?.response?.status ?? (errorCode(error) === "busy" ? 503 : undefined);
}

export function fileFailure(error: unknown): "notFound" | "failed" {
  const status = fileStatus(error);
  return status === 404 || status === 403 ? "notFound" : "failed";
}

export function isReplyBusy(error: unknown) {
  const status = fileStatus(error);
  return status === 503 || status === 429;
}

function wait(ms: number, signal?: AbortSignal) {
  return new Promise<void>((resolve, reject) => {
    signal?.throwIfAborted();
    const abort = () => {
      clearTimeout(timer);
      reject(signal?.reason);
    };
    const timer = setTimeout(() => {
      signal?.removeEventListener("abort", abort);
      resolve();
    }, ms);
    signal?.addEventListener("abort", abort, { once: true });
  });
}

const RETRY_DELAYS = [1000, 2000, 4000, 8000];

export async function retryMedia<T>(
  request: () => Promise<T>, retry: (error: unknown) => boolean, signal?: AbortSignal,
): Promise<T> {
  for (let attempt = 0; ; attempt += 1) {
    signal?.throwIfAborted();
    try {
      return await request();
    } catch (error) {
      if (!retry(error) || attempt === RETRY_DELAYS.length) throw error;
      await wait(RETRY_DELAYS[attempt], signal);
    }
  }
}

export const isStreamLimit = (error: unknown) => errorCode(error) === "too_many_streams";

export type MediaRequest = RemoteFileRequest & { cancelWhenUnused: () => void };
type LoadBlob = (id: string, request: MediaRequest) => Promise<Blob>;
type Loaded = { url: string; blob: Blob };
type Result = Loaded | { reason: "notFound" | "failed"; status?: number };
type Demand = { priority?: number; canStart?: () => boolean };
type Slot = {
  demands: Set<Demand>;
  controller: AbortController;
  promise: Promise<Result | null>;
  cancelOnRelease: boolean;
  started: boolean;
  loaded?: Loaded;
};

const MAX_COUNT = 64;
const MAX_BYTES = 120 * 1024 * 1024;
const slots = new Map<string, Slot>();
// Ready entries survive Markdown remounts. Touch an entry when a new consumer needs it.
const ready = new Map<string, Slot>();
let readyBytes = 0;

function trimReady() {
  for (const [key, slot] of ready) {
    if (ready.size <= MAX_COUNT && readyBytes <= MAX_BYTES) break;
    if (slot.demands.size > 0 || !slot.loaded) continue;
    URL.revokeObjectURL(slot.loaded.url);
    readyBytes -= slot.loaded.blob.size;
    ready.delete(key);
    slots.delete(key);
  }
}

function touchReady(key: string, slot: Slot) {
  ready.delete(key);
  ready.set(key, slot);
}

function acquire(key: string, id: string, load: LoadBlob, demand: Demand, cancelOnRelease: boolean) {
  let slot = slots.get(key);
  if (!slot) {
    const controller = new AbortController();
    const created: Slot = {
      controller, cancelOnRelease, demands: new Set(), started: false,
      promise: Promise.resolve().then(() => {
        controller.signal.throwIfAborted();
        return load(id, {
          signal: controller.signal,
          cancelWhenUnused: () => {
            created.cancelOnRelease = true;
            cancelUnused(key, created);
          },
          priority: () => {
            let first: number | undefined;
            for (const { priority } of created.demands) {
              if (priority !== undefined && (first === undefined || priority < first)) first = priority;
            }
            return first;
          },
          canStart: () => created.started ||
            Array.from(created.demands).some(({ canStart }) => canStart?.() ?? true),
          onStart: () => { created.started = true; },
        });
      }).then((blob): Loaded | null => {
        if (slots.get(key) !== created) return null;
        const loaded = { url: URL.createObjectURL(blob), blob };
        created.loaded = loaded;
        readyBytes += blob.size;
        touchReady(key, created);
        trimReady();
        return loaded;
      }).catch((error): Result | null => {
        if (slots.get(key) === created) slots.delete(key);
        if (controller.signal.aborted || error === REMOTE_FILE_HIDDEN) return null;
        return { reason: fileFailure(error), status: fileStatus(error) };
      }),
    };
    slots.set(key, created);
    slot = created;
  }
  slot.demands.add(demand);
  if (slot.loaded) touchReady(key, slot);
  return slot;
}

function cancelUnused(key: string, slot: Slot) {
  if (slot.cancelOnRelease && !slot.loaded && slot.demands.size === 0 && slots.get(key) === slot) {
    slots.delete(key);
    slot.controller.abort();
  }
}

function release(key: string, slot: Slot, demand: Demand) {
  if (!slot.demands.delete(demand)) return;
  cancelUnused(key, slot);
  trimReady();
}

export async function getMediaBlob(id: string, load: LoadBlob, remote = false, signal?: AbortSignal): Promise<Blob> {
  signal?.throwIfAborted();
  const demand = { priority: remote ? remoteFileClickOrder() : undefined };
  const slot = acquire(id, id, load, demand, remote);
  const leave = () => release(id, slot, demand);
  signal?.addEventListener("abort", leave, { once: true });
  try {
    const result = await slot.promise;
    signal?.throwIfAborted();
    if (result === null) throw new DOMException("File load cancelled", "AbortError");
    if ("blob" in result) return result.blob;
    throw { status: result.status };
  } finally {
    signal?.removeEventListener("abort", leave);
    leave();
  }
}

export function hasChatMedia(id: string) {
  return ready.has(id);
}

export function hasStartedChatMedia(id: string) {
  return slots.get(id)?.started === true;
}

export function useChatMedia(
  id: string | null, load: LoadBlob, attempt = 0, key = id,
  { remoteStream = false, canStart, cancelOnRelease = remoteStream }:
  { remoteStream?: boolean; canStart?: () => boolean; cancelOnRelease?: boolean } = {},
): Result | null {
  const [settled, setSettled] = useState<{ key: string; attempt: number; result: Result } | null>(null);
  useEffect(() => {
    if (id === null || key === null) return;
    let live = true;
    const demand = { priority: remoteStream && attempt > 0 ? attempt : undefined, canStart };
    const slot = acquire(key, id, load, demand, cancelOnRelease);
    slot.promise.then((result) => {
      if (live && result) setSettled({ key, attempt, result });
    });
    return () => {
      live = false;
      release(key, slot, demand);
    };
  }, [id, key, load, attempt, remoteStream, canStart, cancelOnRelease]);

  if (key === null) return null;
  if (settled?.key === key && settled.attempt === attempt) return settled.result;
  return ready.get(key)?.loaded ?? null;
}

/** Tests only: clear the cache after unmounting its consumers. */
export function resetChatMediaForTests() {
  for (const slot of ready.values()) {
    if (slot.loaded) URL.revokeObjectURL(slot.loaded.url);
  }
  slots.clear();
  ready.clear();
  readyBytes = 0;
}
