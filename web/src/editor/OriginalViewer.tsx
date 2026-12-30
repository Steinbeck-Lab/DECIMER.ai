import { useEffect, useEffectEvent, useRef, useState } from 'react';
import { strings } from '../strings';
import { NoPicture } from '../ui/CropImage';
import { IconFit, IconX, IconZoomIn, IconZoomOut } from '../ui/icons';
import { STEP, clampView, fitView, isFit, limits, panBy, pinch, toggleZoom, zoomAt, type Point, type Size, type View } from './originalZoom';

interface Props {
  /** For the strip's `aria-controls`. */
  id: string;
  src: string;
  page: number;
  /** The close button. (Escape and the strip's second press are the panel's: EditorPanel.) */
  onClose: () => void;
  /** Where this result's original was left (`onLeave`): a flip back to the original keeps its zoom. */
  initialView?: View;
  /** When it closes after its picture has loaded, for whatever reason: the view it was left at, or null at the fit. */
  onLeave?: (view: View | null) => void;
}

/** A tap that moved less than this (CSS px) is a tap, not a drag; a second one this close and this soon is a double tap. */
const TAP_SLOP = 8;
const DOUBLE_TAP_MS = 320;
const DOUBLE_TAP_REACH = 28;
/** The arrow keys move the picture this far. */
const KEY_PAN = 48;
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

const toLocal = (rect: DOMRect, event: { clientX: number; clientY: number }): Point => ({
  x: event.clientX - rect.left,
  y: event.clientY - rect.top,
});

/** The same geometry when the view did not move (a drag at the fit, against an edge, at a zoom limit): no re-render. */
function withView(g: Geometry, view: View): Geometry {
  return view.scale === g.view.scale && view.x === g.view.x && view.y === g.view.y ? g : { ...g, view };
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
  // A zoom from a button, a key or a double tap glides (editor.css); a pinch, a drag or the wheel follows the input.
  const [gliding, setGliding] = useState(false);
  const pointers = useRef(new Map<number, Point>());
  // Where the stage is on the page, read once when a gesture starts, not on every move.
  const stageRect = useRef<DOMRect | null>(null);
  const travelled = useRef(0);
  const lastTap = useRef<{ at: number; point: Point } | null>(null);
  const loaded = geo !== null;

  // Closed (or another result selected): tell the owner where it was left. Not before the picture has loaded, so a kept
  // zoom survives a close that comes first (and StrictMode's trial unmount).
  const reportLeave = useEffectEvent(() => {
    if (geo) onLeave?.(isFit(geo.view, geo.image, geo.stage) ? null : geo.view);
  });
  useEffect(() => () => reportLeave(), []);

  // Open with the focus here, so the keys and a screen reader start in the picture.
  useEffect(() => {
    stageRef.current?.focus({ preventScroll: true });
  }, []);

  // The window or the panel changed size: a fitted picture fits again, a zoomed one keeps its scale inside the new edges.
  useEffect(() => {
    const el = stageRef.current;
    if (!el || !loaded || typeof ResizeObserver === 'undefined') return;
    const observer = new ResizeObserver(() => {
      const stage = sizeOf(el);
      setGliding(false);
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
      const point = toLocal(el.getBoundingClientRect(), event);
      const factor = Math.exp(-event.deltaY * (event.ctrlKey ? 0.01 : 0.0015));
      setGliding(false);
      setGeo((g) => g && withView(g, zoomAt(g.view, factor, point, g.image, g.stage)));
    };
    el.addEventListener('wheel', onWheel, { passive: false });
    return () => el.removeEventListener('wheel', onWheel);
  }, [loaded]);

  const change = (next: (g: Geometry) => View, glide: boolean) => {
    setGliding(glide);
    setGeo((g) => g && withView(g, next(g)));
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
    stageRect.current = event.currentTarget.getBoundingClientRect();
    pointers.current.set(event.pointerId, toLocal(stageRect.current, event));
    // A second finger makes it a pinch: its release is never a tap.
    travelled.current = pointers.current.size > 1 ? Infinity : 0;
    setGliding(false);
  };

  const onPointerMove = (event: React.PointerEvent<HTMLDivElement>) => {
    const map = pointers.current;
    const previous = map.get(event.pointerId);
    if (!previous || !stageRect.current) return;
    const next = toLocal(stageRect.current, event);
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
    // Ctrl, Cmd and Alt keys are the browser's (page zoom, back and forward), never the picture's.
    if (event.ctrlKey || event.metaKey || event.altKey) return;
    const move = KEY_MOVES[event.key];
    if (event.key === '+' || event.key === '=') zoomBy(STEP);
    else if (event.key === '-' || event.key === '_') zoomBy(1 / STEP);
    else if (event.key === '0') fit();
    else if (move) change((g) => panBy(g.view, move[0], move[1], g.image, g.stage), true);
    else return;
    event.preventDefault();
  };

  const atFit = !geo || isFit(geo.view, geo.image, geo.stage);
  const atMax = !geo || geo.view.scale >= limits(geo.image, geo.stage).max * 0.999;

  return (
    <div id={id} className="dc-original">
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
          <NoPicture className="dc-original__none" />
        ) : (
          <img
            className="dc-original__img"
            src={src}
            alt=""
            draggable={false}
            data-scale={geo ? geo.view.scale.toFixed(4) : undefined}
            data-glide={gliding}
            style={
              geo
                ? {
                    width: geo.image.width,
                    height: geo.image.height,
                    transform: `translate(${geo.view.x}px, ${geo.view.y}px) scale(${geo.view.scale})`,
                  }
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
      {/* `aria-disabled`, not `disabled`: a button that reaches its limit keeps the focus (a disabled one drops it on the page). */}
      <div className="dc-original__tools">
        <button type="button" className="dc-icon-button" aria-label={strings.editor.closeOriginal} title={strings.editor.closeOriginal} onClick={onClose}>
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
