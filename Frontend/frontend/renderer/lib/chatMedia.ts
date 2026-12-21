import { useEffect, useState } from "react";

export const REMOTE_BASE = "remote://backend";

export const backendBase = (): Promise<string> =>
  Promise.resolve((window as any).ipc?.invoke?.("get-backend-base-url"))
    .then((base) => (typeof base === "string" ? base.replace(/\/$/, "") : ""))
    .catch(() => "");

export function fileStatus(error: unknown): number | undefined {
  const err = error as { status?: number; response?: { status?: number } } | null;
  return err?.status ?? err?.response?.status;
}

export function fileFailure(error: unknown): "notFound" | "failed" {
  const status = fileStatus(error);
  return status === 404 || status === 403 ? "notFound" : "failed";
}

type LoadBlob = (id: string) => Promise<Blob>;
type Loaded = { url: string; blob: Blob };
type Result = Loaded | { reason: "notFound" | "failed"; status?: number };
type Slot = { refs: number; promise: Promise<Result>; loaded?: Loaded };

const MAX_COUNT = 64;
const MAX_BYTES = 120 * 1024 * 1024;
const slots = new Map<string, Slot>();
// Ready entries survive Markdown remounts. Touch an entry when a new consumer needs it.
const ready = new Map<string, Slot>();
let readyBytes = 0;

function trimReady() {
  for (const [key, slot] of ready) {
    if (ready.size <= MAX_COUNT && readyBytes <= MAX_BYTES) break;
    if (slot.refs > 0 || !slot.loaded) continue;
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

function acquire(key: string, id: string, load: LoadBlob) {
  let slot = slots.get(key);
  if (!slot) {
    const created: Slot = { refs: 0, promise: load(id).then((blob): Loaded => {
      const loaded = { url: URL.createObjectURL(blob), blob };
      if (slots.get(key) !== created) {
        URL.revokeObjectURL(loaded.url);
        return loaded;
      }
      created.loaded = loaded;
      readyBytes += blob.size;
      touchReady(key, created);
      trimReady();
      return loaded;
    }).catch((error): Result => {
      if (slots.get(key) === created) slots.delete(key);
      return { reason: fileFailure(error), status: fileStatus(error) };
    }) };
    slots.set(key, created);
    slot = created;
  }
  slot.refs += 1;
  if (slot.loaded) touchReady(key, slot);
  return slot;
}

function release(slot: Slot) {
  slot.refs -= 1;
  trimReady();
}

export async function getMediaBlob(id: string, load: LoadBlob): Promise<Blob> {
  const slot = acquire(id, id, load);
  try {
    const result = await slot.promise;
    if ("blob" in result) return result.blob;
    throw { status: result.reason === "notFound" ? 404 : undefined };
  } finally {
    release(slot);
  }
}

export function hasChatMedia(id: string) {
  return ready.has(id);
}

export function useChatMedia(
  id: string | null, load: LoadBlob, attempt = 0, key = id,
): Result | null {
  const [settled, setSettled] = useState<{ key: string; attempt: number; result: Result } | null>(null);
  useEffect(() => {
    if (id === null || key === null) return;
    let live = true;
    const slot = acquire(key, id, load);
    slot.promise.then((result) => {
      if (live) setSettled({ key, attempt, result });
    });
    return () => {
      live = false;
      release(slot);
    };
  }, [id, key, load, attempt]);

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
