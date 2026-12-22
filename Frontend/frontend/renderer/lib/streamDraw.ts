/**
 * How often streamed text is drawn. A fast answer sent more pieces than the page could draw, one full
 * page redraw each (22 Dec 2026). An object, so the test setup can set it to 0 and read state at once.
 */
export const streamDraw = { everyMs: 40 };
