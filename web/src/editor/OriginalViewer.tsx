import { useEffect, useRef, useState } from 'react';
import { strings } from '../strings';
import { IconFit, IconX, IconZoomIn, IconZoomOut } from '../ui/icons';
import { STEP, clampView, fitView, isFit, limits, panBy, pinch, toggleZoom, zoomAt, type Point, type Size, type View } from './originalZoom';

interface Props {
  /** For the strip's `aria-controls`. */
  id: string;
  src: string;
  page: number;
  /** Back to the structure: the strip's button, the close button and Escape. */
  onClose: () => void;
  /** Where this result's original was left (`onLeave`): a flip back to the original keeps its zoom. */
  initialView?: View;
  /** When it closes, for whatever reason: the view it was left at, or null at the fit. */
  onLeave?: (view: View | null) => void;
}

/** A tap that moved less than this (CSS px) is a tap, not a drag; a second one this close and this soon is a double tap. */
const TAP_SLOP = 8;
const DOUBLE_TAP_MS = 320;
const DOUBLE_TAP_REACH = 28;
/** The arrow keys move the picture this far. */
const KEY_PAN = 48;
/** How long a zoom from a button, a key or a double tap glides (editor.css). Pinch and drag follow the fingers. */
const GLIDE_MS = 220;
const KEY_MOVES: Record<string, readonly [number, number]> = {
  ArrowLeft: [KEY_PAN, 0],
  ArrowRight: [-KEY_PAN, 0],
  ArrowUp: [0, KEY_PAN],
  ArrowDown: [0, -KEY_PAN],
};

interface Geometry {
  image: Size;
  stage: Size;
  view: View;
}

const sizeOf = (el: HTMLElement): Size => ({ width: el.clientWidth, height: el.clientHeight });

function localPoint(el: HTMLElement, event: { clientX: number; clientY: number }): Point {
  const rect = el.getBoundingClientRect();
  return { x: event.clientX - rect.left, y: event.clientY - rect.top };
}

/**
 * The original crop, enlarged in the place of the editor's canvas (EditorPanel), so the drawing and the structure can be
 * compared one atom at a time by flipping between them. It fits the whole crop first, at the largest size the space allows,
 * then zooms with two fingers, the wheel or a trackpad, a double tap, the buttons or the keyboard, and moves with a drag or
 * the arrow keys. It never shows less than the whole picture, and an enlarged picture's edge never comes inside the stage.
 */
export function OriginalViewer({ id, src, page, onClose, initialView, onLeave }: Props) {
  const stageRef = useRef<HTMLDivElement>(null);
  // The crop's size, the stage's size and the view, together: every change to one is computed from the others.
  const [geo, setGeo] = useState<Geometry | null>(null);
  const [missing, setMissing] = useState(false);
  const [gliding, setGliding] = useState(false);
  const pointers = useRef(new Map<number, Point>());
  const travelled = useRef(0);
  const lastTap = useRef<{ at: number; point: Point } | null>(null);
  const glideTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const loaded = geo !== null;
  // For the unmount: the last geometry and the owner's latest callback.
  const latest = useRef<Geometry | null>(null);
  const leave = useRef(onLeave);
  useEffect(() => {
    latest.current = geo;
    leave.current = onLeave;
  });
  useEffect(
    () => () => {
      const g = latest.current;
      leave.current?.(g && !isFit(g.view, g.image, g.stage) ? g.view : null);
    },
    [],
  );

  // Open with the focus here, so Escape, the keys and a screen reader start in the picture.
  useEffect(() => {
    stageRef.current?.focus({ preventScroll: true });
    return () => clearTimeout(glideTimer.current);
  }, []);

  // The window or the panel changed size: a fitted picture fits again, a zoomed one keeps its scale inside the new edges.
  useEffect(() => {
    const el = stageRef.current;
    if (!el || !loaded || typeof ResizeObserver === 'undefined') return;
    const observer = new ResizeObserver(() => {
      const stage = sizeOf(el);
      setGeo((g) =>
        g && { ...g, stage, view: isFit(g.view, g.image, g.stage) ? fitView(g.image, stage) : clampView(g.view, g.image, stage) },
      );
    });
    observer.observe(el);
    return () => observer.disconnect();
  }, [loaded]);

  // The wheel and a trackpad pinch (which browsers send as a wheel with Ctrl) zoom about the pointer. React's wheel
  // listener is passive, and the page must not scroll under the picture, so this one is the DOM's own.
  useEffect(() => {
    const el = stageRef.current;
    if (!el || !loaded) return;
    const onWheel = (event: WheelEvent) => {
      event.preventDefault();
      const point = localPoint(el, event);
      const factor = Math.exp(-event.deltaY * (event.ctrlKey ? 0.01 : 0.0015));
      setGliding(false);
      setGeo((g) => g && { ...g, view: zoomAt(g.view, factor, point, g.image, g.stage) });
    };
    el.addEventListener('wheel', onWheel, { passive: false });
    return () => el.removeEventListener('wheel', onWheel);
  }, [loaded]);

  const change = (next: (g: Geometry) => View, glide: boolean) => {
    setGliding(glide);
    if (glide) {
      clearTimeout(glideTimer.current);
      glideTimer.current = setTimeout(() => setGliding(false), GLIDE_MS);
    }
    setGeo((g) => g && { ...g, view: next(g) });
  };

  const centre = (stage: Size) => ({ x: stage.width / 2, y: stage.height / 2 });
  const zoomBy = (factor: number) => change((g) => zoomAt(g.view, factor, centre(g.stage), g.image, g.stage), true);
  const fit = () => change((g) => fitView(g.image, g.stage), true);

  const onLoad = (event: React.SyntheticEvent<HTMLImageElement>) => {
    const img = event.currentTarget;
    const el = stageRef.current;
    const image = { width: img.naturalWidth, height: img.naturalHeight };
    if (!el || image.width <= 0 || image.height <= 0) return;
    const stage = sizeOf(el);
    setGeo({ image, stage, view: initialView ? clampView(initialView, image, stage) : fitView(image, stage) });
  };

  const onPointerDown = (event: React.PointerEvent<HTMLDivElement>) => {
    if (!loaded || event.button > 0) return;
    event.currentTarget.setPointerCapture?.(event.pointerId);
    pointers.current.set(event.pointerId, localPoint(event.currentTarget, event));
    // A second finger makes it a pinch: its release is never a tap.
    travelled.current = pointers.current.size > 1 ? Infinity : 0;
    setGliding(false);
  };

  const onPointerMove = (event: React.PointerEvent<HTMLDivElement>) => {
    const map = pointers.current;
    const previous = map.get(event.pointerId);
    if (!previous) return;
    const next = localPoint(event.currentTarget, event);
    if (map.size === 1) {
      travelled.current += Math.hypot(next.x - previous.x, next.y - previous.y);
      change((g) => panBy(g.view, next.x - previous.x, next.y - previous.y, g.image, g.stage), false);
    } else if (map.size === 2) {
      const other = [...map.entries()].find(([pointerId]) => pointerId !== event.pointerId)?.[1];
      if (other) change((g) => pinch(g.view, [other, previous], [other, next], g.image, g.stage), false);
    }
    map.set(event.pointerId, next);
  };

  const onPointerUp = (event: React.PointerEvent<HTMLDivElement>) => {
    const map = pointers.current;
    const point = map.get(event.pointerId);
    map.delete(event.pointerId);
    if (!point || map.size > 0 || travelled.current > TAP_SLOP) return;
    const last = lastTap.current;
    const now = event.timeStamp;
    if (last && now - last.at < DOUBLE_TAP_MS && Math.hypot(point.x - last.point.x, point.y - last.point.y) < DOUBLE_TAP_REACH) {
      lastTap.current = null;
      change((g) => toggleZoom(g.view, point, g.image, g.stage), true);
    } else {
      lastTap.current = { at: now, point };
    }
  };

  const onPointerCancel = (event: React.PointerEvent<HTMLDivElement>) => {
    pointers.current.delete(event.pointerId);
    lastTap.current = null;
  };

  const onStageKeyDown = (event: React.KeyboardEvent<HTMLDivElement>) => {
    const move = KEY_MOVES[event.key];
    if (event.key === '+' || event.key === '=') zoomBy(STEP);
    else if (event.key === '-' || event.key === '_') zoomBy(1 / STEP);
    else if (event.key === '0') fit();
    else if (move) change((g) => panBy(g.view, move[0], move[1], g.image, g.stage), true);
    else return;
    event.preventDefault();
  };

  // Escape is the viewer's: it goes back to the structure, and must not reach the panel, which would close.
  const onKeyDown = (event: React.KeyboardEvent<HTMLDivElement>) => {
    if (event.key !== 'Escape') return;
    event.preventDefault();
    event.stopPropagation();
    onClose();
  };

  const view = geo?.view;
  const atFit = !geo || isFit(geo.view, geo.image, geo.stage);
  const atMax = !geo || geo.view.scale >= limits(geo.image, geo.stage).max * 0.999;

  return (
    <div id={id} className="dc-original" onKeyDown={onKeyDown}>
      <div
        ref={stageRef}
        className="dc-original__stage"
        role="group"
        aria-label={strings.editor.originalEnlarged(page)}
        aria-describedby={`${id}-help`}
        tabIndex={0}
        data-zoomed={!atFit}
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={onPointerUp}
        onPointerCancel={onPointerCancel}
        onKeyDown={onStageKeyDown}
      >
        {missing ? (
          <span className="dc-original__none">{strings.tile.noPicture}</span>
        ) : (
          <img
            className="dc-original__img"
            src={src}
            alt=""
            draggable={false}
            data-scale={view ? view.scale.toFixed(4) : undefined}
            data-glide={gliding}
            style={
              geo && view
                ? { width: geo.image.width, height: geo.image.height, transform: `translate(${view.x}px, ${view.y}px) scale(${view.scale})` }
                : { visibility: 'hidden' }
            }
            onLoad={onLoad}
            onError={() => setMissing(true)}
          />
        )}
        <p id={`${id}-help`} className="dc-sr">
          {strings.editor.zoomHelp}
        </p>
      </div>
      {/* `aria-disabled`, not `disabled`: a button that reaches its limit keeps the focus (a disabled one drops it on the page, where Escape does nothing). */}
      <div className="dc-original__tools">
        <button type="button" className="dc-icon-button" aria-label={strings.editor.backToStructure} title={strings.editor.backToStructure} onClick={onClose}>
          <IconX size={18} />
        </button>
        <span className="dc-original__gap" aria-hidden="true" />
        <button type="button" className="dc-icon-button" aria-label={strings.editor.zoomIn} title={strings.editor.zoomIn} aria-disabled={atMax} onClick={() => !atMax && zoomBy(STEP)}>
          <IconZoomIn size={18} />
        </button>
        <button type="button" className="dc-icon-button" aria-label={strings.editor.zoomOut} title={strings.editor.zoomOut} aria-disabled={atFit} onClick={() => !atFit && zoomBy(1 / STEP)}>
          <IconZoomOut size={18} />
        </button>
        <button type="button" className="dc-icon-button" aria-label={strings.editor.zoomFit} title={strings.editor.zoomFit} aria-disabled={atFit} onClick={() => !atFit && fit()}>
          <IconFit size={17} />
        </button>
      </div>
    </div>
  );
}
