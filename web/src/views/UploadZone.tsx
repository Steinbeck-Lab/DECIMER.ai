import { useId } from 'react';
import { useDropzone } from 'react-dropzone';
import { strings } from '../strings';
import { ACCEPT } from '../upload/files';
import { describeProblem } from '../upload/problems';
import type { RecognitionModel } from '../api/contract';
import type { Problem } from '../state/model';
import { IconArrowUp, PillIcon } from '../ui/icons';
import { InspectionFrame } from '../ui/InspectionFrame';

function ProblemNotice({ problem }: { problem: Problem }) {
  const { text, detail } = describeProblem(problem);
  return (
    <p className="dc-callout" data-kind="problem" role="alert">
      {text}
      {detail && <span className="dc-callout__detail">{detail}</span>}
    </p>
  );
}

/** Is this a Mac (or an iPad or iPhone with a keyboard)? Decides which paste shortcut the pill names. */
function isMacLike(): boolean {
  if (typeof navigator === 'undefined') return false;
  const platform = (navigator as Navigator & { userAgentData?: { platform?: string } }).userAgentData?.platform ?? navigator.platform ?? '';
  return /mac|iphone|ipad|ipod/i.test(platform || navigator.userAgent);
}

interface Props {
  onFiles: (files: File[]) => void;
  /** The model the next upload asks for, and how the switch changes it. */
  model: RecognitionModel;
  onModel: (model: RecognitionModel) => void;
  problem: Problem | null;
}

/**
 * The one drop / browse / paste target. The whole area takes a drop or a click;
 * the button inside is the keyboard way in (Enter or Space press it, and the
 * click opens the picker). Paste is handled at document level (usePasteToUpload),
 * so react-dropzone's own paste handling is off to avoid a second submit.
 *
 * Around the pill, the inspection frame: a copper rectangle 7 px out with four corner handles, a "Drop zone"
 * label, page guides that stop at uneven lengths, and two dimension lines (the accepted formats along the width,
 * the size limit along the height). All of it is decoration (hidden from assistive technology) and is
 * drawn in about a second on load by home.css; the facts it prints are also in the sentence the button is
 * described by.
 */
export function UploadZone({ onFiles, problem, model, onModel }: Props) {
  const { getRootProps, getInputProps, isDragActive } = useDropzone({
    accept: ACCEPT,
    multiple: true,
    noKeyboard: true,
    noPaste: true,
    // Files the picker's filter turned away still go to our own check, which names them.
    onDrop: (accepted, rejections) => onFiles([...accepted, ...rejections.map((r) => r.file)]),
  });
  const mac = isMacLike();
  const factsId = useId();
  const modelHintId = useId();

  return (
    <div className="dc-upload">
      <div {...getRootProps({ className: 'dc-drop', 'data-active': isDragActive ? 'true' : 'false' })}>
        <input {...getInputProps({ 'aria-hidden': true })} />
        <InspectionFrame
          guides={['top', 'bottom', 'left', 'right']}
          dimWidth
          dimHeight
          captionWidth={strings.upload.formatsLine}
          captionHeight={strings.upload.sizeLimitLine}
          label={strings.upload.zoneLabel}
        />
        <div className="dc-drop__pill">
          <div className="dc-drop__text">
            <p className="dc-drop__title">{isDragActive ? strings.upload.dropActive : strings.upload.title}</p>
            <p className="dc-drop__hint">
              {strings.upload.pasteLead}{' '}
              {mac ? (
                <>
                  <span aria-hidden="true">{strings.upload.pasteKeyMac}</span>
                  <span className="dc-sr">{strings.upload.pasteKeyMacSpoken}</span>
                </>
              ) : (
                strings.upload.pasteKeyOther
              )}
            </p>
          </div>
          <button type="button" className="dc-pill dc-pill--ink dc-drop__button" aria-describedby={factsId}>
            {strings.upload.browse}
            <PillIcon>
              <IconArrowUp size={18} strokeWidth={1.8} />
            </PillIcon>
          </button>
        </div>
        <p id={factsId} className="dc-sr">
          {strings.upload.formats} {strings.upload.limits} {strings.upload.privacy}
        </p>
      </div>
      <label className="dc-model">
        <input
          type="checkbox"
          className="dc-model__box"
          checked={model === 'v2'}
          onChange={(event) => onModel(event.currentTarget.checked ? 'v2' : 'v3')}
          aria-describedby={modelHintId}
        />
        <span className="dc-model__label">{strings.upload.model.label}</span>
        <span id={modelHintId} className="dc-model__hint">
          {strings.upload.model.hint}
        </span>
      </label>
      {problem && <ProblemNotice problem={problem} />}
      <p className="dc-upload__quiet">{strings.upload.quietLine}</p>
    </div>
  );
}
