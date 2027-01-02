# decimer-ocsr

DECIMER (OCSR) model service. It receives **one image of a chemical structure** (normally a crop from `seg`) and returns its SMILES. It builds on the shared skeleton in `../common` (`decimer_service.create_app`), so `/healthz`, `/readyz`, the bounded `/infer` queue, and the 422/500/503 behaviour are described in `../common/README.md`. `decimer_ocsr.app` holds the production wiring (`LIMITS`, `build_app()`), as in `seg` and `cls`.

The models come from `decimer==3.1.2` (PyPI), on ONNX Runtime and Python 3.11, CPU only, **no TensorFlow, Keras or OpenCV**. Two models, both loaded at start-up, one inference at a time:

| `model` form field | Model | Licence | What the answer has |
|---|---|---|---|
| `v3` (default) | DECIMER 3 open (`predict_SMILES(array, model="v3", coordinates=True, second_look=False)`) | MIT | SMILES, the atom positions read from the image (MOL block), no confidence |
| `v2` | DECIMER 2, printed-structure model (`predict_SMILES(array, model="v2", confidence=True)`) | CC BY 4.0 | SMILES (the same as decimer 2.8.1 on TensorFlow) and a confidence per token |

The hand-drawn models and the non-commercial DECIMER 3 model (`v3-nc`) are not in the image, are never loaded, and nothing in a request can select them.

## Run

```bash
cd services/ocsr
uv sync
DECIMER_MODEL_DIR=/path/to/models uv run python -m decimer_ocsr   # listens on 0.0.0.0:8002
```

`DECIMER_MODEL_DIR` holds the two model folders, `decimer_v3_onnx/` and `decimer_v2_printed_onnx/` (`deploy/weights/fetch.sh ocsr` fetches them into `deploy/weights/ocsr/`). Without it the library uses `$PYSTOW_HOME/DECIMER-V3/` (default `~/.data/DECIMER-V3/`), and the first time `OCSR_ALLOW_WEIGHT_DOWNLOAD=1` lets it download the two zips (about 1 GB) from Zenodo.

**Start-up takes a few seconds**: both models load in about 4 s (`OcsrModel.load()`, 3.4 to 3.8 s measured with 2 and 8 threads), inside the lifespan, so `/healthz` answers once they are loaded. Unlike `seg` and `cls`, this service turns the skeleton's readiness cache **off** (`LIMITS.ready_cache_seconds = 0`), see "Selftest and `/readyz`".

| Variable | Default | Effect |
|---|---|---|
| `PORT` | `8002` | Listening port. |
| `DECIMER_MODEL_DIR` | unset (`/models` in the image) | The folder with the two model folders. Set: the library uses them as they are and never downloads; a missing file is a `RuntimeError` naming the path, before the library is imported. |
| `PYSTOW_HOME` | `~/.data` | Without `DECIMER_MODEL_DIR`: the library's folder is `$PYSTOW_HOME/DECIMER-V3/`. |
| `OCSR_ALLOW_WEIGHT_DOWNLOAD` | unset | Only `1`, and only without `DECIMER_MODEL_DIR`, lets the library download missing models. |
| `DECIMER_NUM_THREADS` | ONNX Runtime decides | Threads per model session. The numbers below were measured with `2` unless they say otherwise. |

Limits (`decimer_ocsr.app.LIMITS`): one inference at a time, 4 waiting, uploads up to 20 MiB (413 above that, 503 with `Retry-After: 5` when the queue is full).

## `POST /infer`

Multipart form: `image` (file), PNG, JPEG, WebP or BMP; `model` (optional): `v3` (default) or `v2`. Any other value of `model` is a 422 (`unknown model ...`), decided before the image is decoded. Other form fields are ignored (a test posts `hand_drawn=true` and checks it changes nothing). GIF and TIFF are not accepted: crops are PNG and the API vets uploads.

Response `200`, exactly these seven keys. DECIMER 3 (real output for the daidzein crop, MOL block shortened):

```json
{
  "model": "v3",
  "smiles": "C1=CC(=CC=C1C2=COC3=CC(=CC=C3C2=O)O)O",
  "token_confidence": null,
  "mean_confidence": null,
  "incomplete": false,
  "molblock": "\n     RDKit          2D\n\n 19 21  0  0  0  0  0  0  0  0999 V2000\n...",
  "coordinate_source": "image"
}
```

DECIMER 2 (`model=v2`):

```json
{
  "model": "v2",
  "smiles": "C1=CC(=CC=C1C2=COC3=CC(=CC=C3C2=O)O)O",
  "token_confidence": [["C", 0.9919716119766235], ["1", 0.9968532919883728], "..."],
  "mean_confidence": 0.994,
  "incomplete": false,
  "molblock": null,
  "coordinate_source": null
}
```

- `model` is the model that read the image. The worker checks it against what it asked for.
- `smiles` is the library's output, unchanged.
- `molblock`, `coordinate_source` (DECIMER 3 only; null for DECIMER 2, and when RDKit cannot read the prediction): `predict_SMILES(..., coordinates=True)` decodes a coordinate block after the SMILES (the SMILES is the same as without it) and returns the structure as a V2000 MOL block with the **atom positions read from the image**. `coordinate_source` says where they came from: `image` (every atom), `image + generated` (the atoms that pass the library's geometry checks, the scaffold, come from the image, and RDKit lays out the rest around them) or `generated` (all laid out by RDKit). **The atoms of the MOL block are in the order of the atoms of `smiles`** (a slow test checks it on every golden crop), so the API can put the positions on its own reading of the SMILES. R-group labels and abbreviations the model left are atom aliases in the MOL block (`R1`, `NHBoc`), which the plain SMILES writes as `*`. On the 20 golden crops: 15 `image`, 5 `image + generated`. With few atoms from the image RDKit can place the rest mirrored (crop 7: 5 of 21 atoms from the image; the drawing is the image's mirror image).
- `token_confidence` (DECIMER 2 only, else null): one `[token, confidence]` pair per token, in order; the tokens are the model's own and **concatenate to exactly `smiles`**. A token's confidence is the decoder's softmax probability for the token it chose, in [0, 1], sent as float32 values. `mean_confidence` is their arithmetic mean (`math.fsum(c) / n`). On the golden crops, clean structures score 0.89 to 0.998 and garbage readings 0.66 to 0.82, but a wrong structure can score high too, so it is a hint, not a verdict. An empty DECIMER 2 prediction is `"token_confidence": [], "mean_confidence": 0.0`.
- `incomplete` is `true` only when decoding stopped at the model's token limit without an end token (DECIMER 3: 512 tokens, DECIMER 2: 302): `smiles` is then the cut-off text and the caller must not take it for a reading. The library says so with a `UserWarning`, which the service turns into the flag (a slow test pins the golden crops that are cut off: crop 15 for DECIMER 2, none for DECIMER 3). decimer 3.0 returns a confidence for every token of a cut-off DECIMER 2 decode too (decimer 2.8.1 left out the last one).

Errors:

- `422`: bytes that do not decode as one of the formats above; `image too large` (more than 17,500,000 pixels, or Pillow's decompression-bomb limit, decided from the header); `image too long` (a longest side above 8192 pixels); `unsupported pixel mode: X`; `unknown model ...`; and **`no complete structure: the model wrote a special token (<unk>)`** (DECIMER 2: a special token in the output, in either spelling, `<unk>` or the decoder's `4unk5`). **The detail of a "no structure" answer always starts with `no complete structure`** (`decimer_ocsr.model.NO_STRUCTURE`, pinned by a test).
- `500` with an `error_id`: a model failed. A `ValueError` raised inside the library is a 500, not a 422.
- `413` too large, `503` busy.

### The token limit

An input that is not a structure (a blank page, a strip, noise, a whole page) usually never writes the end token and runs to the limit. That is answered `200`, `incomplete: true`, as the earlier version did. **A DECIMER 3 decode at its limit takes about 24 s with 2 threads, and hybrid rule C then reads the image a second time from another preprocessing, so the worst case is about 50 s** (measured: 44.8 s for a noise image, 49.5 s for a 17.4 Mpx image with one line on it). A DECIMER 2 decode at its limit takes about 4 s on ONNX Runtime. A real structure takes 2 to 5 s with DECIMER 3 and under 1 s with DECIMER 2 (golden crops, 8 threads on a busy machine). The worker's per-request timeout (120 s) covers one worst case; `hang_after` (90 s) is above it. A log line (`decode stopped at the token limit (v3): N characters, flagged incomplete`) says it happened and never the SMILES. **The selftest stays strict:** an incomplete answer for the embedded structure fails it.

### The second look

decimer 3.1 can read an image again when one reading may not be enough (`second_look=True`, the library's default): without the text next to the drawing, and in two more versions when the model is not sure. **The service switches it off.** seg has already cut the captions off, so there is little left to gain. Measured on 2027-01-02 with decimer 3.1.1 on this site's own inputs (seg's crops, or the whole image by the rule for a single image; development half of the benchmark sets):

| Inputs | right without | right with | readings per input without | with |
|---|---|---|---|---|
| single images read whole (464) | 397 | 403 | 1.03 | 1.82 |
| crops of single images (182) | 140 | 140 | 1.03 | 1.58 |
| crops of PDF pages (200, no labels) | | | 1.04 | 2.32 |

On a busy machine 5 of these 846 inputs took longer than the worker's timeout (120 s) with the second look, and none without it. What the service does get from 3.1 is the preprocessing for coloured and dark backgrounds. Speed on a strong colour: 3.0 turned black ink on red into a blank image, decoded that to the token limit, and only the second reading of rule C gave the answer. Twelve golden crops on red took 33 s each with 3.0.1 and 6 s with 3.1.1, with the same answers. Dark mode: coloured atom labels and lines on a dark background were faint or gone until 3.1.2. Forty molecules drawn in RDKit's dark mode on three dark backgrounds, read with this service's setting: 53 of 120 right with 3.1.1, 120 of 120 with 3.1.2.

### Pixel modes and preprocessing

The service decodes the bytes itself (Pillow, format allow-list, the pixel and side limits from the header, `image.load()` inside a try) and gives the library the RGBA array that `Image.open(path).convert("RGBA")` would give: **no temporary file is written**. A slow test checks that the array route and the library's own file route give the same SMILES (both models) and the same confidence for every token (DECIMER 2) on three crops, and that the same crop saved as RGBA, L, P and 1-bit reads the same with both models.

- Transparency is not flattened here: the library composites alpha onto white.
- Supported pixel modes: `1, L, LA, P, PA, RGB, RGBA, CMYK, YCbCr, I;16`. A 16-bit grayscale PNG is scaled by its high byte. Any other mode is a 422.
- EXIF orientation is not applied (the API applies it at upload).

### Not done here

The fragment filter of the earlier version (keep the first fragment of some predictions) is the worker's, as are the RDKit and CDK checks and the drawing. The worker uses the MOL block's positions for the molfile and the drawing when they fit its (possibly trimmed) SMILES atom by atom.

## Selftest and `/readyz`

`selftest()` reads the embedded `selftest.png` (6.8 KB, the golden paper's daidzein crop, 434 x 198 RGBA, pixel for pixel the crop of label 11 in the golden run of the earlier version) with **both models** through the whole path (decode, array, DECIMER) and requires the **exact SMILES** `C1=CC(=CC=C1C2=COC3=CC(=CC=C3C2=O)O)O` from each (DECIMER 3 and DECIMER 2 both read exactly this string). The message names the model that failed (`selftest failed (v2): ...`). A model that runs but reads something else (wrong weights, a broken tokenizer, a changed preprocessing step) fails `/readyz` with a 503 and both strings in the message.

**`/readyz` never waits long for the model, and never takes "busy" or "a request completed" for "correct".** A decode that ends at the token limit holds the model for up to about 50 s (and answers `incomplete: true`), so a selftest that queued behind it would time out and the container would turn unhealthy. The skeleton's readiness cache is off for this service (`app.LIMITS.ready_cache_seconds = 0`), so **every `/readyz` reaches `OcsrModel.selftest()`**, which keeps the policy itself. (The skeleton refreshes its cache on every 200 `/infer`; with a cache, a model that answers wrongly but completely, as wrong weights do, was 503 on the first probe and then "ready" for as long as requests kept succeeding: reproduced with a wrong model, one 200 `/infer` and `/readyz`.) `selftest()` decides in this order (all times are constructor arguments, pinned by a test; the clock is injectable; the 30 s window is the model's own constant, `READY_WINDOW`, not read from `LIMITS`):

1. **The model is busy** (a decode holds the lock): the model is alive, **unless that decode has been running for more than 90 s** (`hang_after`, above the worst case of about 50 s: a DECIMER 3 decode to its token limit, read twice by hybrid rule C, 24 s each with 2 threads). Then the probe fails with `decode running for N s`, so a hung decode cannot keep the container "ready" for ever. If the last real pass is older than 5 minutes (item 4) the selftest does not return "alive" but waits for the model, below.
2. **A selftest passed, or a request completed, within the last 30 s** (`ready_window`): the probe returns at once, without decoding again (an idle container is not decoding on every 5 s probe; the pass is cached by the model as the skeleton's cache would have done). A request counts **whatever it made of its image**, including a cut-off answer at the token limit (`incomplete`; an earlier build answered 422): it answers. The time is taken when the predictor returns, not when the request started. A request whose decode crashed does not count.
3. **Otherwise the real selftest runs** (the answer check above). **Only a passed selftest is remembered, and only after its answer is checked.** The selftest's own decode is not a "completed request": it is judged by its answer, so a model that reads wrongly fails every probe, not just the first one (before this rule the failed selftest's decode was recorded before its answer was checked, and the next probes within 30 s returned "ready": 503, ready, ready, ready, which is what a 5 s healthcheck sees).
4. **A real selftest pass is required at least every 5 minutes** (`pass_interval`); completed requests cannot stand in for it any longer than that: a model that has never passed one (just started, or wrong weights that still answer requests) is overdue, so a completed request cannot stand in for the first selftest. When overdue and the model is busy, the selftest waits for it for at most 25 s (`lock_wait`, under the 35 s the container's healthcheck allows per probe), then runs for real. If the model stays busy it fails with `selftest could not run: no real selftest pass for N s, and the model was busy for 25 s`, and a decode that is already past 90 s fails at once (item 1) instead of making the probe wait.

The tests use a fake predictor that can be held "in flight" (`gate`) and a fake clock, and cover each item: a decode held in flight and `/readyz` answering 200 within 5 s without a second decode; a hung decode at exactly 90 s (fine) and 91 s (503), and at 191 s; a token-limit answer followed by `/readyz` without a selftest; the window edge; a passed selftest remembered for exactly 30 s and then run again; a failed selftest that keeps failing (also over HTTP, four probes in a row, and **a wrong model, a 200 `/infer`, then `/readyz`: still 503**, through the production wiring); an idle correct model probed six times decoding once; a request completing on a model that never passed, or after a failed selftest; a crashed decode; a decode that ends after the window; a pass that is 300 s old (fine) and 300.5 s old with a request 0.6 s ago (real selftest); an overdue selftest that waits and then runs, one that times out with the message above, and one that does not wait for a hung decode.

## Memory

Measured on 2026-12-29 with 2 threads per model (`ru_maxrss` of the process), decimer 3.0.0, both models:

| Stage | Peak RSS |
|---|---|
| after `load()` (DECIMER 3 and DECIMER 2) | 1.40 GB |
| after the selftest (both models) | 1.74 GB |
| after a noise image decoded to the token limit (v3, then v2) | 1.93 GB |
| after a 4173 x 4173 image (17.4 Mpx, at the pixel cap) through DECIMER 3 with coordinates | 2.31 GB |

**Sizing the container limit (4 GB).** 2.31 GB at the worst measured request, plus the request bodies (the skeleton reads each body, up to 20 MiB, before it queues or refuses: 5 slots, 0.1 GB): about 2.4 GB at the very worst, **1.6 GB under 4 GB**. (decimer 2.8.1 on TensorFlow needed about 3.6 GB.) Memory over thousands of requests has not been soaked.

**Why two limits** (`MAX_PIXELS = 17,500,000`, `MAX_SIDE = 8192`). Crops from `seg` are a few hundred pixels on a side; only the single-image fallback can send a whole upload. The library pads the image to a square of 1.2 x its longest side before shrinking it to 512 x 512, so **memory follows the square of the longest side, not the pixel count**: a 100,000 x 100 strip is 10 Mpx but would ask for a 120,000 x 120,000 canvas (14 GB). The pixel limit (A3 at 300 DPI is 17.4 Mpx) and the side limit (a 48 Mpx phone photo is 8064 px long) together keep a request to 0.3 to 0.45 GB above the resident model (345 to 448 MB for the worst case, a framed, noisy 8192 x 2136 image through the whole service). This is lower than the API's 50 Mpx upload limit and `cls`'s cap. A larger single image needs downscaling by the worker before it comes here, which is safe because the model looks at a 512 x 512 thumbnail; `seg` already refuses above 40 Mpx, so the worker has to do that for large uploads anyway. Nothing at 50 Mpx is worth +0.9 GB: a whole page is read as garbage anyway (see "The token limit").

## Weights

`deploy/weights/fetch.sh ocsr` downloads the two zips from Zenodo record 25454666 (DOI 10.5281/zenodo.25454666), checks each against the MD5 Zenodo publishes and the SHA-256 in decimer 3.0.0, unpacks them, and checks every file against `deploy/weights/SHA256SUMS` (`verify.sh --strict`):

| Zip | SHA-256 | Folder | Licence |
|---|---|---|---|
| `decimer_v3_onnx.zip` | `a2f41d2c36d32ac319f400c92f7e4e4a13bf8293cd80f5f061acd68fd3d0a33f` | `decimer_v3_onnx/` (807 MB) | MIT |
| `decimer_v2_printed_onnx.zip` | `870869f82790fd94cb7d5949814042519092e76f8769d171736c3172b589c6c4` | `decimer_v2_printed_onnx/` (300 MB) | CC BY 4.0 |

Each folder has the files the library reads (`REQUIRED_FILES`, checked by `_require_weights()` before the library is imported) and the LICENSE and README.md of its zip. In the image the folders are under `/models` and `DECIMER_MODEL_DIR=/models`: the library uses them as they are and never downloads. Without `DECIMER_MODEL_DIR`, the library keeps `<url>\n<sha256>\n` of the zip it unpacked in `<folder>/.decimer_source` and downloads again when that names another zip; the check refuses such a marker (`MODEL_SOURCES`). A slow test checks that the installed library still has the folders, files, URLs and SHA-256 values the service checks.

## Dependencies

`decimer==3.1.2` (PyPI; it brings `onnxruntime`, `rdkit`, `pillow`, `pillow-heif`, `pystow`, `numpy`), `numpy`, `pillow`, `pystow`, locked in `uv.lock` (no TensorFlow, Keras or OpenCV in it); the Docker build uses `uv sync --locked`. Dev: RDKit (golden InChIKeys, selftest oracle), httpx, pytest-asyncio.

## Tests

```bash
uv run pytest               # fast tests with injected predictors, no model loaded (slow tests are deselected)
uv run pytest -m slow       # the real models on the golden crops (needs DECIMER_MODEL_DIR)
uv run ruff check . && uv run ruff format --check . && uv run mypy
```

The fast tests (179) use injected predictors and cover the response of both models (shape, types, the confidence pairs and the mean, the coordinates passed on and checked), the `model` field (default, v2, unknown values refused before decoding), the cut-off flag from the library's warning (and not from other warnings), what the predictor receives for every format and mode, every ValueError path, the lock, the selftest of both models, the readiness policy, the weights check (each file, `DECIMER_MODEL_DIR`, the marker, the explicit opt-in, no library import when weights are missing) and the HTTP app. The slow tests (33) run the whole service path on the 20 crops of `golden/runs/legacy-20261022-140954` with both models and **pin the crops whose label each model reads right**: DECIMER 3 17 of the 19 labels (crops 1–11, 14–19), DECIMER 2 13 (crops 0, 3–11, 16–18, the same as decimer 2.8.1 and the earlier version). DECIMER 3 misses crop 0 (a stereo centre written the other way) and crop 12 (a Figure 3 drawing, unchecked).

## Golden crops, rows 0 to 19

From the slow tests (2026-12-29, decimer 3.0.0). "right" means the SMILES gives the labelled full InChIKey (RDKit, stereo included); `*` marks a label a human checked.

| crop | label | legacy | DECIMER 2 | DECIMER 3 |
|---|---|---|---|---|
| 0 | 1 * | right | right | wrong |
| 1 | 2 * | wrong | wrong | right |
| 2 | 3 * | wrong | wrong | right |
| 3–11 | 4–12 * | right | right | right |
| 12 | 1 (Fig 3) | wrong | wrong | wrong |
| 13 | none | n/a | n/a | n/a |
| 14 | 2 (Fig 3) | wrong | wrong | right |
| 15 | 3 (Fig 3) * | wrong | wrong (`incomplete`) | right |
| 16–18 | S1–S3 * | right | right | right |
| 19 | S4 * | wrong | wrong | right |
