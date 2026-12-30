import { resolve } from 'node:path';
import { expect, type Page } from '@playwright/test';
import { test } from './returning';
import { editorPanel, fixtureImage, tile, waitForCanvas, waitForEditor, watchProblems } from './helpers';

// The original crop, enlarged in the place of Ketcher's canvas (OriginalViewer). A user on an iPad reported that the
// strip above the editor showed the crop too small to read: on a narrow panel it is 80 to 120 px tall, so a 248 × 266 px
// crop showed at about a fifth of its size. Every crop here is that size (crop 1 of the mock, scaled and padded white),
// on the iPad of the report (1180 × 820, landscape) and on a phone, both by touch.
const CROP = resolve(import.meta.dirname, 'fixtures/crop-248x266.png');
const NATURAL = { width: 248, height: 266 };
const OUT = 'test-results/screens';

// `gain`: how many times taller the enlarged crop must be than in the strip. On a wide screen the crop is a column beside
// Ketcher, already shown at about its own size, so there it must only not get smaller.
const VIEWPORTS = [
  { name: 'ipad', viewport: { width: 1180, height: 820 }, gain: 3 },
  { name: 'phone', viewport: { width: 390, height: 844 }, gain: 3 },
  { name: 'desktop', viewport: { width: 1440, height: 900 }, gain: 1 },
] as const;

async function openFirstResult(page: Page) {
  await page.route('**/assets/crop*.png', (route) => route.fulfill({ path: CROP, contentType: 'image/png' }));
  await page.goto('./?mockStepMs=150');
  await page.locator('input[type=file]').setInputFiles(fixtureImage('figure2.png'));
  await page.getByRole('list', { name: 'Recognised structures' }).waitFor({ timeout: 30_000 });
  await tile(page, 1).click();
  await waitForEditor(page);
  await waitForCanvas(page);
}

/** The molfile the panel shows (the store's: the edit if there is one). */
async function molfileText(page: Page) {
  const details = editorPanel(page).locator('details.dc-molfile');
  if (!(await details.evaluate((el) => (el as HTMLDetailsElement).open))) await details.locator('summary').click();
  return (await details.locator('pre').textContent()) ?? '';
}

const scaleOf = async (page: Page) => Number(await editorPanel(page).locator('.dc-original__img').getAttribute('data-scale'));

for (const { name, viewport, gain } of VIEWPORTS) {
  test.describe(`the enlarged original, ${name}`, () => {
    test.use({ viewport, hasTouch: true });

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
      // (Reading the molfile scrolled the panel down; back to the top, as a user who has just opened the result sees it.)
      await panel.locator('.dc-editor__main').evaluate((el) => el.scrollTo(0, 0));
      const toggle = panel.getByRole('button', { name: 'Enlarge the original' });
      await page.screenshot({ path: `${OUT}/original-closed-${name}.png` });
      await toggle.tap();
      const viewer = panel.getByRole('group', { name: /^Original, page \d+, enlarged$/ });
      await expect(viewer).toBeVisible();
      await expect(viewer).toBeFocused();
      await expect(panel.locator('.dc-original__img[data-scale]')).toBeVisible();
      await page.waitForTimeout(300); // the opening fade
      const fit = await scaleOf(page);
      expect(fit).toBeGreaterThanOrEqual(1);
      const shown = await panel.locator('.dc-original__img').boundingBox();
      expect(shown!.height).toBeGreaterThanOrEqual(NATURAL.height - 0.5);
      expect(shown!.height).toBeGreaterThanOrEqual(gain * strip!.height);
      // The panel may have scrolled (the tap scrolls the strip into view): compare boxes read at the same moment.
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
      await page.waitForTimeout(300); // the glide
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
      await panel.getByRole('button', { name: 'Back to the structure' }).first().tap();
      await expect(viewer).toHaveCount(0);
      await toggle.tap();
      await expect(panel.locator('.dc-original__img[data-scale]')).toBeVisible();
      expect(await scaleOf(page)).toBeCloseTo(fit * 2.25, 2);
      await panel.getByRole('button', { name: 'Back to the structure' }).first().tap();
      await expect(viewer).toHaveCount(0);
      expect(problems).toEqual([]);
    });

    test('the next structure opens on its structure, not on the original', async ({ page }) => {
      test.setTimeout(180_000);
      await openFirstResult(page);
      const panel = editorPanel(page);
      await panel.getByRole('button', { name: 'Enlarge the original' }).tap();
      await expect(panel.getByRole('group', { name: /^Original, page \d+, enlarged$/ })).toBeVisible();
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

// Ketcher moves the focus into its canvas when it starts. The canvas is inert while the original covers it: opened before
// Ketcher is ready, the original keeps the focus, and the structure still loads under it.
test.describe('the enlarged original, opened before the editor has started', () => {
  test.use({ viewport: { width: 1180, height: 820 }, hasTouch: true });

  test('keeps the focus, and the editor loads the structure under it', async ({ page }) => {
    test.setTimeout(180_000);
    const problems = watchProblems(page);
    await page.route('**/assets/crop*.png', (route) => route.fulfill({ path: CROP, contentType: 'image/png' }));
    await page.goto('./?mockStepMs=150');
    await page.locator('input[type=file]').setInputFiles(fixtureImage('figure2.png'));
    await page.getByRole('list', { name: 'Recognised structures' }).waitFor({ timeout: 30_000 });
    await tile(page, 1).click();
    const panel = editorPanel(page);
    await panel.getByRole('button', { name: 'Enlarge the original' }).tap();
    const viewer = panel.getByRole('group', { name: /^Original, page \d+, enlarged$/ });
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
});
