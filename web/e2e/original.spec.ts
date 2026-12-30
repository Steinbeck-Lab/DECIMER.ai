import { resolve } from 'node:path';
import { expect, type Page, type Route } from '@playwright/test';
import { test } from './returning';
import { editorPanel, fixtureImage, molfileText, tile, waitForCanvas, waitForEditor, watchProblems } from './helpers';

// The original crop, enlarged in the place of Ketcher's canvas (OriginalViewer). A user on an iPad reported that the
// strip above the editor showed the crop too small to read: on a narrow panel it is 80 to 120 px tall, so a 248 × 266 px
// crop showed at about a fifth of its size. Every crop here is that size (crop 1 of the mock, scaled and padded white),
// on the iPad of the report (1180 × 820, landscape), on a phone and on a wide screen, by touch. Reduced motion: the
// opening fade and the zoom's glide are off (the CSS honours it), so nothing is read in the middle of a transition.
const CROP = resolve(import.meta.dirname, 'fixtures/crop-248x266.png');
const NATURAL = { width: 248, height: 266 };
const OUT = 'test-results/screens';
const VIEWER = /^Original, page \d+, enlarged$/;

// `gain`: how many times taller the enlarged crop must be than in the strip. On a wide screen the crop is a column beside
// Ketcher, already shown at about its own size, so there it must only not get smaller.
const VIEWPORTS = [
  { name: 'ipad', viewport: { width: 1180, height: 820 }, gain: 3 },
  { name: 'phone', viewport: { width: 390, height: 844 }, gain: 3 },
  { name: 'desktop', viewport: { width: 1440, height: 900 }, gain: 1 },
] as const;

const serveCrop = (route: Route) => route.fulfill({ path: CROP, contentType: 'image/png' });

/** Uploads, waits for the results and opens result 1 in the panel (Ketcher may not have started yet). */
async function selectFirstResult(page: Page, crops: (route: Route) => Promise<void> = serveCrop) {
  await page.route('**/assets/crop*.png', crops);
  await page.goto('./?mockStepMs=150');
  await page.locator('input[type=file]').setInputFiles(fixtureImage('figure2.png'));
  await page.getByRole('list', { name: 'Recognised structures' }).waitFor({ timeout: 30_000 });
  await tile(page, 1).click();
}

/** Result 1 open, with its structure on Ketcher's canvas. */
async function openFirstResult(page: Page) {
  await selectFirstResult(page);
  await waitForEditor(page);
  await waitForCanvas(page);
}

const scaleOf = async (page: Page) => Number(await editorPanel(page).locator('.dc-original__img').getAttribute('data-scale'));

test.use({ hasTouch: true, reducedMotion: 'reduce' });

for (const { name, viewport, gain } of VIEWPORTS) {
  test.describe(`the enlarged original, ${name}`, () => {
    test.use({ viewport });

    test('shows the crop at least at its own size in the canvas box, zooms, and flips back to an untouched editor', async ({ page }) => {
      test.setTimeout(180_000);
      const problems = watchProblems(page);
      await openFirstResult(page);
      const panel = editorPanel(page);
      const canvas = page.locator('.dc-editor__canvas[data-active=true]');
      const canvasNode = await canvas.elementHandle();
      const canvasBox = await canvas.boundingBox();
      const molfile = await molfileText(page);
      const strip = await panel.locator('.dc-compare__img').boundingBox();
      expect(strip).not.toBeNull();

      // Open: the original takes the canvas's box, at the scale that fits it, which is at least the crop's own size.
      const toggle = panel.getByRole('button', { name: 'Enlarge the original' });
      await page.screenshot({ path: `${OUT}/original-closed-${name}.png` });
      await toggle.tap();
      const viewer = panel.getByRole('group', { name: VIEWER });
      await expect(viewer).toBeVisible();
      await expect(viewer).toBeFocused();
      await expect(panel.locator('.dc-original__img[data-scale]')).toBeVisible();
      const fit = await scaleOf(page);
      expect(fit).toBeGreaterThanOrEqual(1);
      const shown = await panel.locator('.dc-original__img').boundingBox();
      expect(shown!.height).toBeGreaterThanOrEqual(NATURAL.height - 0.5);
      expect(shown!.height).toBeGreaterThanOrEqual(gain * strip!.height);
      // The panel may have scrolled (a tap scrolls its target into view): compare boxes read at the same moment.
      const box = await panel.locator('.dc-original').boundingBox();
      const under = await canvas.boundingBox();
      expect(Math.abs(box!.x - under!.x)).toBeLessThan(1);
      expect(Math.abs(box!.y - under!.y)).toBeLessThan(1);
      expect(Math.abs(box!.width - under!.width)).toBeLessThan(1);
      expect(Math.abs(box!.height - under!.height)).toBeLessThan(1);
      await page.screenshot({ path: `${OUT}/original-open-${name}.png` });

      // Ketcher is still there, the same node at the same size, and out of reach under the original.
      expect(await canvasNode!.evaluate((el) => el.isConnected && el.hasAttribute('inert'))).toBe(true);
      expect(under!.width).toBeCloseTo(canvasBox!.width, 3);
      expect(under!.height).toBeCloseTo(canvasBox!.height, 3);

      // Two presses of zoom in: two and a quarter times the fit.
      await panel.getByRole('button', { name: 'Zoom in' }).tap();
      await panel.getByRole('button', { name: 'Zoom in' }).tap();
      await expect.poll(() => scaleOf(page)).toBeCloseTo(fit * 2.25, 2);
      await page.screenshot({ path: `${OUT}/original-zoomed-${name}.png` });
      await panel.getByRole('button', { name: 'Fit the whole picture' }).tap();
      await expect.poll(() => scaleOf(page)).toBeCloseTo(fit, 3);

      // Escape goes back to the structure (not out of the panel), with the focus on the strip for the next flip.
      await page.keyboard.press('Escape');
      await expect(viewer).toHaveCount(0);
      await expect(panel).toBeVisible();
      await expect(toggle).toBeFocused();
      expect(await canvasNode!.evaluate((el) => el.isConnected && !el.hasAttribute('inert'))).toBe(true);
      const after = await canvas.boundingBox();
      expect(after!.width).toBeCloseTo(canvasBox!.width, 3);
      expect(after!.height).toBeCloseTo(canvasBox!.height, 3);
      expect(await molfileText(page)).toBe(molfile);
      await expect(panel.getByText('Same as recognised')).toBeVisible();

      // The strip flips both ways, and a flip keeps the zoom: zoomed in, to the structure and back, still zoomed in.
      await toggle.tap();
      await expect(viewer).toBeVisible();
      await panel.getByRole('button', { name: 'Zoom in' }).tap();
      await panel.getByRole('button', { name: 'Zoom in' }).tap();
      await expect.poll(() => scaleOf(page)).toBeCloseTo(fit * 2.25, 2);
      await panel.getByRole('button', { name: 'Back to the structure' }).tap();
      await expect(viewer).toHaveCount(0);
      await toggle.tap();
      await expect(panel.locator('.dc-original__img[data-scale]')).toBeVisible();
      expect(await scaleOf(page)).toBeCloseTo(fit * 2.25, 2);
      await panel.getByRole('button', { name: 'Close the original' }).tap();
      await expect(viewer).toHaveCount(0);
      expect(problems).toEqual([]);
    });

    test('the next structure opens on its structure, not on the original', async ({ page }) => {
      test.setTimeout(180_000);
      await openFirstResult(page);
      const panel = editorPanel(page);
      await panel.getByRole('button', { name: 'Enlarge the original' }).tap();
      await expect(panel.getByRole('group', { name: VIEWER })).toBeVisible();
      await panel.getByRole('button', { name: 'Zoom in' }).tap();
      await panel.getByRole('button', { name: 'Next structure' }).tap();
      await expect(panel.getByRole('heading', { name: 'Editing 2' })).toBeVisible();
      await expect(panel.locator('.dc-original')).toHaveCount(0);
      // The next result's original opens at its fit: the zoom kept for the first one is the first one's.
      await panel.getByRole('button', { name: 'Enlarge the original' }).tap();
      await expect(panel.locator('.dc-original__img[data-scale]')).toBeVisible();
      await expect(panel.getByRole('button', { name: 'Fit the whole picture' })).toHaveAttribute('aria-disabled', 'true');
    });
  });
}

test.describe('the enlarged original, on the iPad', () => {
  test.use({ viewport: { width: 1180, height: 820 } });

  // Ketcher moves the focus into its canvas when it starts. The canvas is inert while the original covers it: opened
  // before Ketcher is ready, the original keeps the focus, and the structure still loads under it.
  test('opened before the editor has started, it keeps the focus, and the editor loads the structure under it', async ({ page }) => {
    test.setTimeout(180_000);
    const problems = watchProblems(page);
    await selectFirstResult(page);
    const panel = editorPanel(page);
    await panel.getByRole('button', { name: 'Enlarge the original' }).tap();
    const viewer = panel.getByRole('group', { name: VIEWER });
    await expect(viewer).toBeFocused();
    // Ketcher takes seconds to start; if it was quicker than the tap, the run says so instead of failing.
    if ((await page.locator('[data-testid=top-toolbar]').count()) > 0) {
      test.info().annotations.push({ type: 'note', description: 'Ketcher had started before the original opened' });
    }
    await waitForEditor(page);
    await expect(viewer).toBeFocused();
    await page.keyboard.press('Escape');
    await expect(viewer).toHaveCount(0);
    await waitForCanvas(page);
    await expect(panel.getByRole('button', { name: 'Enlarge the original' })).toBeFocused();
    expect(problems).toEqual([]);
  });

  // The panel decides what Escape closes: the original while it is open, wherever the focus is in the panel.
  test('Escape on the strip while the original is open closes the original, not the panel', async ({ page }) => {
    test.setTimeout(180_000);
    await openFirstResult(page);
    const panel = editorPanel(page);
    const toggle = panel.getByRole('button', { name: 'Enlarge the original' });
    await toggle.tap();
    await expect(panel.getByRole('group', { name: VIEWER })).toBeVisible();
    await panel.getByRole('button', { name: 'Back to the structure' }).focus();
    await page.keyboard.press('Escape');
    await expect(panel.locator('.dc-original')).toHaveCount(0);
    await expect(panel.getByRole('heading', { name: 'Editing 1' })).toBeVisible();
    await expect(toggle).toBeFocused();
  });

  // The strip's crop can fail after the original has opened (both load the same file). The original stays, says it has
  // no picture and keeps the focus; closing it puts the focus on the panel's heading, as the strip is no button now.
  test('a crop that fails after the original has opened leaves the focus in the panel', async ({ page }) => {
    test.setTimeout(180_000);
    const fail = (route: Route) => new Promise<void>((done) => setTimeout(() => void route.fulfill({ status: 404 }).then(done), 2500));
    await selectFirstResult(page, fail);
    const panel = editorPanel(page);
    await panel.getByRole('button', { name: 'Enlarge the original' }).tap();
    const viewer = panel.getByRole('group', { name: VIEWER });
    await expect(viewer).toBeFocused();
    await expect(viewer.getByText('No picture')).toBeVisible({ timeout: 10_000 });
    await expect(panel.locator('[data-crop-missing]').first()).toBeVisible();
    await expect(viewer).toBeFocused();
    await page.keyboard.press('Escape');
    await expect(viewer).toHaveCount(0);
    await expect(panel.getByRole('heading', { name: 'Editing 1' })).toBeFocused();
  });
});
