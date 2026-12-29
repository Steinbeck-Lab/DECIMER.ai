"""The weights check: the library downloads silently when a model folder is missing (without
DECIMER_MODEL_DIR), so we look first, before the library is imported."""

import logging
import os
import subprocess
import sys
from pathlib import Path

import pytest

from decimer_ocsr import model as ocsr_model
from decimer_ocsr.model import OcsrModel

OCSR_ROOT = Path(__file__).resolve().parents[1]
V3 = "decimer_v3_onnx"
V2 = "decimer_v2_printed_onnx"


def store(home: Path) -> Path:
    """The library's folder under PYSTOW_HOME (without DECIMER_MODEL_DIR)."""
    return home / "DECIMER-V3"


def put_weights(root: Path, *, extra: bool = False) -> None:
    """Every file the library reads for the two models (contents are irrelevant) under `root`;
    with `extra`, also the LICENSE and README.md of the Zenodo zips and a folder the service never
    reads."""
    for directory, names in ocsr_model.REQUIRED_FILES.items():
        for name in [*names, *(["LICENSE", "README.md"] if extra else [])]:
            path = root / directory / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"x")
    if extra:
        (root / "decimer_v2_hand_drawn_onnx").mkdir(parents=True, exist_ok=True)


def marker_text(directory: str) -> str:
    url, sha256 = ocsr_model.MODEL_SOURCES[directory]
    return f"{url}\n{sha256}\n"


@pytest.fixture
def real_loader(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Replaces the function that imports DECIMER, so these tests never load a model."""
    calls: list[str] = []

    def fake_loader() -> tuple[ocsr_model.PredictFn, ocsr_model.PredictFn]:
        calls.append("imported")
        return (lambda array: ("", None, False)), (lambda array: ("", [], False))

    monkeypatch.setattr(ocsr_model, "_real_predict_fns", fake_loader)
    monkeypatch.delenv("OCSR_ALLOW_WEIGHT_DOWNLOAD", raising=False)
    monkeypatch.delenv("DECIMER_MODEL_DIR", raising=False)
    return calls


def test_the_checked_files_are_the_two_models_the_service_loads() -> None:
    assert ocsr_model.REQUIRED_FILES == {
        V3: ("encoder.onnx", "encoder.onnx.data", "step.onnx", "step.onnx.data", "decimer3.json"),
        V2: ("encoder.onnx", "decoder_init.onnx", "decoder_step.onnx", "tokenizer.json"),
    }
    assert list(ocsr_model.MODEL_SOURCES) == list(ocsr_model.REQUIRED_FILES)


def test_the_sources_are_the_zenodo_zips_of_decimer_3_0_0() -> None:
    assert ocsr_model.MODEL_SOURCES == {
        V3: (
            "https://zenodo.org/records/25454666/files/decimer_v3_onnx.zip?download=1",
            "a2f41d2c36d32ac319f400c92f7e4e4a13bf8293cd80f5f061acd68fd3d0a33f",
        ),
        V2: (
            "https://zenodo.org/records/25454666/files/decimer_v2_printed_onnx.zip?download=1",
            "870869f82790fd94cb7d5949814042519092e76f8769d171736c3172b589c6c4",
        ),
    }


def test_missing_weights_raise_a_clear_error_before_the_library_is_imported(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, real_loader: list[str]
) -> None:
    monkeypatch.setenv("PYSTOW_HOME", str(tmp_path))

    with pytest.raises(RuntimeError) as excinfo:
        OcsrModel().load()

    message = str(excinfo.value)
    assert str(store(tmp_path) / V3 / "encoder.onnx") in message
    assert str(store(tmp_path) / V2 / "tokenizer.json") in message
    assert "OCSR_ALLOW_WEIGHT_DOWNLOAD" in message
    assert "DECIMER_MODEL_DIR" in message
    assert real_loader == []
    assert not store(tmp_path).exists()  # checking must not create anything


def test_decimer_model_dir_is_where_the_folders_are_looked_for(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, real_loader: list[str]
) -> None:
    monkeypatch.setenv("PYSTOW_HOME", str(tmp_path / "pystow"))
    monkeypatch.setenv("DECIMER_MODEL_DIR", str(tmp_path / "models"))
    put_weights(tmp_path / "pystow" / "DECIMER-V3")  # not where the library looks now
    with pytest.raises(RuntimeError, match=str(tmp_path / "models")):
        OcsrModel().load()

    put_weights(tmp_path / "models")
    OcsrModel().load()
    assert ocsr_model.weights_dir() == tmp_path / "models"
    assert real_loader == ["imported"]


def test_every_file_the_library_needs_is_checked_and_named_when_missing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, real_loader: list[str]
) -> None:
    monkeypatch.setenv("DECIMER_MODEL_DIR", str(tmp_path))
    needed = [f"{d}/{name}" for d, names in ocsr_model.REQUIRED_FILES.items() for name in names]
    assert len(needed) == 9

    for missing in needed:
        put_weights(tmp_path)
        (tmp_path / missing).unlink()
        with pytest.raises(RuntimeError) as excinfo:
            OcsrModel().load()
        assert str(tmp_path / missing) in str(excinfo.value), missing
    assert real_loader == []


def test_complete_weights_with_the_zip_extras_let_the_library_load(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, real_loader: list[str]
) -> None:
    monkeypatch.setenv("DECIMER_MODEL_DIR", str(tmp_path))
    put_weights(tmp_path, extra=True)  # as in the image: LICENSE and README.md in each folder

    OcsrModel().load()

    assert real_loader == ["imported"]


def test_a_marker_file_with_the_expected_zip_is_fine(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, real_loader: list[str]
) -> None:
    monkeypatch.setenv("PYSTOW_HOME", str(tmp_path))
    put_weights(store(tmp_path))
    for directory in ocsr_model.REQUIRED_FILES:
        (store(tmp_path) / directory / ocsr_model.MARKER).write_text(marker_text(directory))

    OcsrModel().load()

    assert real_loader == ["imported"]


@pytest.mark.parametrize("directory", [V3, V2])
def test_a_marker_file_naming_another_zip_would_make_the_library_download_again(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, real_loader: list[str], directory: str
) -> None:
    # Without DECIMER_MODEL_DIR the library deletes the model folder and downloads again when the
    # marker names another zip, so a stale marker must stop the start-up.
    monkeypatch.setenv("PYSTOW_HOME", str(tmp_path))
    put_weights(store(tmp_path))
    marker = store(tmp_path) / directory / ocsr_model.MARKER
    marker.write_text("https://zenodo.org/records/1/files/old.zip?download=1\n" + "0" * 64 + "\n")

    with pytest.raises(RuntimeError) as excinfo:
        OcsrModel().load()

    assert str(marker) in str(excinfo.value)
    assert "download" in str(excinfo.value)
    assert real_loader == []
    for name in ocsr_model.REQUIRED_FILES[directory]:
        assert (store(tmp_path) / directory / name).exists()  # nothing deleted


def test_a_stale_marker_does_not_matter_with_decimer_model_dir(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, real_loader: list[str]
) -> None:
    # With DECIMER_MODEL_DIR the library uses the folders as they are and never downloads.
    monkeypatch.setenv("DECIMER_MODEL_DIR", str(tmp_path))
    put_weights(tmp_path)
    (tmp_path / V3 / ocsr_model.MARKER).write_text("https://elsewhere/x.zip\nabc\n")

    OcsrModel().load()

    assert real_loader == ["imported"]


def test_weight_download_has_to_be_asked_for_explicitly(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    real_loader: list[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setenv("PYSTOW_HOME", str(tmp_path))
    for not_a_yes in ("0", "true", "yes", ""):
        monkeypatch.setenv("OCSR_ALLOW_WEIGHT_DOWNLOAD", not_a_yes)
        with pytest.raises(RuntimeError, match="encoder.onnx"):
            OcsrModel().load()
    assert real_loader == []

    monkeypatch.setenv("OCSR_ALLOW_WEIGHT_DOWNLOAD", "1")
    with caplog.at_level(logging.WARNING, logger="decimer_ocsr"):
        OcsrModel().load()
    assert real_loader == ["imported"]
    assert any("download" in r.getMessage() for r in caplog.records)


def test_decimer_model_dir_never_allows_a_download(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, real_loader: list[str]
) -> None:
    # The image sets DECIMER_MODEL_DIR; the library would raise on a missing file, so the service
    # does not pretend that OCSR_ALLOW_WEIGHT_DOWNLOAD could help.
    monkeypatch.setenv("DECIMER_MODEL_DIR", str(tmp_path))
    monkeypatch.setenv("OCSR_ALLOW_WEIGHT_DOWNLOAD", "1")
    with pytest.raises(RuntimeError, match="encoder.onnx"):
        OcsrModel().load()
    assert real_loader == []


def test_an_injected_predictor_skips_the_check_entirely(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, real_loader: list[str]
) -> None:
    monkeypatch.setenv("PYSTOW_HOME", str(tmp_path))  # no weights here
    OcsrModel(v3_fn=lambda array: ("", None, False), v2_fn=lambda array: ("", [], False)).load()
    assert real_loader == []


def test_both_predictors_or_neither() -> None:
    with pytest.raises(ValueError, match="both"):
        OcsrModel(v3_fn=lambda array: ("", None, False))
    with pytest.raises(ValueError, match="both"):
        OcsrModel(v2_fn=lambda array: ("", [], False))


def run_python(code: str, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-c", code],
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
        cwd=OCSR_ROOT,
    )


def test_missing_weights_never_import_the_library(tmp_path: Path) -> None:
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in ("OCSR_ALLOW_WEIGHT_DOWNLOAD", "DECIMER_MODEL_DIR")
    }
    env["PYSTOW_HOME"] = str(tmp_path)
    done = run_python(
        "import sys\n"
        "from decimer_ocsr.model import OcsrModel\n"
        "try:\n"
        "    OcsrModel().load()\n"
        "except RuntimeError as exc:\n"
        "    print(exc)\n"
        "else:\n"
        "    sys.exit('load() did not raise')\n"
        "bad = [m for m in ('tensorflow', 'onnxruntime', 'DECIMER') if m in sys.modules]\n"
        "assert not bad, bad\n",
        env,
    )
    assert done.returncode == 0, done.stderr
    assert str(store(tmp_path) / V3 / "encoder.onnx") in done.stdout


def test_whatever_the_library_prints_while_loading_stays_off_stdout(tmp_path: Path) -> None:
    # The library prints "Downloading the DECIMER model ..." and tqdm bars while it loads models.
    # The stand-in also records how it was asked to load: DECIMER 3 and the DECIMER 2 printed model.
    (tmp_path / "lib" / "DECIMER").mkdir(parents=True)
    (tmp_path / "lib" / "DECIMER" / "__init__.py").write_text(
        "loads = []\n"
        "def load_models(**kwargs):\n"
        "    print('Downloading the DECIMER model to /some/dir')\n"
        "    loads.append(kwargs)\n"
        "def predict_SMILES(image, confidence=False, hand_drawn=False, **kwargs):\n"
        "    return ('', []) if confidence else ''\n"
    )
    put_weights(tmp_path / "models")
    env = {k: v for k, v in os.environ.items() if k != "OCSR_ALLOW_WEIGHT_DOWNLOAD"}
    env["DECIMER_MODEL_DIR"] = str(tmp_path / "models")
    env["PYTHONPATH"] = str(tmp_path / "lib")

    done = run_python(
        "import sys\n"
        "from decimer_ocsr.model import OcsrModel\n"
        "OcsrModel().load()\n"
        "assert sys.modules['DECIMER'].loads == [\n"
        "    {'printed': True, 'hand_drawn': False, 'v2': True}\n"
        "], sys.modules['DECIMER'].loads\n",
        env,
    )

    assert done.returncode == 0, done.stderr
    assert done.stdout == ""
