import React, { useLayoutEffect, useRef, useState } from 'react';

/** The largest letters, in the screen's own unit. */
const MOST = 104;

type Measure = (text: string) => number;

/** One line, or the two most even ones when that lets the letters be larger; the size that fills `width`, never above `most`. */
export function fitName(name: string, width: number, most: number, measure: Measure): { lines: string[]; size: number } {
  const words = name.trim().split(/\s+/);
  const size = (lines: string[]) => Math.min(most, width / Math.max(...lines.map(l => measure(l)), 0.01));
  let best = { lines: [words.join(' ')], size: size([words.join(' ')]) };
  for (let i = 1; i < words.length; i++) {
    const lines = [words.slice(0, i).join(' '), words.slice(i).join(' ')];
    // Two lines take twice the height: they have to be worth it.
    if (size(lines) > best.size * (best.lines.length === 1 ? 1.25 : 1)) best = { lines, size: size(lines) };
  }
  return best;
}

/** The name across the poster, as large as it can stand there, in the theme's own title letters. */
export const PosterName: React.FC<{ name: string; lang: string }> = ({ name, lang }) => {
  const box = useRef<HTMLDivElement>(null);
  const [fit, setFit] = useState<{ lines: string[]; size: number }>({ lines: [name], size: 0 });
  useLayoutEffect(() => {
    const el = box.current!;
    const pen = document.createElement('canvas').getContext?.('2d');
    const measure = () => {
      const style = getComputedStyle(el);
      const upper = style.textTransform === 'uppercase';
      if (pen) pen.font = `${style.fontWeight} 100px ${style.fontFamily}`;
      const next = fitName(name, el.clientWidth, MOST * Math.min(window.innerWidth / 1600, window.innerHeight / 1000),
        text => (pen ? pen.measureText(upper ? text.toLocaleUpperCase(lang) : text).width / 100 : text.length * 0.6));
      setFit(was => (was.size === next.size && was.lines.join() === next.lines.join() ? was : next));
    };
    measure();
    void document.fonts?.ready.then(measure);
    if (typeof ResizeObserver === 'undefined') return;
    const grown = new ResizeObserver(measure);
    grown.observe(el);
    return () => grown.disconnect();
  }, [name, lang]);
  return (
    <div ref={box} className="cs-name" lang={lang}>
      <h1 style={{ fontSize: fit.size || undefined }}>{fit.lines.map((line, i) => <span key={i} style={{ '--i': i } as React.CSSProperties}><span>{line}</span></span>)}</h1>
    </div>
  );
};
