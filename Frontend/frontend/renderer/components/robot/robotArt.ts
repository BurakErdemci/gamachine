import type { Cast } from '../../lib/robotPhase';

/**
 * The crew's drawings, one flat robot recoloured and re-crowned for each CLI. Everything is drawn in one
 * coordinate system, 600 by 640 with the feet at y 614, and cut into parts that move on their own.
 * `FACE` is the part of it a robot shows while it is small: the head, two gloves and what it holds.
 */
export const FULL = { x: 0, y: 0, w: 600, h: 640 };
export const FACE = { x: 112, y: 84, w: 376, h: 306 };

const INK = '#141826';
const CREAM = '#F1EEE6';

/** Shell, joints, and the light on top. */
export const COLOURS: Record<Cast, [string, string, string]> = {
  claude: ['#F0B08A', '#7C5B55', '#FFE0C2'],
  codex: ['#6FA8FF', '#40609B', '#FFE07A'],
  antigravity: ['#B592FF', '#6350A0', '#E4D6FF'],
  copilot: ['#FF8FB3', '#8A4766', '#BFF1FF'],
  cursor: ['#D5DAE6', '#59617A', '#FFFFFF'],
  opencode: ['#5FD39A', '#2F7262', '#FFD35C'],
  kimi: ['#FFD35C', '#80672C', '#FFF3C9'],
  // Not the mascot's orange: in the chat that colour means "this waits for you".
  other: ['#7CCBD8', '#38596C', '#D6F5FA'],
};
/** How round the visor is, outside and inside. */
const VISOR: Record<Cast, [number, number]> = {
  claude: [58, 43], codex: [14, 5], antigravity: [34, 24], copilot: [46, 34], cursor: [10, 4], opencode: [24, 12], kimi: [60, 45], other: [30, 18],
};

const mirror = (s: string) => `<g transform="matrix(-1 0 0 1 600 0)">${s}</g>`;
/** A thin rod with an outline of its own. */
const rod = (d: string) => `<path d="${d}" stroke-width="15" fill="none"/><path d="${d}" stroke-width="6" stroke="A" fill="none"/>`;
const star = (x: number, y: number, r: number) => {
  let d = '';
  for (let i = 0; i < 10; i++) {
    const a = i * Math.PI / 5 - Math.PI / 2;
    const q = i % 2 ? r * 0.47 : r;
    d += `${i ? 'L' : 'M'}${(x + q * Math.cos(a)).toFixed(1)} ${(y + q * Math.sin(a)).toFixed(1)}`;
  }
  return `<path d="${d}Z" fill="C"/>`;
};
const HORN = '<path fill="B" d="M192 222L200 142Q203 126 216 134L268 180Z"/><path fill="A" stroke="none" d="M200 166L203 146Q205 136 213 142L232 158Z"/>';

/** What each one wears. Springs swing on their own; a helmet and goggles sit tight. */
const SPRINGS: Partial<Record<Cast, string>> = {
  claude: `${rod('M262 184L244 138')}<circle cx="240" cy="131" r="13" fill="C"/>${rod('M338 184L356 138')}<circle cx="360" cy="131" r="13" fill="C"/>${rod('M300 178V128')}<circle cx="300" cy="122" r="15" fill="C"/>`,
  codex: `${rod('M300 180V146')}${star(300, 126, 38)}`,
  antigravity: `${rod('M250 184Q236 160 250 148Q264 138 248 124')}<circle cx="246" cy="116" r="17" fill="C"/>${rod('M350 184Q364 160 350 148Q336 138 352 124')}<circle cx="354" cy="116" r="17" fill="C"/>`,
  cursor: `${rod('M300 180V150')}<path d="M272 82L342 122L310 129L297 160Z" fill="C"/>`,
  kimi: `${rod('M300 180V152')}<path d="M318 84A36 36 0 1 0 334 138A29 29 0 1 1 318 84Z" fill="C"/>`,
  other: HORN + mirror(HORN),
};
const WORN: Partial<Record<Cast, string>> = {
  opencode: '<path d="M206 200Q206 104 300 104Q394 104 394 200Z" fill="C"/><path d="M286 106V180M314 106V180" fill="none"/><path d="M178 200H422" stroke-width="26"/><path d="M180 200H420" stroke="C" stroke-width="12"/>',
  copilot: '<path d="M196 196Q200 122 300 122Q400 122 404 196Z" fill="B"/><path d="M176 192Q300 178 424 192" stroke-width="26" fill="none"/><path d="M178 192Q300 178 422 192" stroke-width="11" stroke="A" fill="none"/><rect x="211" y="142" width="84" height="58" rx="27" fill="C"/><rect x="305" y="142" width="84" height="58" rx="27" fill="C"/><path d="M232 180l20-22M326 180l20-22" stroke="#fff" stroke-width="8" fill="none"/>',
};

const EAR = `<ellipse cx="166" cy="272" rx="28" ry="40" fill="A"/><ellipse cx="146" cy="272" rx="11" ry="22" fill="B"/>`;
const skull = (cast: Cast, no?: number) => {
  const [out, inn] = VISOR[cast];
  return `${EAR}${mirror(EAR)}<path fill="B" d="M300 168C390 168 432 190 434 248L436 316Q436 374 384 376H216Q164 374 164 316L166 248C168 190 210 168 300 168Z"/>`
    + '<path fill="A" stroke="none" d="M184 340Q300 370 416 340L414 354Q300 386 186 354Z"/>'
    + `<rect x="190" y="202" width="220" height="126" rx="${out}" fill="A"/><rect x="209" y="220" width="182" height="90" rx="${inn}" fill="${INK}" stroke="none"/>`
    + (WORN[cast] ?? '')
    + (no ? badge(no) : '');
};
/** On the temple: large enough to read at 56 px, clear of the raised hand and of the thought on the other side. */
const badge = (no: number | '') => `<circle cx="178" cy="196" r="50" fill="${CREAM}"/><text x="178" y="225" text-anchor="middle" font-family="Chakra Petch, sans-serif" font-weight="700" font-size="82" fill="${INK}" stroke="none">${no}</text>`;

/** Every look the visor can have; the pose shows one of each. */
export const EYES = {
  open: `<ellipse cx="256" cy="256" rx="19" ry="25"/><ellipse cx="344" cy="256" rx="19" ry="25"/>`,
  wide: `<ellipse cx="256" cy="256" rx="23" ry="29"/><ellipse cx="344" cy="256" rx="23" ry="29"/>`,
  // Half a lid: the eyes are on something close.
  busy: `<path d="M239 247H273A19 25 0 1 1 239 247ZM327 247H361A19 25 0 1 1 327 247Z"/>`,
  up: `<ellipse cx="256" cy="257" rx="24" ry="27"/><ellipse cx="344" cy="257" rx="24" ry="27"/><circle cx="262" cy="247" r="12" fill="${INK}"/><circle cx="350" cy="247" r="12" fill="${INK}"/>`,
  glad: `<path d="M234 270Q256 230 278 270M322 270Q344 230 366 270" fill="none" stroke="${CREAM}" stroke-width="13"/>`,
  shut: `<path d="M236 260H276M324 260H364" fill="none" stroke="${CREAM}" stroke-width="11"/>`,
  hurt: `<path d="M242 242l30 30M272 242l-30 30M328 242l30 30M358 242l-30 30" fill="none" stroke="${CREAM}" stroke-width="12"/>`,
} as const;
export const MOUTHS = {
  calm: `<path d="M287 293Q300 302 313 293" fill="none" stroke="${CREAM}" stroke-width="7"/>`,
  small: `<path d="M292 296H308" fill="none" stroke="${CREAM}" stroke-width="7"/>`,
  open: `<ellipse cx="300" cy="294" rx="9" ry="7"/>`,
  glad: `<path d="M283 286H317Q317 306 300 306Q283 306 283 286Z"/>`,
  down: `<path d="M287 299Q300 290 313 299" fill="none" stroke="${CREAM}" stroke-width="7"/>`,
} as const;
export type Eyes = keyof typeof EYES;
export type Mouth = keyof typeof MOUTHS;

const FINGERS = '<rect x="-39" y="-66" width="24" height="52" rx="12"/><rect x="-12" y="-72" width="24" height="56" rx="12"/><rect x="15" y="-66" width="24" height="52" rx="12"/><rect x="-37" y="-32" width="74" height="60" rx="27"/><rect x="-27" y="-34" width="54" height="24" stroke="none"/><rect x="26" y="-22" width="46" height="24" rx="12" transform="rotate(-28 26 -10)"/>';
const FIST = '<rect x="-36" y="-32" width="72" height="64" rx="28"/><path d="M-22 6H8" fill="none"/><rect x="2" y="-28" width="40" height="26" rx="13"/>';
/** Where a glove is drawn; a pose moves it from here. */
export const GLOVE = { left: [206, 364] as const, right: [394, 364] as const };
const glove = (side: 'left' | 'right', open: boolean) => {
  const [x, y] = GLOVE[side];
  return `<g fill="A" transform="translate(${x} ${y})${side === 'right' ? ' scale(-1 1)' : ''}">${open ? FINGERS : FIST}</g>`;
};

/** The upper edge of the thing in hand, over the chin. */
const HELD = {
  book: `<path d="M182 330Q246 314 300 336Q354 314 418 330V392Q354 378 300 398Q246 378 182 392Z" fill="${CREAM}"/><path d="M300 336V398M208 350Q250 342 280 353M320 353Q350 342 392 350M208 370Q250 362 280 373M320 373Q350 362 392 370" fill="none" stroke-width="7"/>`,
  keys: `<path d="M184 340H416L434 396H166Z" fill="${INK}"/><g fill="C" stroke="none"><path d="M202 352h34l-3 15h-35zM248 352h32v15h-33zM292 352h32l1 15h-33zM336 352h34l5 15h-37zM196 374h62l-2 13h-64zM268 374h64v13h-64zM342 374h60l4 13h-63z"/></g>`,
  button: `<path d="M238 398V370a62 24 0 0 1 124 0v28Z" fill="#C2373F"/><ellipse cx="300" cy="366" rx="62" ry="23" fill="#F2555A"/>`,
  pad: `<path d="M222 322H378Q412 324 418 362Q422 398 398 398Q378 398 362 382H238Q222 398 202 398Q178 398 182 362Q188 324 222 322Z" fill="${CREAM}"/><path d="M248 334v34M231 351h34" stroke-width="13"/><circle cx="336" cy="346" r="12" fill="A" stroke-width="6"/><circle cx="364" cy="362" r="12" fill="A" stroke-width="6"/>`,
  window: `<path d="M178 318H422V398H178Z" fill="${CREAM}"/><path d="M178 318H422V344H178Z" fill="C"/><path d="M198 331h1M218 331h1M238 331h1" stroke-width="13"/><path d="M204 364H300M204 382H262" stroke-width="8" opacity=".4"/>`,
  plan: `<rect x="200" y="332" width="200" height="66" rx="10" fill="${CREAM}"/><path d="M266 320h68v22h-68Z" fill="A"/><path d="M290 368H374" stroke-width="10" opacity=".4"/><path d="M226 366l13 13 24-28" fill="none" stroke="#1f8f63" stroke-width="13"/>`,
  card: `<rect x="172" y="332" width="256" height="66" rx="10" fill="${CREAM}"/><path d="M202 354H330M202 376H288" stroke-width="10" opacity=".35"/><path d="M356 364l14 14 26-30" fill="none" stroke="#1f8f63" stroke-width="13"/>`,
} as const;
export type Held = keyof typeof HELD;

const THOUGHT = `<g fill="${CREAM}"><circle class="rb-b1" cx="432" cy="196" r="15"/><circle class="rb-b2" cx="458" cy="158" r="21"/><circle class="rb-b3" cx="480" cy="106" r="29"/></g>`;

const TORSO_LINE = 'M228 366H372Q404 368 404 398L400 466Q398 500 366 502H234Q202 500 200 466L196 398Q196 368 228 366Z';
const TORSO = `<path fill="B" d="M238 488H362L356 518Q300 532 244 518Z"/><path fill="B" d="${TORSO_LINE}"/><path fill="A" stroke="none" d="M206 381H394V394H352L344 402H256L248 394H204Z"/><circle cx="250" cy="446" r="17" fill="A"/><path fill="none" stroke-width="6" d="M286 436H362M286 450H362M286 464H346"/>`;
const LEG = '<rect x="226" y="498" width="56" height="50" rx="18" fill="B"/><rect x="230" y="540" width="48" height="52" rx="16" fill="B"/><ellipse cx="254" cy="542" rx="18" ry="15" fill="A"/><path fill="B" d="M212 614Q212 584 240 584H270Q298 584 298 614Z"/><path fill="A" d="M213 614Q214 603 222 602H288Q296 603 297 614Z"/>';
const ARM = '<rect x="191" y="406" width="30" height="46" rx="14" fill="B"/><circle cx="206" cy="402" r="22" fill="B"/><circle cx="203" cy="400" r="11" fill="A"/>';
const FOREARM = '<circle cx="206" cy="448" r="13" fill="B"/><path fill="B" d="M193 458Q193 450 201 450H211Q219 450 219 458L223 490H189Z"/><path fill="A" d="M191 475H221L223 490H189Z"/><rect x="184" y="486" width="44" height="40" rx="17" fill="B"/><path fill="none" stroke-width="5" d="M192 510H210"/><rect x="204" y="490" width="25" height="16" rx="8" fill="B"/>';
/** The same things in the hands of a whole body: drawn around the grip, a little lower and larger. */
const lower = (held: Held) => `<g transform="translate(300 470) scale(.86) translate(-300 -360)">${HELD[held]}</g>`;

const paint = (svg: string, cast: Cast) => {
  const [a, b, c] = COLOURS[cast];
  return svg.replace(/"A"/g, `"${a}"`).replace(/"B"/g, `"${b}"`).replace(/"C"/g, `"${c}"`);
};
const sheet = (body: string, cast: Cast, box: typeof FULL, ink: number, cls = '') =>
  `<svg${cls && ` class="${cls}"`} viewBox="${box.x} ${box.y} ${box.w} ${box.h}" xmlns="http://www.w3.org/2000/svg" stroke="${INK}" stroke-width="${ink}" stroke-linejoin="round" stroke-linecap="round" fill="none">${paint(body, cast)}</svg>`;
const looks = <K extends string>(all: Record<K, string>, prefix: string) =>
  (Object.keys(all) as K[]).map(k => `<g class="${prefix}${k}" fill="${CREAM}" stroke="none">${all[k]}</g>`).join('');

/** One robot as separate sheets that lie on each other, so each part can move without the others being drawn again. */
export function robotMarkup(cast: Cast, full: boolean): string {
  const box = full ? FULL : FACE;
  // Small outlines would vanish: the face alone is drawn with a heavier pen.
  const ink = full ? 7 : 10;
  const part = (name: string, body: string, inner = '') => `<span class="rb-p rb-${name}">${sheet(body, cast, box, ink)}${inner}</span>`;
  const head = `<span class="rb-p rb-head">${SPRINGS[cast] ? part('gear', SPRINGS[cast]!) : ''}${sheet(skull(cast) + `<g class="rb-no">${badge('')}</g>`, cast, box, ink)}${part('eyes', looks(EYES, 'e-'))}${part('mouth', looks(MOUTHS, 'm-'))}</span>`;
  const held = (draw: (h: Held) => string) => (Object.keys(HELD) as Held[]).map(h => `<g class="h-${h}">${draw(h)}</g>`).join('');
  if (!full) {
    return `${head}${part('thought', THOUGHT)}${part('held', held(h => HELD[h]))}`
      + (['left', 'right'] as const).map(s => part(`glove rb-${s}`, `<g class="g-fist">${glove(s, false)}</g><g class="g-open">${glove(s, true)}</g>`)).join('');
  }
  const flip = (s: string) => `<span class="rb-p rb-flip">${s}</span>`;
  const arm = part('arm', ARM, part('fore', FOREARM));
  return `<span class="rb-shadow"></span>${part('leg rb-left', LEG)}${flip(part('leg rb-right', LEG))}`
    + `<span class="rb-p rb-upper"><span class="rb-p rb-torso">${sheet(TORSO, cast, box, ink)}</span>${head}${part('thought', THOUGHT)}${part('held', held(lower))}<span class="rb-p rb-side rb-left">${arm}</span>${flip(`<span class="rb-p rb-side rb-right">${arm}</span>`)}</span>`;
}

export type Mood = 'calm' | 'glad' | 'hurt' | 'shut';
const MOODS: Record<Mood, [Eyes, Mouth]> = { calm: ['open', 'calm'], glad: ['glad', 'glad'], hurt: ['hurt', 'down'], shut: ['shut', 'small'] };
const stills = new Map<string, string>();
/** A robot that will not move again, as one picture: an old answer costs the page nothing more than its dot did. */
export function stillRobot(cast: Cast, mood: Mood = 'calm', no?: number): string {
  const key = `${cast}:${mood}:${no ?? ''}`;
  let url = stills.get(key);
  if (!url) {
    const [eyes, mouth] = MOODS[mood];
    const body = `${SPRINGS[cast] ?? ''}${skull(cast, no)}<g fill="${CREAM}" stroke="none">${EYES[eyes]}${MOUTHS[mouth]}</g>`;
    url = `url("data:image/svg+xml,${encodeURIComponent(sheet(body, cast, FACE, 11))}")`;
    stills.set(key, url);
  }
  return url;
}
