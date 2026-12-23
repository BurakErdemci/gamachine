import type { CSSProperties } from 'react';

/**
 * How large a picture is, read before anything of it is drawn, so its place opens once at the right size.
 * Remembered for a while: a chat opened again keeps the exact place while the picture loads.
 */
export interface Size { w: number; h: number }

const known = new Map<string, Size>();
/** Enough for what a person scrolls back to; the oldest read goes first. */
const KNOWN_MOST = 1000;
export const knownSize = (id: string): Size | null => known.get(id) ?? null;

/** Resolves once the picture can be painted whole; null when its size cannot be told. */
export async function readSize(id: string, url: string): Promise<Size | null> {
  const image = new Image();
  image.src = url;
  try { await image.decode?.(); } catch { return null; }
  if (!image.naturalWidth || !image.naturalHeight) return null;
  const size = { w: image.naturalWidth, h: image.naturalHeight };
  known.delete(id);
  known.set(id, size);
  if (known.size > KNOWN_MOST) known.delete(known.keys().next().value!);
  return size;
}

/** The box a picture in the chat takes: never wider than the column, never larger than it is, never cut. */
export const drawnSize = (size: Size | null): CSSProperties | undefined => size ? {
  width: `min(100%, ${size.w}px, calc(var(--chat-img-h) * ${(size.w / size.h).toFixed(4)}))`,
  height: 'auto',
  aspectRatio: `${size.w} / ${size.h}`,
} : undefined;
