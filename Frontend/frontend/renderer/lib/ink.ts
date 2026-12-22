/**
 * Fresh words arrive in the ink colour and dry to the text colour. Drawn with the CSS Custom Highlight
 * API: the words are coloured where they stand, so no span is added to the answer, nothing is parsed
 * again and selecting or copying it is untouched. Without the API the text is simply plain.
 *
 * `::highlight(gm-ink-1)` (newest) to `::highlight(gm-ink-8)` (nearly dry) are in chat-motion.css.
 */
const TONES = 8;
export const DRY_MS = 460;

interface Registry { set(name: string, h: unknown): void; delete(name: string): void }
const registry = (): Registry | null =>
  typeof CSS !== 'undefined' && typeof (globalThis as any).Highlight === 'function'
    ? ((CSS as any).highlights as Registry) ?? null : null;

/** Characters `from` to `to` of `root` were written at `at`. */
interface Stretch { root: Element; from: number; to: number; at: number }

/** How far two texts are the same from their start. */
function sameUntil(a: string, b: string): number {
  if (b.startsWith(a)) return a.length;
  let i = 0;
  while (i < b.length && a[i] === b[i]) i++;
  return i;
}

export class Ink {
  /** Still drying, oldest first. */
  private wet: Stretch[] = [];
  /** What each piece of text said when it was last drawn. */
  private known = new WeakMap<Element, string>();
  private timer: ReturnType<typeof setTimeout> | null = null;

  /**
   * `root` shows its newest text, of which at most the last `fresh` characters were just written. Text that
   * was there before never gets wet again, whatever else changed in it: a picture and its caption came,
   * a card split it in two, or it was drawn anew.
   */
  write(root: Element, fresh: number) {
    if (!registry()) return;
    const now = performance.now();
    const text = root.textContent ?? '';
    const to = text.length;
    const from = Math.max(to - fresh, sameUntil(this.known.get(root) ?? '', text));
    this.known.set(root, text);
    if (to > from) this.wet.push({ root, from, to, at: now });
    this.paint(now);
    if (this.wet.length) this.timer ??= setTimeout(this.dry, 50);
  }

  clear() {
    if (this.timer) clearTimeout(this.timer);
    this.timer = null;
    this.wet = [];
    const all = registry();
    for (let i = 1; i <= TONES; i++) all?.delete(`gm-ink-${i}`);
  }

  private dry = () => {
    this.timer = null;
    this.paint(performance.now());
    if (this.wet.length) this.timer = setTimeout(this.dry, 50);
  };

  private paint(now: number) {
    const all = registry();
    if (!all) return;
    this.wet = this.wet.filter(s => s.root.isConnected && now - s.at <= DRY_MS);
    const tones: Range[][] = Array.from({ length: TONES }, () => []);
    for (const root of Array.from(new Set(this.wet.map(s => s.root)))) {
      this.collect(root, this.wet.filter(s => s.root === root), now, tones);
    }
    tones.forEach((ranges, i) => {
      const name = `gm-ink-${i + 1}`;
      if (ranges.length) all.set(name, new (globalThis as any).Highlight(...ranges)); else all.delete(name);
    });
  }

  /** Walks the text from its end and stops at the oldest wet word, so a long answer costs no more than a short one. */
  private collect(root: Element, wet: Stretch[], now: number, tones: Range[][]) {
    const oldest = wet[0].from;
    let last: Node = root;
    while (last.lastChild) last = last.lastChild;
    const walk = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
    walk.currentNode = last;
    let node: Node | null = last.nodeType === Node.TEXT_NODE ? last : walk.previousNode();
    let end = root.textContent?.length ?? 0;
    while (node && end > oldest) {
      const size = node.nodeValue?.length ?? 0;
      const start = end - size;
      // A caption belongs to its picture and comes with it.
      const said = !node.parentElement?.closest('figcaption');
      for (const { from, to, at } of wet) {
        const a = Math.max(from, start);
        const b = Math.min(to, end);
        if (b <= a || !said) continue;
        const range = document.createRange();
        range.setStart(node, a - start);
        range.setEnd(node, b - start);
        tones[Math.min(TONES, 1 + Math.floor((now - at) / DRY_MS * TONES)) - 1].push(range);
      }
      end = start;
      node = walk.previousNode();
    }
  }
}
