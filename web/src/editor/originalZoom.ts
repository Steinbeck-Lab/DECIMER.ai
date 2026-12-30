/**
 * The maths of the enlarged original (OriginalViewer): where the crop sits in its stage and how big. Pure functions,
 * so the pinch and the double tap, which no browser test can do with two real fingers, are tested here.
 *
 * A view is the scale (CSS px per image px) and where the picture's top-left corner is in the stage (CSS px).
 */

export interface Size {
  width: number;
  height: number;
}

export interface Point {
  x: number;
  y: number;
}

export interface View {
  scale: number;
  x: number;
  y: number;
}

/** The white margin around the fitted picture, in CSS px. */
export const MARGIN = 12;
/** One press of zoom in or out. */
export const STEP = 1.5;
/** A double tap on the fitted picture zooms in this much. */
const DOUBLE_TAP = 2.5;

/** The scale at which the whole picture fits inside the stage less its margin. It may enlarge a small crop. */
export function fitScale(image: Size, stage: Size): number {
  const width = Math.max(stage.width - 2 * MARGIN, 1);
  const height = Math.max(stage.height - 2 * MARGIN, 1);
  return Math.min(width / image.width, height / image.height);
}

/** From the fit (nothing is lost) up to four times the fit, and at least to four CSS px per image pixel. */
export function limits(image: Size, stage: Size): { min: number; max: number } {
  const fit = fitScale(image, stage);
  return { min: fit, max: Math.max(4 * fit, 4) };
}

/** One axis: an edge of a picture larger than the stage never comes inside it; a smaller picture is centred. */
function clampAxis(offset: number, length: number, room: number): number {
  if (length <= room) return (room - length) / 2;
  return Math.min(0, Math.max(room - length, offset));
}

export function clampView(view: View, image: Size, stage: Size): View {
  const { min, max } = limits(image, stage);
  const scale = Math.min(max, Math.max(min, view.scale));
  return {
    scale,
    x: clampAxis(view.x, image.width * scale, stage.width),
    y: clampAxis(view.y, image.height * scale, stage.height),
  };
}

export function fitView(image: Size, stage: Size): View {
  return clampView({ scale: fitScale(image, stage), x: 0, y: 0 }, image, stage);
}

export function isFit(view: View, image: Size, stage: Size): boolean {
  return view.scale <= fitScale(image, stage) * 1.001;
}

/** Scales by `factor` about `point` (a stage point): the image pixel under it stays under it. */
export function zoomAt(view: View, factor: number, point: Point, image: Size, stage: Size): View {
  const { min, max } = limits(image, stage);
  const scale = Math.min(max, Math.max(min, view.scale * factor));
  const ratio = scale / view.scale;
  return clampView(
    { scale, x: point.x - (point.x - view.x) * ratio, y: point.y - (point.y - view.y) * ratio },
    image,
    stage,
  );
}

export function panBy(view: View, dx: number, dy: number, image: Size, stage: Size): View {
  return clampView({ ...view, x: view.x + dx, y: view.y + dy }, image, stage);
}

const midpoint = ([a, b]: readonly [Point, Point]): Point => ({ x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 });
const distance = ([a, b]: readonly [Point, Point]) => Math.hypot(b.x - a.x, b.y - a.y);

/**
 * Two fingers moved from `from` to `to`: the picture scales by the change of their distance about their old
 * midpoint, then follows the midpoint.
 */
export function pinch(view: View, from: readonly [Point, Point], to: readonly [Point, Point], image: Size, stage: Size): View {
  const before = distance(from);
  const factor = before > 0 ? distance(to) / before : 1;
  const start = midpoint(from);
  const end = midpoint(to);
  const scaled = zoomAt(view, factor, start, image, stage);
  return panBy(scaled, end.x - start.x, end.y - start.y, image, stage);
}

/** A double tap: in at the tap when the picture is fitted, back to the fit when it is not. */
export function toggleZoom(view: View, point: Point, image: Size, stage: Size): View {
  return isFit(view, image, stage) ? zoomAt(view, DOUBLE_TAP, point, image, stage) : fitView(image, stage);
}
