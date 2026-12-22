import { act, render } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { DeferredBody, estimateBodyHeight } from '../renderer/components/home/DeferredBody';
import { stepChatMessage } from '../renderer/lib/chatNav';
import { ChatPanel } from '../renderer/components/home/ChatPanel';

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

const frame = () => act(async () => { await new Promise(r => requestAnimationFrame(r)); });
const view = (now: boolean) => (
  <div className="thread"><DeferredBody now={now} text="**raw**"><b>drawn</b></DeferredBody></div>
);

describe('DeferredBody', () => {
  it('holds the raw text until the body is near, then draws it for good', async () => {
    const { container, rerender } = render(view(false));
    const body = container.querySelector('.msg-deferred')!;
    expect(body.textContent).toBe('**raw**');
    fire(body, true);
    fire(body, false);
    await frame();
    expect(container.querySelector('b')).toBeNull();
    fire(body, true);
    await frame();
    expect(container.querySelector('b')?.textContent).toBe('drawn');
    expect(container.querySelector('.msg-deferred')).toBeNull();
    expect(seen.size).toBe(0);
    rerender(view(false));
    expect(container.querySelector('b')).not.toBeNull();
  });

  it('draws what is in view at once and the rest one a frame, nearest first', async () => {
    const at: Record<string, number> = { a: -900, b: 100, c: 300, d: 1200 };
    const { container } = render(
      <div className="thread">{Object.keys(at).map(k => <DeferredBody key={k} now={false} text={k}><b>{k}</b></DeferredBody>)}</div>);
    const box = (top: number, height: number) => () => ({ top, bottom: top + height }) as DOMRect;
    container.querySelector<HTMLElement>('.thread')!.getBoundingClientRect = box(0, 600);
    const bodies = [...container.querySelectorAll<HTMLElement>('.msg-deferred')];
    bodies.forEach(el => { el.getBoundingClientRect = box(at[el.textContent!], 100); });
    bodies.forEach(el => fire(el, true));
    const drawn = () => [...container.querySelectorAll('b')].map(b => b.textContent).join('');
    await frame();
    expect(drawn()).toBe('bc');
    await frame();
    expect(drawn()).toBe('bcd');
    await frame();
    expect(drawn()).toBe('abcd');
  });

  it('draws the bodies around the message a step goes to before scrolling to it', async () => {
    const at: Record<string, number> = { far: -9000, near: -2000, prev: -700 };
    const { container } = render(<div className="thread">{Object.keys(at).map(k => (
      <article key={k} className="msg" data-role="assistant"><DeferredBody now={false} text={k}><b>{k}</b></DeferredBody></article>))}</div>);
    const box = (top: number, height: number) => () => ({ top, bottom: top + height }) as DOMRect;
    const thread = container.querySelector<HTMLElement>('.thread')!;
    thread.getBoundingClientRect = box(0, 600);
    thread.scrollTop = 9000;
    const scrollTo = vi.fn();
    thread.scrollTo = scrollTo as any;
    container.querySelectorAll<HTMLElement>('article').forEach(a => {
      const rect = box(at[a.textContent!], 600);
      a.getBoundingClientRect = rect;
      a.querySelector<HTMLElement>('.msg-deferred')!.getBoundingClientRect = rect;
    });
    await act(async () => { expect(stepChatMessage(thread, 'prev', () => {})).toBe(true); });
    expect([...container.querySelectorAll('b')].map(b => b.textContent)).toEqual(['near', 'prev']);
    expect(scrollTo).not.toHaveBeenCalled();
    await frame();
    await frame();
    expect(scrollTo).toHaveBeenCalledWith({ top: 9000 - 700 - 18, behavior: 'smooth' });
  });

  it('draws at once when told to, and keeps the body when the message is no longer among the newest', () => {
    const { container, rerender } = render(view(true));
    const drawn = container.querySelector('b');
    expect(drawn).not.toBeNull();
    rerender(view(false));
    expect(container.querySelector('b')).toBe(drawn);
  });

  it('keeps the same DOM node after a waiting body becomes immediate and then ages out', () => {
    const { container, rerender } = render(view(false));
    expect(container.querySelector('.msg-deferred')?.textContent).toBe('**raw**');
    rerender(view(true));
    const drawn = container.querySelector('b');
    expect(drawn?.textContent).toBe('drawn');
    rerender(view(false));
    expect(container.querySelector('b')).toBe(drawn);
    expect(container.querySelector('.msg-deferred')).toBeNull();
  });

  it('passes the same marker-stripped text from the chat to the stand-in and the renderer', async () => {
    const messages = Array.from({ length: 10 }, (_, id) => ({
      id, role: 'assistant', content: id === 0 ? '**Answer**<!-- SCOPE_WARNING_ACTIVE -->' : 'Other answer',
    }));
    const props = { messages, activeConvId: 1, loading: false, workspacePath: null, mcpGate: null };
    const { container } = render(
      <div className="thread"><ChatPanel {...(props as React.ComponentProps<typeof ChatPanel>)} /></div>,
    );
    const body = container.querySelector('.msg-deferred')!;
    expect(body.textContent).toBe('**Answer**');
    fire(body, true);
    await frame();
    expect(container.querySelector('article .msg-body strong')?.textContent).toBe('Answer');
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
