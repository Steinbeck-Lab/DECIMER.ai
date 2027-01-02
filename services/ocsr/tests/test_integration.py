"""The real models (decimer 3.0, ONNX Runtime) on real crops. Slow: `pytest -m slow`.

Both models a request can ask for: v3 (DECIMER 3, the default) and v2 (DECIMER 2, `model=v2`).
The crops of the golden-set paper give the labelled InChIKeys. The crops are the ones of the
committed run of the earlier Laravel version of decimer.ai ("legacy" below),
`golden/runs/legacy-20261022-140954` (rows 0-19 are the ones legacy processed, because it caps a
job at 20 structures); `labels.csv` points at them through `legacy_segment`. Legacy's output is NOT
the reference (its model code is from 2023); it is only reported beside ours.

Needs the two model folders in DECIMER_MODEL_DIR (or $PYSTOW_HOME/DECIMER-V3). Tip on a shared
machine: `DECIMER_NUM_THREADS=2 nice pytest -m slow`. Run with `-s` to see the comparison tables.
"""

import io
import logging
import math
import os
import threading
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import pytest
import pytest_asyncio
from golden_set import Crop, Label, crops, inchikey, labels_on_the_first_crops
from PIL import Image

from decimer_ocsr import model as model_module
from decimer_ocsr.app import build_app
from decimer_ocsr.model import OcsrModel, weights_dir

pytestmark = pytest.mark.slow
# One event loop for the whole module, so the real model is loaded once and shared by every test.
module_loop = pytest.mark.asyncio(loop_scope="module")

CROPS = crops()
LABELS = labels_on_the_first_crops()
MODELS = model_module.MODELS
# Crop indices whose label each model reads right (pinned after a human review of the golden set;
# like any expected value of the golden set, a change here needs a written reason).
#  - v2: 13 of 19, the same as legacy and as decimer 2.8.1 on TensorFlow (the ONNX model gives the
#    same SMILES).
#  - v3: 17 of 19 (16 of the 17 checked labels), measured 2026-12-29 with decimer 3.0.0. It reads
#    crops 1, 2, 14, 15 and 19, which v2 misses, and misses crop 0 (it writes [C@@H] for [C@H] at
#    the ring carbon next to the tert-prenyl group) and crop 12 (a Figure 3 drawing, unchecked).
READ_RIGHT = {
    "v3": {1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 14, 15, 16, 17, 18, 19},
    "v2": {0, 3, 4, 5, 6, 7, 8, 9, 10, 11, 16, 17, 18},
}
# Crop indices whose decode stops at the token limit: for v2, the figure with correlation arrows
# (crop 15). Such a crop is answered with the cut-off SMILES and `incomplete: true`. v3 reads it to
# the end (and right).
INCOMPLETE: dict[str, set[int]] = {"v3": set(), "v2": {15}}


@pytest.fixture(scope="module", autouse=True)
def weights_are_on_disk() -> None:
    """Fail with the path instead of silently downloading 1 GB into someone's home directory."""
    path = weights_dir()
    missing = [
        f"{d}/{name}"
        for d, names in model_module.REQUIRED_FILES.items()
        for name in names
        if not (path / d / name).is_file()
    ]
    if os.environ.get("OCSR_ALLOW_WEIGHT_DOWNLOAD") != "1" and missing:
        pytest.fail(
            f"DECIMER weights are missing in {path}: {', '.join(missing)} (the directory is "
            "DECIMER_MODEL_DIR, or PYSTOW_HOME/DECIMER-V3 without it), or set "
            "OCSR_ALLOW_WEIGHT_DOWNLOAD=1 to let DECIMER download them.",
            pytrace=False,
        )


@pytest.fixture(scope="module")
def model() -> OcsrModel:
    return OcsrModel()  # loaded by the lifespan of the `client` fixture, then shared


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def client(model: OcsrModel) -> AsyncIterator[httpx.AsyncClient]:
    # The whole service path with the production limits: the lifespan loads the real model.
    app = build_app(model)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://ocsr", timeout=600) as c:
            yield c


@dataclass(frozen=True)
class Read:
    """One crop through the service: the status, and the body (a prediction or an error)."""

    crop: Crop
    status: int
    body: dict[str, Any]
    seconds: float

    @property
    def smiles(self) -> str:
        return str(self.body.get("smiles", ""))

    @property
    def inchikey(self) -> str | None:
        return inchikey(self.smiles)


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def all_reads(client: httpx.AsyncClient) -> dict[str, list[Read]]:
    """Every legacy crop through the real service, once per model."""
    out: dict[str, list[Read]] = {}
    for model in MODELS:
        out[model] = []
        for crop in CROPS:
            start = time.perf_counter()
            r = await client.post(
                "/infer",
                files={"image": (crop.path.name, crop.path.read_bytes(), "image/png")},
                data={"model": model},
            )
            out[model].append(Read(crop, r.status_code, r.json(), time.perf_counter() - start))
    return out


def predictions(reads: list[Read]) -> list[Read]:
    return [r for r in reads if r.status == 200]


def verdict(label: Label | None, key: str | None) -> str:
    if label is None:
        return "no label"
    return "correct" if key == label.inchikey else "WRONG"


def table(reads: list[Read]) -> str:
    cols = "{:>4} {:>6} {:>8} {:>8} {:>6} {:>6}  {}"
    lines = [cols.format("crop", "label", "legacy", "new", "mean", "sec", "new SMILES or error")]
    for read in reads:
        label = LABELS.get(read.crop.index)
        shown = "-" if label is None else label.number + (" *" if label.checked else "")
        ok = read.status == 200
        lines.append(
            cols.format(
                read.crop.index,
                shown,
                verdict(label, read.crop.legacy_inchikey),
                verdict(label, read.inchikey),
                f"{read.body['mean_confidence']:.3f}"
                if ok and read.body["mean_confidence"] is not None
                else "-",
                f"{read.seconds:.1f}",
                (read.smiles[:60] + (" [incomplete]" if read.body["incomplete"] else ""))
                if ok
                else f"{read.status} {read.body.get('detail')}",
            )
        )
    return "\n".join(lines)


def test_the_fixture_is_the_20_legacy_crops_and_the_labels_that_point_at_them() -> None:
    assert [c.index for c in CROPS] == list(range(20))
    assert all(c.path.is_file() for c in CROPS)
    # 26 labels in all; 19 of them sit on one of the first 20 crops (7 are on crops legacy never
    # processed), and 17 of those 19 are checked (the other two are Figure 3 drawings with
    # correlation arrows, excluded from scoring).
    assert len(LABELS) == 19
    assert sum(label.checked for label in LABELS.values()) == 17


@pytest.mark.usefixtures("client")  # the lifespan is what loads the model
def test_real_model_passes_its_own_selftest(model: OcsrModel) -> None:
    # Called directly: the service counts a successful /infer as a readiness pass, so going through
    # /readyz after any request would not run the selftest at all.
    model.selftest()


@pytest.mark.parametrize("which", MODELS)
def test_the_crops_read_right_are_exactly_the_pinned_ones(
    all_reads: dict[str, list[Read]], which: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """Pinned: any change in which labels a model reads right fails."""
    reads = all_reads[which]
    with capsys.disabled():
        print(f"\n{which}\n" + table(reads))
    right = {i for i, label in LABELS.items() if reads[i].inchikey == label.inchikey}
    assert sorted(right) == sorted(READ_RIGHT[which])


def test_v3_reads_more_labels_right_than_v2() -> None:
    # Why v3 is the default (on this small set): pinned so that a regression is noticed.
    assert len(READ_RIGHT["v3"]) > len(READ_RIGHT["v2"])


@pytest.mark.parametrize("which", MODELS)
def test_every_crop_is_answered_and_only_the_token_limit_crops_are_flagged_incomplete(
    all_reads: dict[str, list[Read]], which: str
) -> None:
    reads = all_reads[which]
    for read in reads:
        assert read.status == 200, (read.crop.path.name, read.status, read.body)
        assert read.body["model"] == which
    flagged = {read.crop.index for read in reads if read.body["incomplete"]}
    assert flagged == INCOMPLETE[which]
    for read in reads:
        if read.crop.index in INCOMPLETE[which]:
            assert read.smiles
            pairs = read.body["token_confidence"]
            assert "".join(t for t, _ in pairs) == read.smiles
            # One confidence per token, the last one too (decimer 2.8.1 dropped it).
            assert len(pairs) == model_module.TOKEN_LIMITS[which]
    assert len(predictions(reads)) == len(CROPS)


def test_v2_gives_every_token_a_confidence_in_zero_to_one(
    all_reads: dict[str, list[Read]],
) -> None:
    for read in predictions(all_reads["v2"]):
        assert set(read.body) == {
            "model",
            "smiles",
            "token_confidence",
            "mean_confidence",
            "incomplete",
            "molblock",
            "coordinate_source",
        }
        assert isinstance(read.body["incomplete"], bool)
        pairs = read.body["token_confidence"]
        assert pairs, read.crop.path.name
        assert "".join(token for token, _ in pairs) == read.smiles
        for token, confidence in pairs:
            assert isinstance(token, str)
            assert token != ""
            assert isinstance(confidence, float)
            assert 0.0 <= confidence <= 1.0, (read.crop.path.name, token, confidence)
        mean = sum(c for _, c in pairs) / len(pairs)
        assert read.body["mean_confidence"] == pytest.approx(mean, abs=1e-12)
        assert 0.0 < read.body["mean_confidence"] <= 1.0


def test_v2_confidence_is_not_a_constant(all_reads: dict[str, list[Read]]) -> None:
    means = [r.body["mean_confidence"] for r in predictions(all_reads["v2"])]
    assert max(means) - min(means) > 0.05


def test_v3_gives_no_confidence(all_reads: dict[str, list[Read]]) -> None:
    for read in predictions(all_reads["v3"]):
        assert read.body["token_confidence"] is None
        assert read.body["mean_confidence"] is None


def test_v3_gives_coordinates_in_the_atom_order_of_the_smiles(
    all_reads: dict[str, list[Read]],
) -> None:
    # The worker copies the positions onto its own reading of the SMILES atom by atom, so the
    # order must be the same. Measured 2026-12-29: 15 crops "image", 5 "image + generated".
    from rdkit import Chem

    sources = []
    for read in predictions(all_reads["v3"]):
        mol = Chem.MolFromSmiles(read.smiles)
        block = Chem.MolFromMolBlock(read.body["molblock"], sanitize=False, removeHs=False)
        assert mol is not None and block is not None, read.crop.path.name
        assert [a.GetAtomicNum() for a in mol.GetAtoms()] == [
            a.GetAtomicNum() for a in block.GetAtoms()
        ], read.crop.path.name
        sources.append(read.body["coordinate_source"])
    assert set(sources) <= model_module.COORDINATE_SOURCES
    assert sources.count("image") >= 10


def test_v2_gives_no_coordinates(all_reads: dict[str, list[Read]]) -> None:
    for read in predictions(all_reads["v2"]):
        assert read.body["molblock"] is None
        assert read.body["coordinate_source"] is None


@pytest.mark.usefixtures("client")  # the library is imported (and the models loaded) by now
def test_the_installed_library_still_uses_the_folders_files_and_zips_we_check() -> None:
    from DECIMER import decimer, runtime

    specs = {
        "decimer_v3_onnx": decimer.V3_MODEL_SPEC,
        "decimer_v2_printed_onnx": (decimer.V2_MODEL_SPECS["DECIMER"]),
    }
    for folder, spec in specs.items():
        assert spec.folder == folder
        assert tuple(spec.files) == model_module.REQUIRED_FILES[folder]
        assert (spec.url, spec.sha256) == model_module.MODEL_SOURCES[folder]
    assert runtime._MARKER == model_module.MARKER
    if not os.environ.get("DECIMER_MODEL_DIR"):
        assert Path(str(runtime.model_dir(decimer.V3_MODEL_SPEC))).parent == weights_dir()


@pytest.mark.usefixtures("client")
def test_the_v3_token_limit_is_the_librarys() -> None:
    from DECIMER import decimer

    assert decimer._lazy("DECIMER_3").max_steps == model_module.TOKEN_LIMITS["v3"]


@pytest.mark.usefixtures("client")
def test_start_up_loads_the_two_models_and_never_a_hand_drawn_or_v3_nc_one() -> None:
    # decimer 3.0 keeps what it has loaded in its module's globals. Reading them with `vars` does
    # not trigger the lazy load that `decimer.<name>` would; and the real request path has run (the
    # `client` fixture ran the lifespan, and other tests in this module have read crops with both
    # models), so the others staying out shows that nothing on that path asks for them.
    from DECIMER import decimer

    loaded = vars(decimer)
    assert {"DECIMER_3", "tokenizer", "DECIMER_V2"} <= set(loaded)
    for never in ("DECIMER_3_NC", "DECIMER_Hand_drawn", "DECIMER_3_TORCH", "DECIMER_V2_TF"):
        assert never not in loaded, never


@pytest.mark.usefixtures("client")
def test_the_array_route_gives_what_the_librarys_own_file_route_gives(model: OcsrModel) -> None:
    # No temporary file is written because predict_SMILES takes an array; this is the check that
    # doing so changes nothing: same SMILES (both models), same confidence for every token (v2).
    import warnings

    from DECIMER import predict_SMILES

    for crop in (CROPS[0], CROPS[10], CROPS[16]):
        assert model.infer(crop.path.read_bytes(), {})["smiles"] == predict_SMILES(
            str(crop.path), second_look=False
        )
        ours = model.infer(crop.path.read_bytes(), {"model": "v2"})
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            smiles, pairs = predict_SMILES(str(crop.path), model="v2", confidence=True)
        assert ours["smiles"] == smiles
        assert ours["token_confidence"] == [[t, float(c)] for t, c in pairs]


@pytest.mark.usefixtures("client")
@pytest.mark.parametrize("which", MODELS)
@pytest.mark.parametrize("mode", ["RGBA", "L", "P", "1"])
def test_the_same_crop_in_other_pixel_modes_reads_the_same(
    model: OcsrModel, mode: str, which: str
) -> None:
    gray = Image.open(CROPS[10].path).convert("L")
    if mode == "1":
        gray = gray.point(lambda v: 255 if v > 200 else 0)  # type: ignore[operator]
    params = {"model": which}
    expected = model.infer(_png(gray.convert("RGB")), params)["smiles"]

    if mode == "1":
        converted = gray.convert("1")
    elif mode == "P":
        converted = gray.convert("RGB").convert("P", palette=Image.Palette.ADAPTIVE)
    else:
        converted = gray.convert(mode)
    assert model.infer(_png(converted), params)["smiles"] == expected


def _png(image: Image.Image) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


@pytest.mark.usefixtures("client")
@pytest.mark.parametrize("which", MODELS)
@pytest.mark.parametrize(
    ("name", "make"),
    [
        ("1x1 black", lambda: Image.new("RGB", (1, 1), "black")),
        ("blank page", lambda: Image.new("RGB", (300, 300), "white")),
        ("thin strip", lambda: Image.new("RGB", (1, 2000), "white")),
    ],
)
def test_degenerate_images_are_answered_not_crashed(
    model: OcsrModel, name: str, make: Any, which: str
) -> None:
    # Whatever a model makes of them (some take the full token limit and are cut off), a caller
    # gets a prediction (flagged incomplete when it was cut off) or, for a special token, a 422;
    # never a 500.
    try:
        result = model.infer(_png(make()), {"model": which})
    except ValueError as exc:
        assert str(exc).startswith("no complete structure"), name
        return
    assert set(result) == {
        "model",
        "smiles",
        "token_confidence",
        "mean_confidence",
        "incomplete",
        "molblock",
        "coordinate_source",
    }, name
    if which == "v2":
        assert math.isfinite(result["mean_confidence"])
    else:
        assert result["mean_confidence"] is None


@pytest.mark.usefixtures("client")
def test_a_real_v3_decode_to_the_token_limit_is_flagged_incomplete(model: OcsrModel) -> None:
    # The flag comes from the library's warning text; this is the real library saying it. A noise
    # image never gets an end token (about 45 s with 2 threads: decoded twice by hybrid rule C).
    import numpy as np

    noise = (np.random.default_rng(0).random((600, 1600)) > 0.5).astype(np.uint8) * 255
    result = model.infer(_png(Image.fromarray(noise)), {"model": "v3"})
    assert result["incomplete"] is True
    assert result["smiles"]


@module_loop
async def test_a_request_adds_no_library_output_on_stdout_or_in_the_logs(
    client: httpx.AsyncClient, capsys: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture
) -> None:
    crop = CROPS[0].path
    with caplog.at_level(logging.INFO):
        r = await client.post(
            "/infer", files={"image": (crop.name, crop.read_bytes(), "image/png")}
        )
    assert r.status_code == 200
    assert capsys.readouterr().out == ""
    assert [rec.getMessage() for rec in caplog.records if rec.name == "absl"] == []


@module_loop
async def test_a_request_writes_nothing_to_the_working_directory(
    client: httpx.AsyncClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    crop = CROPS[0].path
    r = await client.post("/infer", files={"image": (crop.name, crop.read_bytes(), "image/png")})
    assert r.status_code == 200
    assert list(tmp_path.iterdir()) == []


@pytest.mark.usefixtures("client")
async def test_it_also_works_on_a_thread_that_did_not_load_the_model(model: OcsrModel) -> None:
    data = CROPS[0].path.read_bytes()
    results: list[dict[str, Any]] = []
    thread = threading.Thread(target=lambda: results.append(model.infer(data, {})))
    thread.start()
    thread.join(timeout=300)
    assert len(results) == 1
    assert results[0]["smiles"]
