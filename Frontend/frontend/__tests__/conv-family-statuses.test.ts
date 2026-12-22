import { expect, it } from 'vitest';
import { familyStatusOf, familyStatusesOf, rootsOf } from '../renderer/lib/convFamily';
import type { ConvStatus } from '../renderer/hooks/home/useChat';

const conv = (id: number, parent_id: number | null = null) => ({ id, parent_id, title: '', created_at: '', updated_at: '' }) as any;

it('gives every listed chat the status familyStatusOf gives it', () => {
  const list = [conv(1), conv(2, 1), conv(3, 1), conv(4), conv(5, 99), conv(6)];
  const all: (ConvStatus | undefined)[] = [undefined, 'running', 'awaiting', 'unread'];
  for (let n = 0; n < 4 ** 5; n++) {
    const status = Object.fromEntries([1, 2, 3, 4, 5].map((id, i) => [id, all[Math.floor(n / 4 ** i) % 4]]).filter(([, s]) => s)) as Record<number, ConvStatus>;
    const got = familyStatusesOf(list, status);
    for (const c of list) expect(got.get(c.id)).toBe(familyStatusOf(list, status, c.id));
  }
  expect(familyStatusesOf(list, undefined).size).toBe(0);
  expect(rootsOf(list).map(c => c.id)).toEqual([1, 4, 5, 6]);
});
