import { useFocusTrap } from '@mantine/hooks';
import type { Ketcher } from 'ketcher-core';
import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from 'react';
import { strings } from '../strings';
import type { Status } from '../state/model';
import { useAppState, useController, useResultViews } from '../state/react';
import { pageNumber, stepList, type ResultView } from '../state/selectors';
import { NoPicture } from '../ui/CropImage';
import { IconCheck, IconChevronLeft, IconChevronRight, IconEnlarge, IconFlag, IconShrink, IconX, PillIcon } from '../ui/icons';
import { nameHover, staleLabel, statusLabel } from '../ui/format';
import { KetcherPanel } from './KetcherPanel';
import { blockKeysWhileBusy } from './busyKeys';
import { keepShiftTabForFocus } from './focusKeys';
import { keepKetcherFixed } from './labels';
import { CopyButton } from './CopyButton';
import { Links } from './Links';
import { OriginalViewer } from './OriginalViewer';
import type { View } from './originalZoom';
import { StructureCode } from './StructureCode';
import { useEditorSession } from './useEditorSession';

const noSubscribe = () => () => undefined;

const LEGEND: Status[] = ['unchecked', 'review', 'notsure', 'edited', 'checked'];
const ORIGINAL_VIEWER = 'dc-original-viewer';

function focusTile(index: number | null): void {
  const tile = index === null ? null : document.querySelector<HTMLElement>(`[data-result-tile="${index}"]`);
  (tile ?? document.getElementById('main'))?.focus();
}

/** Names the controls of Ketcher's own markup that have none and takes its scroll arrows out of the tab order, from the moment the editor mounts and as it re-renders (labels.ts). */
function useKetcherFixes(host: React.RefObject<HTMLDivElement | null>, mounted: boolean) {
  useEffect(() => {
    const el = host.current;
    return el && mounted ? keepKetcherFixed(el) : undefined;
  }, [host, mounted]);
}

/** Tells Ketcher its canvas changed size (it only listens to the window), e.g. when the panel opens on another breakpoint. */
function useCanvasResizeKick(host: React.RefObject<HTMLDivElement | null>, enabled: boolean) {
  useEffect(() => {
    const el = host.current;
    if (!el || !enabled || typeof ResizeObserver === 'undefined') return;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const observer = new ResizeObserver(() => {
      clearTimeout(timer);
      timer = setTimeout(() => window.dispatchEvent(new Event('resize')), 120);
    });
    observer.observe(el);
    return () => {
      observer.disconnect();
      clearTimeout(timer);
    };
  }, [host, enabled]);
}

function Idle() {
  return (
    <div className="dc-editor__idle">
      <h2 className="dc-editor__idle-title">{strings.editor.idleTitle}</h2>
      <p>{strings.editor.idleBody}</p>
      <h3 className="dc-editor__legend-title">{strings.editor.legend}</h3>
      <ul className="dc-legend">
        {LEGEND.map((status) => (
          <li key={status} className="dc-legend__item">
            <span className="dc-dot" data-status={status} aria-hidden="true" />
            <span>
              <strong>{statusLabel(status)}.</strong> {strings.editor.legendItems[status]}
            </span>
          </li>
        ))}
      </ul>
    </div>
  );
}

/**
 * A structure the model cut off at its length limit says so right under its name (above the SMILES, which is the
 * cut-off text), as long as it is the model's: once the user has edited it, it is theirs and the note goes.
 */
export function IncompleteNote({ view }: { view: ResultView }) {
  if (!view.result.incomplete || view.modified) return null;
  return (
    <p className="dc-callout dc-incomplete" data-kind="problem" role="note">
      {strings.editor.reasons.incomplete}
    </p>
  );
}

/**
 * Why the result needs a look. The reasons about the recognition (low confidence, the classifier's
 * doubt) go once the user has acted on the result. The ones about the structure as it is now stay:
 * an invalid SMILES must be visible after an edit, and after "checked" too. While the server has not
 * answered an edit, nothing is known about the new structure, so none of those is shown.
 */
function Reasons({ view }: { view: ResultView }) {
  const unresolved = view.status === 'review' || view.status === 'notsure';
  const shown = view.reasons.filter((reason) => {
    // The cut-off note is under the name (`IncompleteNote`), not in this list.
    if (reason === 'incomplete') return false;
    if (reason === 'invalid' || reason === 'rgroup' || reason === 'cdkOnly') return !view.stale;
    return unresolved;
  });
  if (shown.length === 0) return null;
  const text = (reason: ResultView['reasons'][number]) =>
    reason === 'lowConfidence'
      ? strings.editor.reasons.lowConfidence(Math.round((view.result.confidence ?? 0) * 100))
      : strings.editor.reasons[reason];
  return (
    <ul className="dc-reasons">
      {shown.map((reason) => (
        <li
          key={reason}
          className="dc-callout"
          data-kind={reason === 'notStructure' || reason === 'invalid' ? 'problem' : 'warning'}
        >
          {text(reason)}
        </li>
      ))}
    </ul>
  );
}

/**
 * The one editor panel. A sticky column beside the figure on wide screens, a
 * full-screen sheet on phones (CSS only, so there is one DOM and one Ketcher).
 * It traps Tab while a structure is open and puts focus back on the structure's
 * tile when it closes. Ketcher mounts on the first selection and then stays
 * mounted (one editor per page): closing only hides it.
 */
export function EditorPanel({ visible, sheet }: { visible: boolean; sheet: boolean }) {
  const state = useAppState();
  const controller = useController();
  const views = useResultViews(state);
  const [ketcher, setKetcher] = useState<Ketcher | null>(null);
  const session = useEditorSession(ketcher);
  // The result whose structure is on the canvas once no swap is waiting; it follows the selection with a delay.
  const shownIndex = useSyncExternalStore(session ? session.subscribe : noSubscribe, () => session?.shownIndex ?? null);
  const canvasHost = useRef<HTMLDivElement>(null);
  const [reporting, setReporting] = useState(false);
  // The result whose structure Ketcher could not load; the header must not claim it while the canvas is empty.
  const [loadFailed, setLoadFailed] = useState<number | null>(null);
  // Ketcher moves focus to its hidden clipboard textarea when it starts and when a molecule loads.
  // Unless the user chose the canvas themselves, focus goes back to where they were in the panel.
  const chromeFocus = useRef<HTMLElement | null>(null);
  const canvasChosen = useRef(false);
  // The result whose original is enlarged in the canvas's place (OriginalViewer), and the crop that failed to load in
  // the strip (then there is no button to enlarge it). Each result opens on its structure: another selection puts the
  // canvas back.
  const [originalFor, setOriginalFor] = useState<number | null>(null);
  const [missingCrop, setMissingCrop] = useState<string | null>(null);
  const originalToggle = useRef<HTMLButtonElement>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  // Where each result's original was left, for the job it belongs to (a new job reuses result indexes): a flip back to
  // the original keeps its zoom.
  const [keptViews, setKeptViews] = useState<{ job: string | null; views: Record<number, View> }>({ job: null, views: {} });

  const selectedIndex = state.selected;
  const view = selectedIndex === null ? undefined : views.find((v) => v.index === selectedIndex);
  const open = visible && view !== undefined;
  const failedToLoad = view !== undefined && loadFailed === view.index;
  const trapRef = useFocusTrap(open);
  if (originalFor !== null && originalFor !== selectedIndex) setOriginalFor(null);
  const cropMissing = view !== undefined && missingCrop === view.result.cropUrl;
  // The original stays open if its crop fails while it is open: it says so itself and keeps the focus.
  const showOriginal = open && view !== undefined && originalFor === view.index;
  const keptView = (index: number) => (keptViews.job === state.jobId ? keptViews.views[index] : undefined);
  const keepView = (job: string | null, index: number, left: View | null) =>
    setKeptViews((kept) => {
      const views = kept.job === job ? kept.views : {};
      if (!left && !(index in views)) return kept.job === job ? kept : { job, views };
      const next = { ...views };
      if (left) next[index] = left;
      else delete next[index];
      return { job, views: next };
    });

  useKetcherFixes(canvasHost, state.editorMounted);
  useCanvasResizeKick(canvasHost, Boolean(ketcher));

  const inCanvas = (node: EventTarget | Element | null) =>
    node instanceof Element && canvasHost.current?.contains(node) === true;
  const settleFocus = () => {
    if (!canvasChosen.current && inCanvas(document.activeElement)) chromeFocus.current?.focus({ preventScroll: true });
  };

  // A new job reuses result indexes: forget the last job's baselines.
  useEffect(() => {
    void session?.forget();
  }, [session, state.jobId]);

  // Load a result into the editor (its edit, if it has one). Reads the store directly so typing, which
  // changes the edit on every keystroke, never reloads the canvas. The edit is looked up when the swap runs,
  // not now: the edit of the result being left reaches the store only during that swap.
  const loadResult = useCallback(
    (index: number) => {
      if (!session) return;
      const result = controller.store.getState().job?.results.find((r) => r.index === index);
      if (!result) return;
      session
        .load(result.index, result.molfile, () => controller.store.getState().edits[result.index]?.molfile ?? null)
        .then(() => setLoadFailed((failed) => (failed === index ? null : failed)))
        .catch(() => setLoadFailed(index));
    },
    [session, controller],
  );

  useEffect(() => {
    if (selectedIndex !== null) loadResult(selectedIndex);
  }, [loadResult, selectedIndex]);

  // The heading names the selected result at once; the canvas follows when its swaps have run (one per press of Next).
  // Until then it shows another structure, and what is drawn on it would be filed under the wrong number or lost in
  // the next swap, so it says it is busy (a veil over it, see editor.css, takes the pointer) and the keyboard does not
  // reach Ketcher. Not `inert`: that would drop on the page the focus Ketcher takes when it starts. A failed load has
  // its own overlay (and an empty canvas).
  const swapping = session !== null && view !== undefined && shownIndex !== view.index && !failedToLoad;

  const list = stepList(views, state.filter, selectedIndex, state.pageFilter);
  const position = view ? list.findIndex((v) => v.index === view.index) : -1;
  const previous = position > 0 ? list[position - 1] : undefined;
  const next = position >= 0 ? list[position + 1] : undefined;

  const onReady = (instance: Ketcher) => {
    setKetcher(instance);
    setTimeout(settleFocus, 200);
  };

  // Back to the structure: the focus goes to the strip that opened the original, so the next press flips again (to the
  // heading if the strip's crop failed meanwhile and it is no button now).
  const closeOriginal = () => {
    setOriginalFor(null);
    (originalToggle.current ?? heading.current)?.focus({ preventScroll: true });
  };

  const close = () => {
    const index = selectedIndex;
    controller.select(null);
    // Once React has hidden the panel, the tile can take focus back.
    requestAnimationFrame(() => focusTile(index));
  };

  // The capture phase of the canvas, before Ketcher's own listener: Shift+Tab is for focus (focusKeys.ts), and while the
  // canvas is busy the rest of the keyboard does not reach Ketcher (busyKeys.ts).
  const onCanvasKeyDownCapture = (event: React.KeyboardEvent<HTMLElement>) => {
    keepShiftTabForFocus(event);
    if (swapping) blockKeysWhileBusy(event);
  };

  const onKeyDown = (event: React.KeyboardEvent<HTMLElement>) => {
    // Escape belongs to Ketcher while the canvas has focus (it cancels a tool). Elsewhere it closes the enlarged original
    // if it is open (wherever the focus is: the original, its buttons, the strip), else the panel.
    if (event.key !== 'Escape' || (event.target as Element).closest('.dc-editor__canvas')) return;
    event.stopPropagation();
    if (showOriginal) closeOriginal();
    else close();
  };

  const reset = async () => {
    if (!view) return;
    // The canvas goes back first, so an edit still waiting in the debounce cannot come back after the reset.
    await session?.reset(view.index, view.result.molfile);
    controller.reset(view.index);
  };

  const report = async () => {
    if (!view) return;
    setReporting(true);
    try {
      await controller.report(view.index);
    } finally {
      setReporting(false);
    }
  };

  return (
    <aside
      ref={trapRef}
      className="dc-editor"
      // A column beside the figure on wide screens; a modal sheet below 900 px. The page behind the sheet is inert (App).
      role={sheet ? 'dialog' : undefined}
      aria-modal={sheet && open ? true : undefined}
      aria-label={strings.editor.region}
      data-open={open}
      // display:none would collapse Ketcher's canvas, so a closed panel is moved away by CSS instead.
      data-hidden={!visible}
      onKeyDown={onKeyDown}
      onFocusCapture={(event) => {
        if (!inCanvas(event.target)) {
          chromeFocus.current = event.target as HTMLElement;
          canvasChosen.current = false;
        }
      }}
      onPointerDownCapture={(event) => {
        if (inCanvas(event.target)) canvasChosen.current = true;
      }}
    >
      {/* Everything above the actions scrolls in its own box if the window is too short for it; the actions below it do not. */}
      <div className="dc-editor__main">
        {!view && <Idle />}

        {view && (
          <header className="dc-editor__head">
            <h2 ref={heading} className="dc-editor__number" tabIndex={-1} data-autofocus aria-label={failedToLoad ? strings.editor.loadFailedHeading(view.number) : `${strings.editor.editing} ${view.number}`}>
              {strings.editor.result(view.number)}
            </h2>
            <span className="dc-status" data-status={view.status}>
              <span className="dc-dot" data-status={view.status} aria-hidden="true" />
              {statusLabel(view.status)}
            </span>
            <span className="dc-editor__editing" aria-hidden="true" data-failed={failedToLoad}>
              {failedToLoad ? strings.editor.loadFailedShort : strings.editor.editing}
            </span>
            <span className="dc-editor__position">{strings.editor.position(position + 1, list.length)}</span>
            <div className="dc-editor__nav">
              <button
                type="button"
                className="dc-icon-button"
                aria-label={strings.editor.previous}
                title={strings.editor.previous}
                disabled={!previous}
                onClick={() => previous && controller.select(previous.index)}
              >
                <IconChevronLeft size={18} />
              </button>
              <button
                type="button"
                className="dc-icon-button"
                aria-label={strings.editor.next}
                title={strings.editor.next}
                disabled={!next}
                onClick={() => next && controller.select(next.index)}
              >
                <IconChevronRight size={18} />
              </button>
              <button
                type="button"
                className="dc-icon-button"
                aria-label={strings.editor.close}
                title={strings.editor.close}
                onClick={close}
              >
                <IconX size={18} />
              </button>
            </div>
          </header>
        )}

        {/* The comparison row: the original crop on the left, Ketcher on the right at the same height (the crop above it where
            the panel is narrow). The canvas keeps its place in the tree whatever the crop does, so Ketcher is never remounted.
            The crop is a button: it enlarges the original in the canvas's place (same box, so the two can be flipped and
            compared), and a second press flips back. Ketcher stays mounted and the same size under it, inert. */}
        <div className="dc-editor__compare" data-active={view !== undefined}>
          {view && (
            <figure className="dc-compare__crop" data-expanded={showOriginal}>
              {cropMissing ? (
                <NoPicture className="dc-compare__img" />
              ) : (
                <button
                  ref={originalToggle}
                  type="button"
                  className="dc-compare__toggle"
                  aria-expanded={showOriginal}
                  aria-controls={showOriginal ? ORIGINAL_VIEWER : undefined}
                  onClick={() => (showOriginal ? closeOriginal() : setOriginalFor(view.index))}
                >
                  <img className="dc-compare__img" src={view.result.cropUrl} alt="" onError={() => setMissingCrop(view.result.cropUrl)} />
                  <span className="dc-compare__action">
                    {showOriginal ? <IconShrink size={14} /> : <IconEnlarge size={14} />}
                    {showOriginal ? strings.editor.backToStructure : strings.editor.enlargeOriginal}
                  </span>
                </button>
              )}
              <figcaption>{strings.editor.original(pageNumber(view))}</figcaption>
            </figure>
          )}
          <div
            ref={canvasHost}
            className="dc-editor__canvas"
            data-active={open}
            role="group"
            aria-label={strings.editor.canvasLabel}
            aria-busy={swapping}
            inert={showOriginal}
            onKeyDownCapture={onCanvasKeyDownCapture}
          >
            {state.editorMounted && <KetcherPanel onReady={onReady} />}
            {view && failedToLoad && (
              <div className="dc-editor__load-error" role="alert">
                <p>{strings.editor.loadFailed}</p>
                <button type="button" className="dc-pill dc-pill--small dc-pill--ink" onClick={() => loadResult(view.index)}>
                  {strings.editor.retryLoad}
                </button>
              </div>
            )}
          </div>
          {view && showOriginal && (
            <OriginalViewer
              key={view.index}
              id={ORIGINAL_VIEWER}
              src={view.result.cropUrl}
              page={pageNumber(view)}
              onClose={closeOriginal}
              initialView={keptView(view.index)}
              onLeave={(left) => keepView(state.jobId, view.index, left)}
            />
          )}
        </div>

        {view && (
          <div className="dc-editor__body">
            <Reasons view={view} />

            <div className="dc-facts">
              <dl className="dc-fact dc-fact--text">
                <dt className="dc-sr">{strings.editor.name}</dt>
                <dd>
                  {view.stale ? (
                    <span className="dc-fact__value" data-empty="true">
                      {staleLabel(view.validating)}
                    </span>
                  ) : (
                    <>
                      <span className="dc-fact__value" data-empty={view.name === null}>
                        {view.name ?? strings.tile.noName}
                      </span>
                      {view.name &&
                        nameHover(view.name, view.nameTier, view.nameVerified).map((line) => (
                          <span key={line} className="dc-fact__tier">
                            {line}
                          </span>
                        ))}
                      {view.name && <CopyButton value={view.name} label={strings.editor.copyName} />}
                    </>
                  )}
                </dd>
                <dt className="dc-sr">{strings.editor.change}</dt>
                <dd>
                  <span className="dc-fact__value">
                    {view.modified ? strings.editor.changeEdited : strings.editor.changeNone}
                  </span>
                </dd>
              </dl>
            </div>

            <IncompleteNote view={view} />
            <StructureCode view={view} />
          </div>
        )}

      </div>

      {view && (
        <div className="dc-editor__foot">
          <div className="dc-actions">
            <button
              type="button"
              className="dc-pill dc-pill--ink dc-editor__check"
              aria-pressed={view.checked}
              onClick={() => controller.setChecked(view.index, !view.checked)}
            >
              {view.checked ? strings.editor.undoChecked : strings.editor.markChecked}
              <PillIcon>
                <IconCheck size={17} strokeWidth={2.2} />
              </PillIcon>
            </button>
            <button
              type="button"
              className="dc-pill dc-pill--quiet"
              onClick={() => void reset()}
              disabled={!view.modified}
              title={strings.editor.resetHint}
            >
              {strings.editor.reset}
            </button>
          </div>

          <div className="dc-followups">
            <Links key={view.index} inchikey={view.valid ? view.inchikey : ''} stale={view.stale} />
            {state.reported[view.index] ? (
              <p className="dc-thanks" role="status">
                {strings.editor.reported}
              </p>
            ) : (
              <button
                type="button"
                className="dc-link dc-link--button"
                onClick={() => void report()}
                disabled={reporting}
              >
                <IconFlag size={14} />
                {reporting ? strings.editor.reporting : strings.editor.report}
              </button>
            )}
          </div>
        </div>
      )}
    </aside>
  );
}
