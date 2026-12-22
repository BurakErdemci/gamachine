import { act, render } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { DeferredBody, estimateBodyHeight } from '../renderer/components/home/DeferredBody';

let fire: (el: Element, near: boolean) => void = () => {};
const seen = new Set<Element>();

beforeEach(() => {
  seen.clear();
  vi.stubGlobal('IntersectionObserver', class {
    constructor(cb: (entries: { target: Element; isIntersecting: boolean }[]) => void) {
      fire = (target, isIntersecting) => cb([{ target, isIntersecting }]);
    }
    observe(el: Element) { seen.add(el); }
    unobserve(el: Element) { seen.delete(el); }
  });
});
afterEach(() => vi.unstubAllGlobals());

const view = (now: boolean) => (
  <div className="thread"><DeferredBody now={now} text="**raw**"><b>drawn</b></DeferredBody></div>
);

describe('DeferredBody', () => {
  it('holds the raw text until the body is near, then draws it for good', () => {
    const { container, rerender } = render(view(false));
    const body = container.querySelector('.msg-deferred')!;
    expect(body.textContent).toBe('**raw**');
    act(() => fire(body, false));
    expect(container.querySelector('b')).toBeNull();
    act(() => fire(body, true));
    expect(container.querySelector('b')?.textContent).toBe('drawn');
    expect(container.querySelector('.msg-deferred')).toBeNull();
    expect(seen.size).toBe(0);
    rerender(view(false));
    expect(container.querySelector('b')).not.toBeNull();
  });

  it('draws at once when told to, and keeps the body when the message is no longer among the newest', () => {
    const { container, rerender } = render(view(true));
    const drawn = container.querySelector('b');
    expect(drawn).not.toBeNull();
    rerender(view(false));
    expect(container.querySelector('b')).toBe(drawn);
  });

  it('draws at once where there is no IntersectionObserver', () => {
    vi.stubGlobal('IntersectionObserver', undefined);
    expect(render(view(false)).container.querySelector('b')).not.toBeNull();
  });

  it('caps a long code block at the height the thread gives it', () => {
    const block = (n: number) => `\`\`\`cs\n${'x\n'.repeat(n)}\`\`\``;
    expect(estimateBodyHeight(block(100))).toBe(estimateBodyHeight(block(1000)));
    expect(estimateBodyHeight(block(5))).toBeLessThan(estimateBodyHeight(block(20)));
  });
});
