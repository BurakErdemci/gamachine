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

export class Ink {
  /** How long the text was at each recent draw, oldest first. */
  private marks: { at: number; length: number }[] = [];
  private root: Element | null = null;
  private timer: ReturnType<typeof setTimeout> | null = null;

  /** `root` now shows its newest text. `from`: how much of it was already there when it is seen first. */
  wet(root: Element, from = 0) {
    if (!registry()) return;
    const now = performance.now();
    if (this.root !== root) {
      this.root = root;
      this.marks = [{ at: now - 1, length: from }];
    }
    const length = root.textContent?.length ?? 0;
    const last = this.marks[this.marks.length - 1];
    if (length !== last.length) this.marks.push({ at: now, length });
    this.paint(now);
    this.timer ??= setTimeout(this.dry, 50);
  }

  clear() {
    if (this.timer) clearTimeout(this.timer);
    this.timer = null;
    this.root = null;
    this.marks = [];
    const all = registry();
    for (let i = 1; i <= TONES; i++) all?.delete(`gm-ink-${i}`);
  }

  private dry = () => {
    this.timer = null;
    const now = performance.now();
    if (!this.root?.isConnected || now - this.marks[this.marks.length - 1].at > DRY_MS) { this.clear(); return; }
    this.paint(now);
    this.timer = setTimeout(this.dry, 50);
  };

  private paint(now: number) {
    const all = registry();
    if (!all || !this.root) return;
    while (this.marks.length > 1 && now - this.marks[1].at > DRY_MS) this.marks.shift();
    // [start, end, tone] of every stretch still wet, newest first.
    const wet: [number, number, number][] = [];
    for (let i = this.marks.length - 1; i > 0; i--) {
      const tone = Math.min(TONES, 1 + Math.floor((now - this.marks[i].at) / DRY_MS * TONES));
      const [start, end] = [this.marks[i - 1].length, this.marks[i].length];
      if (end > start) wet.push([start, end, tone]);
    }
    const tones: Range[][] = Array.from({ length: TONES }, () => []);
    if (wet.length) this.collect(wet, tones);
    tones.forEach((ranges, i) => {
      const name = `gm-ink-${i + 1}`;
      if (ranges.length) all.set(name, new (globalThis as any).Highlight(...ranges)); else all.delete(name);
    });
  }

  /** Walks the text from its end and stops at the oldest wet word, so a long answer costs no more than a short one. */
  private collect(wet: [number, number, number][], tones: Range[][]) {
    const root = this.root!;
    const oldest = wet[wet.length - 1][0];
    let last: Node = root;
    while (last.lastChild) last = last.lastChild;
    const walk = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
    walk.currentNode = last;
    let node: Node | null = last.nodeType === Node.TEXT_NODE ? last : walk.previousNode();
    let end = this.marks[this.marks.length - 1].length;
    while (node && end > oldest) {
      const size = node.nodeValue?.length ?? 0;
      const start = end - size;
      for (const [from, to, tone] of wet) {
        const a = Math.max(from, start);
        const b = Math.min(to, end);
        if (b <= a) continue;
        const range = document.createRange();
        range.setStart(node, a - start);
        range.setEnd(node, b - start);
        tones[tone - 1].push(range);
      }
      end = start;
      node = walk.previousNode();
    }
  }
}
