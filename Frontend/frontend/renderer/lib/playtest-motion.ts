export const motionKinds = ['camera_jump', 'pop', 'frozen_slide', 'foot_slide', 'stuck', 'fell', 'shaking'] as const;
export type MotionKind = typeof motionKinds[number];

export interface MotionFault {
  kind: MotionKind | 'other';
  message: string;
  count: number;
}

export interface MotionReport { faults: MotionFault[]; shots: string[] }

/** The same rule as the backend's `is_picture` (Backend/app/game_pictures.py); both read __tests__/fixtures/capture-paths.json. */
export const picturePath = (path: unknown): path is string =>
  typeof path === 'string' && path.length <= 600 && /\.(png|jpe?g)$/i.test(path) && !/[\x00-\x1f]/.test(path);

export const asObject = (v: unknown): Record<string, any> => (v && typeof v === 'object' && !Array.isArray(v) ? v as Record<string, any> : {});

export function captureShots(capture: Record<string, unknown>, open: Set<unknown>): string[] {
  if (Array.isArray(capture.views)) {
    return capture.views.filter(row => !open.has(row)).flatMap(value => {
      const { path, error } = asObject(value);
      return error == null && picturePath(path) ? [path] : [];
    });
  }
  return picturePath(capture.path) ? [capture.path] : [];
}

export function readMotion(row: Record<string, unknown>, open: Set<unknown>): MotionReport {
  const faults: MotionFault[] = [];
  const shots = new Set<string>();
  for (const value of Array.isArray(row.captures) ? row.captures : []) {
    const { why, path, error } = asObject(value);
    if (!open.has(value) && why === 'fault' && error == null && picturePath(path)) shots.add(path);
  }
  for (const value of Array.isArray(row.motion_faults) ? row.motion_faults : []) {
    const { kind, message, count, path } = asObject(value);
    if (open.has(value) || typeof kind !== 'string' || !kind || typeof message !== 'string' || !message.trim()) continue;
    faults.push({
      kind: motionKinds.find(known => known === kind) ?? 'other',
      message,
      count: Number.isSafeInteger(count) && count > 0 ? count : 1,
    });
    if (picturePath(path)) shots.add(path);
  }
  return { faults, shots: [...shots] };
}
