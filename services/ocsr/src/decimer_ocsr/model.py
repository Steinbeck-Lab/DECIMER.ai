"""The `ocsr` model: reads one chemical structure depiction and returns its SMILES.

Two models, both from the `decimer` package (3.1) on ONNX Runtime, no TensorFlow:

- `v3` (default): DECIMER 3 open (MIT), `DECIMER.predict_SMILES(array, second_look=False)`. It gives
  no confidence.
- `v2`: DECIMER 2, printed-structure model (CC BY 4.0),
  `DECIMER.predict_SMILES(array, model="v2", confidence=True)`. It gives the SMILES of decimer
  2.8.1 and a confidence per token. The caller chooses it per request with the form field
  `model=v2` (the per-upload "DECIMER 2" toggle of decimer.ai).

`OcsrModel.load()` checks that the weights of both models are on disk (the service never
downloads) and loads both models there and then, so the first request does not pay for it and
/readyz's selftest finds them loaded. The library is imported only there: importing the service
module stays fast and the pure logic can be tested with injected predictors.

The library accepts a numpy array as well as a path, so the request bytes are decoded here
(strictly, see `_decode`) and handed over as the RGBA array that `Image.open(path).convert("RGBA")`
would give; no temporary file is written. The hand-drawn models and the non-commercial DECIMER 3
model (`v3-nc`) are never loaded, and nothing in a request can select them.

Response of `infer` (always exactly these seven keys, all plain Python types):

    {"model": "v3",
     "smiles": "C1=CC(=CC=C1C2=COC3=CC(=CC=C3C2=O)O)O",
     "token_confidence": null,
     "mean_confidence": null,
     "incomplete": false,
     "molblock": "\n     RDKit          2D\n\n 19 21  0  0  0  0 ...",
     "coordinate_source": "image"}

- `model` is the model that read the image: "v3" or "v2".
- `token_confidence` and `mean_confidence` are null for `v3` (DECIMER 3 has no confidence). For
  `v2`, `token_confidence` has one `[token, confidence]` pair per SMILES token, in order. The
  tokens are the model's own (`Cl` is one token, `C` and `l` are not) and concatenate to exactly
  `smiles`. The confidence is the decoder's softmax probability of the token it chose, in [0, 1];
  `mean_confidence` is their arithmetic mean. An empty `v2` prediction (the model answers "end" at
  once) has `"token_confidence": []` and `"mean_confidence": 0.0`.
- `molblock` and `coordinate_source` (v3 only; null for v2 and when RDKit cannot read the
  prediction): the structure as a V2000 MOL block with the atom positions the model read from the
  image (`predict_SMILES(..., coordinates=True)`; the SMILES is the same as without it).
  `coordinate_source` says where the positions came from: "image" (every atom), "image +
  generated" (the atoms that pass the library's geometry checks, the scaffold, from the image and
  the rest laid out by RDKit around them) or "generated" (all laid out by RDKit). The atoms of the
  MOL block are in the order of the atoms of `smiles`.
- `incomplete` is true only when decoding stopped at the model's token limit without an end
  token (v3: 512 tokens, v2: 302): `smiles` is then cut off in the middle, as the earlier Laravel
  version of decimer.ai returned it, and the caller is told so. The library says so with a
  warning, which `_real_predict_fns` turns into the flag. A cut-off v2 answer has a confidence
  for every token too (decimer 2.8.1 left out the last one).
"""

from __future__ import annotations

import contextlib
import io
import logging
import math
import os
import threading
import time
import warnings
from collections.abc import Callable, Mapping, Sequence
from importlib import resources
from pathlib import Path
from typing import Any, NamedTuple

import numpy as np
import pystow
from numpy.typing import NDArray
from PIL import Image

log = logging.getLogger("decimer_ocsr")

Array = NDArray[np.uint8]
Pairs = Sequence[tuple[str, float]]


class Prediction(NamedTuple):
    """What a predictor returns."""

    smiles: str
    # [(token, confidence), ...] as `DECIMER.predict_SMILES(..., confidence=True)` returns it
    # (v2), or None (v3: no confidence).
    pairs: Pairs | None
    # True when the library warned that the decode stopped at the token limit.
    cut_off: bool
    # v3 only (`coordinates=True`): a V2000 MOL block with the atom positions read from the image
    # (None when RDKit cannot read the prediction), and where they came from: "image", "image +
    # generated" (the scaffold from the image, the rest laid out by RDKit) or "generated".
    molblock: str | None = None
    coordinate_source: str | None = None


PredictFn = Callable[[Array], Prediction]

# The models a request can ask for with the form field `model`; the first is the default.
MODELS = ("v3", "v2")
DEFAULT_MODEL = MODELS[0]

# Largest image that is decoded, checked from the header before any pixel is read (README "Memory"
# has the measurements). Crops from `seg` are a few hundred pixels on a side; the single-image
# fallback can send a whole upload.
#  - MAX_PIXELS: A3 at 300 DPI is 17.4 Mpx. A rendered page of this size costs 0.3 to 0.45 GB on
#    top of the resident model; a 50 Mpx one (the API's upload cap) costs 0.9 GB. Both models read
#    a 512 x 512 thumbnail, so the worker can downscale a larger single image without losing any.
#  - MAX_SIDE: DECIMER pads the image to a square of 1.2 x its longest side before it shrinks it, so
#    memory follows the square of the longest side, not the pixel count: a 100,000 x 100 strip is
#    only 10 Mpx but would need a 120,000 x 120,000 canvas (14 GB). 8192 px (a 48 Mpx phone photo
#    is 8064 px long) costs 345 to 448 MB for a framed, noisy image through the whole service.
MAX_PIXELS = 17_500_000
MAX_SIDE = 8192

# Allow-list for Image.open. Pillow can open far more (EPS shells out to Ghostscript on load, for
# one); an upload has no business reaching those decoders. Crops are PNG, and the API vets uploads
# (PNG, JPEG, WebP, with HEIC converted before it gets here).
FORMATS = ["PNG", "JPEG", "WEBP", "BMP"]

# Pixel modes that become RGBA correctly. Pillow raises ValueError for others (LAB, F, 32-bit I:
# "conversion from LAB to RGBA not supported"), which would come back as a 500 for something the
# caller sent. The formats above cannot produce those modes today; this keeps it that way if a
# decoder or the allow-list changes. "I;16" (16-bit grayscale PNG) is handled in `_to_array`.
SUPPORTED_MODES = frozenset({"1", "L", "LA", "P", "PA", "RGB", "RGBA", "CMYK", "YCbCr", "I;16"})

# --- weights --------------------------------------------------------------------------------

# The model folders the service loads and what the library reads from them: `ModelSpec.files` of
# `V3_MODEL_SPEC` and `V2_MODEL_SPECS["DECIMER"]` in decimer 3.0.0 (a slow test checks the installed
# library still says so). Listed here, not asked of the library, so that the check runs before the
# library is imported. The hand-drawn and v3-nc folders are never read.
REQUIRED_FILES = {
    "decimer_v3_onnx": (
        "encoder.onnx",
        "encoder.onnx.data",
        "step.onnx",
        "step.onnx.data",
        "decimer3.json",
    ),
    "decimer_v2_printed_onnx": (
        "encoder.onnx",
        "decoder_init.onnx",
        "decoder_step.onnx",
        "tokenizer.json",
    ),
}

# Without DECIMER_MODEL_DIR, the library keeps "<url>\n<sha256>\n" of the zip it unpacked in
# `<folder>/.decimer_source` and downloads again (after deleting the folder) when it names another
# zip. These are the zips of decimer 3.0.0 (the slow test checks them too).
MODEL_SOURCES = {
    "decimer_v3_onnx": (
        "https://zenodo.org/records/25454666/files/decimer_v3_onnx.zip?download=1",
        "a2f41d2c36d32ac319f400c92f7e4e4a13bf8293cd80f5f061acd68fd3d0a33f",
    ),
    "decimer_v2_printed_onnx": (
        "https://zenodo.org/records/25454666/files/decimer_v2_printed_onnx.zip?download=1",
        "870869f82790fd94cb7d5949814042519092e76f8769d171736c3172b589c6c4",
    ),
}
MARKER = ".decimer_source"


def weights_dir() -> Path:
    """Where the library looks for the model folders.

    `DECIMER_MODEL_DIR` (set in the image): the folders are used as they are and the library never
    downloads; a missing file is an error. Without it, the library's pystow folder
    (`$PYSTOW_HOME/DECIMER-V3`, default ~/.data/DECIMER-V3), where it downloads what is missing.
    """
    override = os.environ.get("DECIMER_MODEL_DIR")
    if override:
        return Path(override)
    return pystow.join("DECIMER-V3", ensure_exists=False)


def _weight_problems(root: Path) -> list[str]:
    problems = []
    for directory, files in REQUIRED_FILES.items():
        for name in files:
            if not (root / directory / name).is_file():
                problems.append(f"missing: {root / directory / name}")
        marker = root / directory / MARKER
        url, sha256 = MODEL_SOURCES[directory]
        if (
            not os.environ.get("DECIMER_MODEL_DIR")
            and marker.is_file()
            and marker.read_text() != f"{url}\n{sha256}\n"
        ):
            problems.append(
                f"{marker} names another model zip than decimer 3.0.0 expects ({url}), so the "
                "library would delete the model and download it"
            )
    return problems


def _require_weights() -> None:
    """Refuse to start without the weights: loading the models would download 1 GB."""
    root = weights_dir()
    problems = _weight_problems(root)
    if not problems:
        return
    if os.environ.get("OCSR_ALLOW_WEIGHT_DOWNLOAD") == "1" and not os.environ.get(
        "DECIMER_MODEL_DIR"
    ):
        log.warning("weights not usable, letting DECIMER download them: %s", "; ".join(problems))
        return
    raise RuntimeError(
        f"DECIMER weights not found in {root} ({'; '.join(problems)}). Put "
        f"{' and '.join(REQUIRED_FILES)} there (DECIMER_MODEL_DIR, or PYSTOW_HOME/DECIMER-V3 "
        "without it), or leave DECIMER_MODEL_DIR unset and set OCSR_ALLOW_WEIGHT_DOWNLOAD=1 to let "
        "DECIMER download them from Zenodo."
    )


# The start of the UserWarning the library gives when a decode stops at the token limit.
CUT_OFF_WARNING = "The prediction reached the maximum output length of the model"


def _cut_off(caught: Sequence[warnings.WarningMessage]) -> bool:
    return any(
        issubclass(w.category, UserWarning) and str(w.message).startswith(CUT_OFF_WARNING)
        for w in caught
    )


def _real_predict_fns() -> tuple[PredictFn, PredictFn]:
    # The library prints download progress and paths while it loads.
    printed = io.StringIO()
    try:
        with contextlib.redirect_stdout(printed):
            from DECIMER import load_models, predict_SMILES

            # Now, not at the first request: DECIMER 3 (printed=True) and the DECIMER 2
            # printed-structure model (v2=True). No hand-drawn model, no v3-nc.
            load_models(printed=True, hand_drawn=False, v2=True)
    finally:
        # Also when this raises: a failed load is explained by what the library printed.
        if printed.getvalue().strip():
            log.info("DECIMER printed: %s", printed.getvalue().strip())

    # The library reports a cut-off decode only as a UserWarning (both models). The caller holds
    # the model lock, so no other prediction runs while the warnings are recorded. The
    # DeprecationWarning of confidence=True (DECIMER 3 has no confidence) is recorded and dropped.
    def predict_v3(array: Array) -> Prediction:
        # coordinates=True: the same SMILES as without it, plus the atom positions the model read
        # from the image (a coordinate block decoded after the SMILES).
        # second_look=False: seg has cut the captions off already, so on this site's inputs the
        # library's second look reads almost nothing better and costs about twice the readings
        # (README "The second look").
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            result = predict_SMILES(array, model="v3", coordinates=True, second_look=False)
        return Prediction(
            result.smiles,
            None,
            _cut_off(caught),
            result.molblock,
            result.coordinate_source,
        )

    def predict_v2(array: Array) -> Prediction:
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            smiles, pairs = predict_SMILES(array, model="v2", confidence=True)
        return Prediction(smiles, pairs, _cut_off(caught))

    return predict_v3, predict_v2


# --- decoding -------------------------------------------------------------------------------


def _decode(data: bytes) -> Image.Image:
    # Pillow has many failure modes on untrusted bytes (OSError, SyntaxError, struct/zlib errors,
    # ...); all of them mean "this is not an image we can use".
    try:
        image = Image.open(io.BytesIO(data), formats=FORMATS)
        width, height = image.size  # from the header; nothing is decoded yet
    except Image.DecompressionBombError:
        raise ValueError("image too large") from None
    except Exception:
        raise ValueError("could not decode image") from None
    if width * height > MAX_PIXELS:
        raise ValueError(f"image too large: {width}x{height} pixels, at most {MAX_PIXELS}")
    if max(width, height) > MAX_SIDE:
        raise ValueError(
            f"image too long: {width}x{height} pixels, longest side at most {MAX_SIDE}"
        )
    try:
        image.load()
    except Exception:
        raise ValueError("could not decode image") from None
    if image.mode not in SUPPORTED_MODES:
        raise ValueError(f"unsupported pixel mode: {image.mode}")
    return image


def _to_array(image: Image.Image) -> Array:
    """The pixels as `Image.open(path).convert("RGBA")` gives them, which is what DECIMER reads."""
    if image.mode == "I;16":
        # Pillow's conversion clips values above 255, which would turn a 16-bit crop all white.
        image = Image.fromarray((np.asarray(image) >> 8).astype(np.uint8))
    return np.asarray(image.convert("RGBA"), dtype=np.uint8)


def selftest_png() -> bytes:
    """The structure `selftest()` reads (see SELFTEST_SMILES), as a small PNG."""
    return resources.files("decimer_ocsr").joinpath("selftest.png").read_bytes()


# `selftest.png` is daidzein, the crop of golden-set label 11 (a PubChem-confirmed structure) as the
# segmentation cuts it out: RGBA, 434 x 198. SELFTEST_SMILES is what both models read from it, as
# the same string: DECIMER 3, and DECIMER 2 (decimer 2.8.1 and the ONNX model of decimer 3.0; all
# 37 tokens at 0.92 or better). A test checks with RDKit that it is daidzein.
SELFTEST_SMILES = "C1=CC(=CC=C1C2=COC3=CC(=CC=C3C2=O)O)O"
SELFTEST_INCHIKEY = "ZQSIJRDFPHDXIC-UHFFFAOYSA-N"


# Every 422 that says "the image gave no usable structure" starts with this, so the worker and the
# UI can tell it from the other 422s (undecodable, too large, ...) without parsing the rest.
NO_STRUCTURE = "no complete structure"

# Tokens that are not part of a SMILES. `<unk>` is something outside the model's vocabulary; the
# others should never be written mid-structure. `DECIMER.utils.decoder` maps "<" to "4" and ">" to
# "5" in every token of the confidence list (and of the SMILES), so "<unk>" arrives as "4unk5";
# both spellings are refused. Whole tokens only: "4" and "5" on their own are ordinary tokens.
SPECIAL_TOKENS = frozenset(
    spelling for name in ("pad", "unk", "start", "end") for spelling in (f"<{name}>", f"4{name}5")
)


# The detail of the 422 for a decode that stopped at the token limit, which `_result` no longer
# raises (such a prediction is returned, flagged `incomplete`). The selftest still refuses it.
TOKEN_LIMIT_DETAIL = f"{NO_STRUCTURE}: too long or not a structure"

# The models decode at most this many tokens: v2 302 (`assets/max_length.pkl`), v3 512
# (`max_decode_steps`). A decode that reaches the limit without an end token is cut off: the library
# says so with a warning, and the answer is flagged `incomplete` (README "The token limit").
TOKEN_LIMITS = {"v3": 512, "v2": 302}


# What `coordinate_source` can be (DecimerResult.coordinate_source of decimer 3.0).
COORDINATE_SOURCES = frozenset({"image", "image + generated", "generated"})


def _result(model: str, answer: Prediction) -> dict[str, Any]:
    smiles, pairs, cut_off, molblock, source = Prediction(*answer)
    if not isinstance(smiles, str):
        raise RuntimeError(f"DECIMER returned a {type(smiles).__name__} instead of a SMILES string")
    if not isinstance(cut_off, bool):
        raise RuntimeError(f"the {model} predictor returned no cut-off flag")
    if model == "v3":
        if pairs is not None:
            raise RuntimeError("the v3 predictor returned confidences; DECIMER 3 has none")
        if (molblock is None) != (source is None) or (
            source is not None and source not in COORDINATE_SOURCES
        ):
            raise RuntimeError(f"the v3 predictor returned a coordinate source of {source!r}")
        if molblock is not None and not isinstance(molblock, str):
            raise RuntimeError("the v3 predictor returned a MOL block that is not text")
        token_confidence, mean = None, None
    else:
        token_confidence, mean = _confidences(model, smiles, pairs, molblock)
    return {
        "model": model,
        "smiles": smiles,
        "token_confidence": token_confidence,
        "mean_confidence": mean,
        "incomplete": cut_off,
        "molblock": molblock,
        "coordinate_source": source,
    }


def _confidences(
    model: str, smiles: str, pairs: Pairs | None, molblock: str | None
) -> tuple[list[list[str | float]], float]:
    """The v2 token confidences, checked, and their mean."""
    if molblock is not None:
        raise RuntimeError("the v2 predictor returned a MOL block; DECIMER 2 has no coordinates")
    if pairs is None:
        raise RuntimeError("the v2 predictor returned no token confidences")
    tokens = [str(token) for token, _ in pairs]
    confidences = [float(confidence) for _, confidence in pairs]  # numpy float32 -> float
    if not all(math.isfinite(c) for c in confidences):
        raise RuntimeError(f"DECIMER returned a non-finite confidence for {smiles!r}")
    for token in tokens:
        if token in SPECIAL_TOKENS:
            # Before the check below: the library deletes "<start>" and "<end>" from the SMILES
            # but not from the pairs, so such a token also makes them differ.
            raise ValueError(f"{NO_STRUCTURE}: the model wrote a special token ({token})")
    if "".join(tokens) != smiles:
        # decimer 3.0 returns a confidence for every token, also for a decode cut off at the
        # token limit (decimer 2.8.1 dropped the last one there). Anything else means the library
        # changed: the client highlights tokens inside the SMILES, which only works if the tokens
        # are the SMILES.
        raise RuntimeError(f"tokens do not add up to the SMILES {smiles!r}")
    mean = math.fsum(confidences) / len(confidences) if confidences else 0.0
    return [[t, c] for t, c in zip(tokens, confidences, strict=True)], mean


# How long a passed selftest or a completed request keeps the model "ready" for the next probes.
READY_WINDOW = 30.0


class OcsrModel:
    name = "ocsr"

    def __init__(
        self,
        *,
        v3_fn: PredictFn | None = None,
        v2_fn: PredictFn | None = None,
        ready_window: float = READY_WINDOW,
        pass_interval: float = 300.0,
        hang_after: float = 90.0,
        lock_wait: float = 25.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        # Both or neither: `load()` fills in the real ones when none was injected.
        if (v3_fn is None) != (v2_fn is None):
            raise ValueError("inject both predictors (v3_fn and v2_fn) or neither")
        self._v3_fn = v3_fn
        self._v2_fn = v2_fn
        # /readyz runs the selftest outside the /infer gate, so it can overlap a request.
        self._lock = threading.Lock()
        # How long a passed selftest or a completed request keeps the model "ready". The model's
        # own policy: the skeleton's readiness cache is off for this service (`app.LIMITS`), so
        # every /readyz reaches `selftest()`.
        self.ready_window = ready_window
        # A real selftest pass is needed at least this often: because every /readyz reaches
        # `selftest()`, completed requests (which the skeleton would count as a pass) cannot stand
        # in for it for longer than this.
        self.pass_interval = pass_interval
        # A decode running longer than this is hung. The longest legitimate one is v3 at its
        # token limit: 512 tokens, decoded twice (hybrid rule C reads a cut-off text again from a
        # second preprocessing), 24 s each with 2 threads, so about 50 s (README "Memory").
        self.hang_after = hang_after
        # How long an overdue selftest waits for a busy model; the container's healthcheck allows
        # 35 s per probe.
        self.lock_wait = lock_wait
        self._clock = clock
        self._last_pass = -math.inf  # the last real selftest that passed
        self._last_request_done = -math.inf  # the last decode for a request that completed
        self._decode_started: float | None = None  # set while a decode (any) is running

    def load(self) -> None:
        if self._v3_fn is None:
            _require_weights()
            self._v3_fn, self._v2_fn = _real_predict_fns()

    def selftest(self) -> None:
        # /readyz must not queue behind a decode: one that ends at the token limit holds the model
        # for 38-55 s (and answers 200 with an `incomplete` prediction, which says
        # nothing about the model being right); a selftest that waited for it would time out and
        # the container would turn unhealthy. But it must not take "busy" or "a request
        # completed" for "correct" either.
        #   - Model busy: alive, unless the decode has run for more than `hang_after`.
        #   - A selftest passed, or a request completed, within `ready_window`: no need to decode
        #     again (the skeleton's cache would have done this; it is off, see `app.LIMITS`). A
        #     completed request says nothing about the answer being right, so a real selftest is
        #     still required every `pass_interval`.
        #   - Otherwise (or when overdue) the real selftest runs. Only a *passed* selftest is
        #     remembered, and only after its answer is checked; the selftest's own decode is not a
        #     completed request, so a failure keeps failing on the next probe.
        if not self._lock.acquire(blocking=False):
            self._raise_if_hung()
            if self._clock() - self._last_pass <= self.pass_interval:
                return
            if not self._lock.acquire(timeout=self.lock_wait):
                age = self._clock() - self._last_pass
                since = (
                    "no real selftest pass yet"
                    if math.isinf(age)
                    else f"no real selftest pass for {int(age)} s"
                )
                raise RuntimeError(
                    f"selftest could not run: {since}, and the model was busy for "
                    f"{int(self.lock_wait)} s"
                )
        try:
            now = self._clock()
            fresh = max(self._last_pass, self._last_request_done)
            if now - self._last_pass <= self.pass_interval and now - fresh <= self.ready_window:
                return
            array = _to_array(_decode(selftest_png()))
            answers = {model: self._call(model, array, is_request=False) for model in MODELS}
        finally:
            self._lock.release()
        # The answers are checked, not just that the models run: wrong weights or a broken
        # tokenizer would otherwise stay "ready" while returning nonsense. Both models are checked
        # (a request may ask for either). Exact string, not canonical form: decoding is greedy and
        # deterministic, and a change of library or runtime that alters it has to be noticed (and
        # go through the golden-set check) anyway.
        for model, answer in answers.items():
            try:
                result = _result(model, answer)
            except ValueError as exc:
                raise RuntimeError(
                    f"selftest failed ({model}): the embedded structure was refused: {exc}"
                ) from exc
            if result["incomplete"]:
                # Strict, unlike a request: a model that cannot finish the embedded structure
                # is not ready, and a cut-off answer is never "the right one".
                raise RuntimeError(
                    f"selftest failed ({model}): the embedded structure was refused: "
                    f"{TOKEN_LIMIT_DETAIL}"
                )
            got = result["smiles"]
            if got != SELFTEST_SMILES:
                raise RuntimeError(
                    f"selftest failed ({model}): the embedded structure was read as {got!r}, "
                    f"expected {SELFTEST_SMILES!r}"
                )
        self._last_pass = self._clock()

    def _raise_if_hung(self) -> None:
        started = self._decode_started
        if started is None:  # the decode is just starting
            return
        running = self._clock() - started
        if running > self.hang_after:
            raise RuntimeError(
                f"decode running for {int(running)} s, more than the {self.hang_after:.0f} s "
                "that even a decode at the token limit needs"
            )

    def infer(self, image: bytes, params: Mapping[str, str]) -> dict[str, Any]:
        model = params.get("model", DEFAULT_MODEL)
        if model not in MODELS:
            # A 422 like any other bad input; checked before the image is decoded.
            raise ValueError(f"unknown model {model!r}: one of {', '.join(MODELS)}")
        array = _to_array(_decode(image))
        with self._lock:
            answer = self._call(model, array, is_request=True)
        result = _result(model, answer)
        if result["incomplete"]:
            # The count only: what the model wrote is the caller's data and stays out of the log.
            log.info(
                "decode stopped at the token limit (%s): %d characters, flagged incomplete",
                model,
                len(result["smiles"]),
            )
        return result

    def _call(self, model: str, array: Array, *, is_request: bool) -> Prediction:
        """Run the predictor of `model`; the caller holds the lock.

        Only a decode for a request counts as "a request completed" (and only when the predictor
        returns, whatever the answer is worth): the selftest's own decode is judged by its answer.
        """
        if self._v3_fn is None or self._v2_fn is None:
            raise RuntimeError("model not loaded; call load() first")
        self._decode_started = self._clock()
        try:
            answer = self._v3_fn(array) if model == "v3" else self._v2_fn(array)
        except ValueError as exc:
            # create_app maps ValueError to 422 (bad input); a failure inside the library is ours.
            raise RuntimeError(f"recognition failed: {exc}") from exc
        finally:
            self._decode_started = None
        if is_request:
            self._last_request_done = self._clock()
        return answer
