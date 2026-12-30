import type { ApiErrorCode, Job, RecognitionModel, ValidateResponse } from '../api/contract';
import type { FileKind, SelectionError } from '../upload/files';

export type Phase = 'empty' | 'working' | 'results' | 'failed';
export type Filter = 'all' | 'review' | 'edited';

/** What the user sees for one result. One status per result, by priority: checked, edited, not sure, review, unchecked. */
export type Status = 'checked' | 'edited' | 'review' | 'notsure' | 'unchecked';

export type Problem =
  | { kind: 'selection'; error: SelectionError }
  | { kind: 'api'; code: ApiErrorCode; /** `detail.message` from the server, if any. */ message: string | null };

/**
 * Why the job screen ended. `connection`: the page gave up asking, the job itself may be fine (it can be picked up
 * again). `job`: the server says the job failed. `expired`: the server no longer has it. Neither of the last two
 * can be resumed.
 */
export type Failure = { kind: 'job'; message: string | null } | { kind: 'connection' } | { kind: 'expired' };

export interface SourceFile {
  name: string;
  size: number;
  /** A PDF or an image (an upload is one or the other): it decides what the job's pages and limits mean. */
  kind: FileKind;
  /** Object URL of an image preview (pasted or uploaded images only). */
  previewUrl?: string;
}

/** The values the server recomputes after an edit. */
export type Derived = ValidateResponse;

/** What the user changed on one result. Only touched results have an entry. */
export interface EditEntry {
  /** The edited molfile, null when the result was only marked as checked. */
  molfile: string | null;
  modified: boolean;
  checked: boolean;
  /** Server values for `molfile`; null until the first validate answer. */
  derived: Derived | null;
  validating: boolean;
  validationFailed: boolean;
}

export interface Notice {
  id: number;
  kind: 'info' | 'error';
  text: string;
}

export interface State {
  phase: Phase;
  /** The model the next upload asks for (the upload screen's switch); kept across uploads. */
  model: RecognitionModel;
  /** Shown on the empty screen: why the last upload was refused. */
  problem: Problem | null;
  failure: Failure | null;
  sources: SourceFile[];
  startedAt: number | null;
  jobId: string | null;
  job: Job | null;
  /** Keyed by Result.index. */
  edits: Record<number, EditEntry>;
  /** Result.index of the structure open in the editor. */
  selected: number | null;
  /**
   * The editor has been opened once. It then stays mounted for the life of the
   * page, because Ketcher's workers cannot be destroyed (Ketcher #4657), and two editors would share one Indigo worker (Ketcher #12200).
   */
  editorMounted: boolean;
  filter: Filter;
  /** The page (0-based) the results are narrowed to, with the filter: null shows every page. */
  pageFilter: number | null;
  /** Results whose problem report was sent. */
  reported: Record<number, boolean>;
  /** An export is running. Both Download menus are off until it ends. */
  exporting: boolean;
  notice: Notice | null;
}

export const initialState: State = {
  phase: 'empty',
  model: 'v3',
  problem: null,
  failure: null,
  sources: [],
  startedAt: null,
  jobId: null,
  job: null,
  edits: {},
  selected: null,
  editorMounted: false,
  filter: 'all',
  pageFilter: null,
  reported: {},
  exporting: false,
  notice: null,
};
