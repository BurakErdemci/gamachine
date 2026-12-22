import { expect, it, vi } from 'vitest';
import * as families from '../renderer/lib/convFamily';
import type { Conversation } from '../renderer/components/home/types';
import type { ConvStatus } from '../renderer/hooks/home/useChat';

const conv = (id: number, parent_id: number | null = null) =>
  ({ id, parent_id, title: '', created_at: '', updated_at: '' }) as Conversation;

it('gives each family its most urgent listed status, including hidden branches', () => {
  const list = [conv(1), conv(2, 1), { ...conv(3, 1), hidden: true }, conv(4), conv(5, 99), conv(6)];
  const priority: ConvStatus[] = ['awaiting', 'running', 'unread'];
  const all: (ConvStatus | undefined)[] = [undefined, 'running', 'awaiting', 'unread'];
  for (let n = 0; n < 4 ** 5; n++) {
    const own = [1, 2, 3, 4, 5].map((_, i) => all[Math.floor(n / 4 ** i) % 4]);
    const status = Object.fromEntries(own.flatMap((s, i) => s ? [[i + 1, s]] : []));
    const got = families.familyStatusesOf(list, status);
    const rootStatus = priority.find(s => own.slice(0, 3).includes(s));
    expect([1, 2, 3, 4, 5, 6, 99].map(id => got.get(id)))
      .toEqual([rootStatus, own[1], own[2], own[3], own[4], undefined, own[4]]);
  }
  expect(families.familyStatusesOf(list, undefined).size).toBe(0);
  expect(families.rootsOf(list).map(c => c.id)).toEqual([1, 4, 5, 6]);
  expect(families).not.toHaveProperty('familyStatusOf');
});

it('does not replace the member array for each branch', () => {
  const root = 1;
  const branches = Array.from({ length: 100 }, (_, i) => conv(i + 2, root));
  const statuses: Record<number, ConvStatus> = Object.fromEntries(branches.map(c => [c.id, 'running']));
  const set = Map.prototype.set;
  let memberArrayWrites = 0;
  const spy = vi.spyOn(Map.prototype, 'set').mockImplementation(function (this: Map<unknown, unknown>, key, value) {
    if (key === root && Array.isArray(value)) memberArrayWrites++;
    return set.call(this, key, value);
  });
  let got: Map<number, ConvStatus>;
  try {
    got = families.familyStatusesOf([conv(root), ...branches], statuses);
  } finally {
    spy.mockRestore();
  }
  expect(got.get(root)).toBe('running');
  expect(memberArrayWrites).toBeLessThanOrEqual(1);
});
