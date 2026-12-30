import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';
import { fitScale } from './originalZoom';
import { OriginalViewer } from './OriginalViewer';

// jsdom lays nothing out: the stage gets the size the iPad gives it, the picture the size of the crop in the report.
const STAGE = { width: 464, height: 300 };
const CROP = { width: 248, height: 266 };
const FIT = fitScale(CROP, STAGE);

beforeEach(() => {
  vi.spyOn(HTMLElement.prototype, 'clientWidth', 'get').mockImplementation(function (this: HTMLElement) {
    return this.classList.contains('dc-original__stage') ? STAGE.width : 0;
  });
  vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockImplementation(function (this: HTMLElement) {
    return this.classList.contains('dc-original__stage') ? STAGE.height : 0;
  });
  vi.spyOn(HTMLImageElement.prototype, 'naturalWidth', 'get').mockReturnValue(CROP.width);
  vi.spyOn(HTMLImageElement.prototype, 'naturalHeight', 'get').mockReturnValue(CROP.height);
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

function open(onClose = () => {}) {
  const utils = render(<OriginalViewer id="viewer" src="/crop.png" page={1} onClose={onClose} />);
  const image = utils.container.querySelector('img')!;
  fireEvent.load(image);
  return { ...utils, image };
}

const scaleOf = (image: HTMLImageElement) => Number(image.dataset.scale);

test('fits the crop in the stage once it has loaded, larger than it was in the strip', () => {
  const { image } = open();
  expect(image.getAttribute('src')).toBe('/crop.png');
  expect(scaleOf(image)).toBeCloseTo(FIT, 3);
  expect(FIT).toBeGreaterThanOrEqual(1);
});

test('takes the focus when it opens, so the keyboard reaches it', () => {
  open();
  expect(document.activeElement).toBe(screen.getByRole('group', { name: 'Original, page 1, enlarged' }));
});

test('zooms in and out by steps, and goes back to the fit', () => {
  const { image } = open();
  const zoomIn = screen.getByRole('button', { name: 'Zoom in' });
  const zoomOut = screen.getByRole('button', { name: 'Zoom out' });
  const fit = screen.getByRole('button', { name: 'Fit the whole picture' });
  expect(zoomOut.getAttribute('aria-disabled')).toBe('true');
  fireEvent.click(zoomOut);
  expect(scaleOf(image)).toBeCloseTo(FIT, 3);
  fireEvent.click(zoomIn);
  fireEvent.click(zoomIn);
  expect(scaleOf(image)).toBeCloseTo(FIT * 2.25, 3);
  fireEvent.click(zoomOut);
  expect(scaleOf(image)).toBeCloseTo(FIT * 1.5, 3);
  fireEvent.click(fit);
  expect(scaleOf(image)).toBeCloseTo(FIT, 3);
});

test('stops zooming in at the largest scale', () => {
  const { image } = open();
  const zoomIn = screen.getByRole('button', { name: 'Zoom in' });
  for (let i = 0; i < 10; i++) fireEvent.click(zoomIn);
  expect(scaleOf(image)).toBeCloseTo(Math.max(4 * FIT, 4), 3);
  expect(zoomIn.getAttribute('aria-disabled')).toBe('true');
});

test('a button at its limit stays focusable, so the focus is not dropped on the page', () => {
  open();
  const zoomIn = screen.getByRole('button', { name: 'Zoom in' });
  const fit = screen.getByRole('button', { name: 'Fit the whole picture' });
  fireEvent.click(zoomIn);
  fit.focus();
  fireEvent.click(fit);
  expect(fit.getAttribute('aria-disabled')).toBe('true');
  expect(fit).toHaveProperty('disabled', false);
  expect(document.activeElement).toBe(fit);
});

test('the keyboard zooms too: plus, minus and zero', () => {
  const { image } = open();
  const stage = screen.getByRole('group', { name: 'Original, page 1, enlarged' });
  fireEvent.keyDown(stage, { key: '+' });
  expect(scaleOf(image)).toBeCloseTo(FIT * 1.5, 3);
  fireEvent.keyDown(stage, { key: '-' });
  expect(scaleOf(image)).toBeCloseTo(FIT, 3);
  fireEvent.keyDown(stage, { key: '+' });
  fireEvent.keyDown(stage, { key: '0' });
  expect(scaleOf(image)).toBeCloseTo(FIT, 3);
});

test('a drag moves a zoomed picture', () => {
  const { image } = open();
  const stage = screen.getByRole('group', { name: 'Original, page 1, enlarged' });
  fireEvent.click(screen.getByRole('button', { name: 'Zoom in' }));
  fireEvent.click(screen.getByRole('button', { name: 'Zoom in' }));
  const before = image.style.transform;
  act(() => {
    stage.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true, pointerId: 1, clientX: 200, clientY: 150 }));
    stage.dispatchEvent(new PointerEvent('pointermove', { bubbles: true, pointerId: 1, clientX: 170, clientY: 120 }));
    stage.dispatchEvent(new PointerEvent('pointerup', { bubbles: true, pointerId: 1, clientX: 170, clientY: 120 }));
  });
  expect(image.style.transform).not.toBe(before);
  expect(scaleOf(image)).toBeCloseTo(FIT * 2.25, 3);
});

test('"Close the original" closes it', () => {
  const onClose = vi.fn();
  open(onClose);
  fireEvent.click(screen.getByRole('button', { name: 'Close the original' }));
  expect(onClose).toHaveBeenCalledTimes(1);
});

test('a crop that fails to load says so, and nothing can be zoomed', () => {
  const { container } = render(<OriginalViewer id="viewer" src="/gone.png" page={1} onClose={() => {}} />);
  fireEvent.error(container.querySelector('img')!);
  expect(container.querySelector('img')).toBeNull();
  expect(screen.getByText('No picture')).toBeTruthy();
  expect(screen.getByRole('button', { name: 'Zoom in' }).getAttribute('aria-disabled')).toBe('true');
});

test('opens at the view it was left at, so a flip back to the original keeps the zoom', () => {
  const left = { scale: FIT * 2.25, x: -100, y: -60 }; // inside the edges: x from 464 - 248 × scale (about -115) to 0
  const { container } = render(<OriginalViewer id="viewer" src="/crop.png" page={1} onClose={() => {}} initialView={left} />);
  const image = container.querySelector('img')!;
  fireEvent.load(image);
  expect(scaleOf(image)).toBeCloseTo(FIT * 2.25, 3);
  expect(image.style.transform).toBe(`translate(-100px, -60px) scale(${FIT * 2.25})`);
});

test('tells its owner the view it was left at when it closes, and nothing when it was at the fit', () => {
  const left: unknown[] = [];
  const first = render(<OriginalViewer id="viewer" src="/crop.png" page={1} onClose={() => {}} onLeave={(v) => left.push(v)} />);
  fireEvent.load(first.container.querySelector('img')!);
  fireEvent.click(screen.getByRole('button', { name: 'Zoom in' }));
  fireEvent.click(screen.getByRole('button', { name: 'Zoom in' }));
  first.unmount();
  expect(left).toHaveLength(1);
  expect((left[0] as { scale: number }).scale).toBeCloseTo(FIT * 2.25, 3);

  const second = render(<OriginalViewer id="viewer" src="/crop.png" page={1} onClose={() => {}} onLeave={(v) => left.push(v)} />);
  fireEvent.load(second.container.querySelector('img')!);
  second.unmount();
  expect(left[1]).toBeNull();
});

test('leaves the browser its own shortcuts: with Ctrl, Cmd or Alt held, the keys are not taken', () => {
  const { image } = open();
  const stage = screen.getByRole('group', { name: 'Original, page 1, enlarged' });
  // fireEvent returns false when the handler called preventDefault.
  expect(fireEvent.keyDown(stage, { key: '+', ctrlKey: true })).toBe(true);
  expect(fireEvent.keyDown(stage, { key: '=', metaKey: true })).toBe(true);
  expect(fireEvent.keyDown(stage, { key: 'ArrowLeft', altKey: true })).toBe(true);
  expect(scaleOf(image)).toBeCloseTo(FIT, 3);
  expect(fireEvent.keyDown(stage, { key: '+' })).toBe(false);
  expect(scaleOf(image)).toBeCloseTo(FIT * 1.5, 3);
});

test('closed before its picture has loaded, it reports nothing, so a kept zoom is not erased', () => {
  const onLeave = vi.fn();
  const { unmount } = render(<OriginalViewer id="viewer" src="/crop.png" page={1} onClose={() => {}} onLeave={onLeave} />);
  unmount();
  expect(onLeave).not.toHaveBeenCalled();
});
