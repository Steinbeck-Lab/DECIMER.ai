import { describe, expect, it } from 'vitest';
import { clampView, fitScale, fitView, isFit, limits, panBy, pinch, toggleZoom, zoomAt, type View } from './originalZoom';

// The crop of the report that asked for this (248 × 266 px) in the stage an iPad gives it (the canvas's 300 px floor).
const crop = { width: 248, height: 266 };
const stage = { width: 516, height: 300 };

/** Where an image pixel lands in the stage. */
const toStage = (view: View, px: number, py: number) => ({ x: view.x + px * view.scale, y: view.y + py * view.scale });
/** Which image pixel is under a stage point. */
const toImage = (view: View, sx: number, sy: number) => ({ x: (sx - view.x) / view.scale, y: (sy - view.y) / view.scale });

describe('fitScale', () => {
  it('fits the whole picture inside the stage less its margin, and may enlarge it', () => {
    expect(fitScale(crop, stage)).toBeCloseTo(276 / 266, 6); // the height limits it: (300 - 2 × 12) / 266
  });

  it('shrinks a picture larger than the stage', () => {
    expect(fitScale({ width: 2000, height: 500 }, stage)).toBeCloseTo(492 / 2000, 6);
  });
});

describe('fitView', () => {
  it('centres the fitted picture', () => {
    const view = fitView(crop, stage);
    const s = 276 / 266;
    expect(view.scale).toBeCloseTo(s, 6);
    expect(view.x).toBeCloseTo((516 - 248 * s) / 2, 6);
    expect(view.y).toBeCloseTo(12, 6);
    expect(isFit(view, crop, stage)).toBe(true);
  });
});

describe('limits', () => {
  it('goes from the fit up to four times the fit, and at least to four image pixels per CSS pixel', () => {
    const s = fitScale(crop, stage);
    expect(limits(crop, stage)).toEqual({ min: s, max: Math.max(4 * s, 4) });
    const big = { width: 3000, height: 3000 };
    expect(limits(big, stage).max).toBe(4);
  });
});

describe('zoomAt', () => {
  it('keeps the image pixel under the point where it is', () => {
    const start = fitView(crop, stage);
    const point = { x: 300, y: 100 };
    const before = toImage(start, point.x, point.y);
    // Three times: larger than the stage both ways (at twice, it is still narrower, and a narrower picture is centred).
    const zoomed = zoomAt(start, 3, point, crop, stage);
    expect(zoomed.scale).toBeCloseTo(start.scale * 3, 6);
    const after = toStage(zoomed, before.x, before.y);
    expect(after.x).toBeCloseTo(point.x, 6);
    expect(after.y).toBeCloseTo(point.y, 6);
  });

  it('stops at the largest scale', () => {
    const { max } = limits(crop, stage);
    expect(zoomAt(fitView(crop, stage), 100, { x: 10, y: 10 }, crop, stage).scale).toBeCloseTo(max, 6);
  });

  it('never goes below the fit, and is centred again there', () => {
    const zoomed = zoomAt(fitView(crop, stage), 3, { x: 40, y: 40 }, crop, stage);
    const out = zoomAt(zoomed, 0.01, { x: 400, y: 250 }, crop, stage);
    expect(out).toEqual(fitView(crop, stage));
  });
});

describe('clampView', () => {
  it('cannot pull an edge of an enlarged picture inside the stage', () => {
    const zoomed = zoomAt(fitView(crop, stage), 4, { x: 258, y: 150 }, crop, stage);
    const w = crop.width * zoomed.scale;
    const h = crop.height * zoomed.scale;
    expect(panBy(zoomed, 10_000, 10_000, crop, stage)).toMatchObject({ x: 0, y: 0 });
    const far = panBy(zoomed, -10_000, -10_000, crop, stage);
    expect(far.x).toBeCloseTo(stage.width - w, 6);
    expect(far.y).toBeCloseTo(stage.height - h, 6);
  });

  it('centres an axis on which the picture is smaller than the stage', () => {
    const s = fitScale(crop, stage);
    const moved = clampView({ scale: s, x: -50, y: 12 }, crop, stage);
    expect(moved.x).toBeCloseTo((516 - 248 * s) / 2, 6);
  });
});

describe('pinch', () => {
  it('spreading the fingers to twice their distance doubles the scale about their midpoint', () => {
    const start = zoomAt(fitView(crop, stage), 1.2, { x: 258, y: 150 }, crop, stage);
    const mid = { x: 258, y: 150 };
    const under = toImage(start, mid.x, mid.y);
    const view = pinch(start, [{ x: 228, y: 150 }, { x: 288, y: 150 }], [{ x: 198, y: 150 }, { x: 318, y: 150 }], crop, stage);
    expect(view.scale).toBeCloseTo(start.scale * 2, 6);
    const after = toStage(view, under.x, under.y);
    expect(after.x).toBeCloseTo(mid.x, 6);
    expect(after.y).toBeCloseTo(mid.y, 6);
  });

  it('moving both fingers the same way moves the picture with them', () => {
    const start = zoomAt(fitView(crop, stage), 3, { x: 258, y: 150 }, crop, stage);
    const view = pinch(start, [{ x: 200, y: 100 }, { x: 300, y: 100 }], [{ x: 180, y: 90 }, { x: 280, y: 90 }], crop, stage);
    expect(view.scale).toBeCloseTo(start.scale, 6);
    expect(view.x).toBeCloseTo(start.x - 20, 6);
    expect(view.y).toBeCloseTo(start.y - 10, 6);
  });
});

describe('toggleZoom', () => {
  it('a double tap on the fitted picture zooms in two and a half times at the tap', () => {
    const start = fitView(crop, stage);
    const point = { x: 250, y: 120 };
    const under = toImage(start, point.x, point.y);
    const view = toggleZoom(start, point, crop, stage);
    expect(view.scale).toBeCloseTo(start.scale * 2.5, 6);
    const after = toStage(view, under.x, under.y);
    expect(after.x).toBeCloseTo(point.x, 6);
    expect(after.y).toBeCloseTo(point.y, 6);
  });

  it('a double tap on a zoomed picture fits it again', () => {
    const zoomed = zoomAt(fitView(crop, stage), 2, { x: 100, y: 100 }, crop, stage);
    expect(toggleZoom(zoomed, { x: 10, y: 10 }, crop, stage)).toEqual(fitView(crop, stage));
  });
});
