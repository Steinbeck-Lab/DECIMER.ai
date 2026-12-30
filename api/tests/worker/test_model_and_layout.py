"""The job's model reaches ocsr, and DECIMER 3's atom positions reach the molfile and drawing."""

from __future__ import annotations

from collections.abc import Callable

import httpx
import pytest
from rdkit import Chem
from rdkit.Chem import rdDepictor

from decimer_api.chemistry import analyse_prediction, analyse_smiles
from decimer_api.models import Job, JobStatus, RecognitionModel
from decimer_api.worker.services import OcsrAnswer
from tests.worker.conftest import Rig
from tests.worker.fakes import FakeBackend, json_response

RigFactory = Callable[..., Rig]


def image_layout(smiles: str, *, scale: float = 1.0, aliases: dict[int, str] | None = None) -> str:
    """A MOL block of `smiles` in its own atom order, laid out by RDKit and scaled by `scale`
    (a stand-in for positions read from an image); `aliases` sets atom aliases (R1, NHBoc)."""
    mol = Chem.MolFromSmiles(smiles)
    rdDepictor.Compute2DCoords(mol)
    conf = mol.GetConformer()
    for i in range(mol.GetNumAtoms()):
        p = conf.GetAtomPosition(i)
        conf.SetAtomPosition(i, (p.x * scale, p.y * scale, 0.0))
    for index, alias in (aliases or {}).items():
        mol.GetAtomWithIdx(index).SetProp("molFileAlias", alias)
    return str(Chem.MolToMolBlock(mol))


def positions(molfile: str) -> list[tuple[float, float]]:
    mol = Chem.MolFromMolBlock(molfile)
    conf = mol.GetConformer()
    return [
        (conf.GetAtomPosition(i).x, conf.GetAtomPosition(i).y) for i in range(mol.GetNumAtoms())
    ]


# --- the chemistry -------------------------------------------------------------------------


def test_a_fitting_layout_gives_the_molfile_its_positions_scaled_to_rdkit_bond_length() -> None:
    smiles = "CC(=O)Oc1ccccc1C(=O)O"
    layout = image_layout(smiles, scale=0.4)
    chemistry, used = analyse_prediction(smiles, layout)

    assert used is True
    plain = analyse_smiles(smiles)
    assert (chemistry.smiles, chemistry.inchikey, chemistry.valid) == (
        plain.smiles,
        plain.inchikey,
        True,
    )
    mol = Chem.MolFromMolBlock(chemistry.molfile)
    conf = mol.GetConformer()
    lengths = sorted(
        (
            conf.GetAtomPosition(b.GetBeginAtomIdx()) - conf.GetAtomPosition(b.GetEndAtomIdx())
        ).Length()
        for b in mol.GetBonds()
    )
    assert lengths[len(lengths) // 2] == pytest.approx(1.5, abs=1e-3)
    # The shape is the layout's: the same positions up to the scale (0.4 -> 1.5).
    ours = positions(chemistry.molfile)
    theirs = positions(layout)
    ratio = [a[0] / b[0] for a, b in zip(ours, theirs, strict=True) if abs(b[0]) > 0.1]
    assert max(ratio) == pytest.approx(min(ratio), rel=1e-3)
    assert chemistry.svg.startswith("<svg")


def test_without_a_layout_nothing_changes() -> None:
    assert analyse_prediction("CCO", None) == (analyse_smiles("CCO"), False)


@pytest.mark.parametrize(
    "layout",
    [
        image_layout("CCN"),  # another element at an atom
        image_layout("CC"),  # fewer atoms than the SMILES
        "not a molfile at all",
        "",
    ],
)
def test_a_layout_that_does_not_fit_falls_back_to_rdkit(layout: str) -> None:
    chemistry, used = analyse_prediction("CCO", layout)
    assert used is False
    assert chemistry == analyse_smiles("CCO")


def test_the_first_fragment_of_a_trimmed_smiles_keeps_its_positions() -> None:
    # The worker keeps the first fragment of some predictions; its atoms come first.
    layout = image_layout("c1ccccc1O.CCCCCCCCCCCC")
    chemistry, used = analyse_prediction("c1ccccc1O", layout)
    assert used is True
    # the six ring atoms keep the layout's shape: same distances as in the layout, scaled
    ours, theirs = positions(chemistry.molfile), positions(layout)
    ratio = [
        ((ours[i][0] - ours[0][0]) ** 2 + (ours[i][1] - ours[0][1]) ** 2) ** 0.5
        / ((theirs[i][0] - theirs[0][0]) ** 2 + (theirs[i][1] - theirs[0][1]) ** 2) ** 0.5
        for i in range(1, 7)
    ]
    assert max(ratio) == pytest.approx(min(ratio), rel=1e-3)


def test_r_group_aliases_become_attachment_points_and_other_aliases_stay_text() -> None:
    layout = image_layout("*CC(*)O*", aliases={0: "NHBoc", 3: "R1", 5: "R2"})
    chemistry, used = analyse_prediction("*CC(*)O*", layout)
    assert used is True
    assert "[1*]" in chemistry.smiles and "[2*]" in chemistry.smiles
    assert "M  RGP" in chemistry.molfile
    assert "NHBoc" in chemistry.molfile  # an alias line in the molfile


def test_an_invalid_smiles_ignores_the_layout() -> None:
    chemistry, used = analyse_prediction("C1CC", image_layout("CCC"))
    assert used is False and chemistry.valid is False


# --- the worker ----------------------------------------------------------------------------


def ocsr_answering(
    seen: list[dict[str, bytes]], body: Callable[[str], dict[str, object]]
) -> Callable[..., httpx.Response]:
    def hook(_request: httpx.Request, parts: dict[str, bytes]) -> httpx.Response:
        seen.append(parts)
        return json_response(body(parts.get("model", b"").decode()))

    return hook


@pytest.mark.parametrize("model", list(RecognitionModel))
async def test_ocsr_is_asked_for_the_jobs_model(
    make_rig: RigFactory, model: RecognitionModel
) -> None:
    seen: list[dict[str, bytes]] = []
    backend = FakeBackend(layout={0: 1})
    backend.hooks["ocsr"] = ocsr_answering(
        seen,
        lambda m: {
            "model": m,
            "smiles": "CCO",
            "token_confidence": None if m == "v3" else [["C", 0.5], ["C", 0.5], ["O", 0.5]],
            "mean_confidence": None if m == "v3" else 0.5,
            "incomplete": False,
        },
    )
    rig = make_rig(backend=backend)
    job: Job = await rig.run(await rig.pdf_job(1, model=model))

    assert job.status is JobStatus.DONE
    assert [p["model"] for p in seen] == [model.value.encode()]
    (result,) = job.results
    assert result.confidence == (None if model is RecognitionModel.V3 else 0.5)


async def test_an_answer_from_another_model_is_not_used(make_rig: RigFactory) -> None:
    # An ocsr that ignores the field (one that predates DECIMER 3) would answer with DECIMER 2.
    backend = FakeBackend(layout={0: 1})
    backend.hooks["ocsr"] = ocsr_answering(
        [], lambda m: {"model": "v2", "smiles": "CCO", "mean_confidence": 0.9}
    )
    rig = make_rig(backend=backend)
    job = await rig.run(await rig.pdf_job(1))
    assert job.status is JobStatus.DONE
    assert [w.code for w in job.warnings] == ["recognition_failed"]
    assert job.results[0].smiles == ""


async def test_decimer_3_positions_reach_the_result(make_rig: RigFactory) -> None:
    smiles = "CC(=O)Oc1ccccc1C(=O)O"
    layout = image_layout(smiles, scale=0.5)
    backend = FakeBackend(layout={0: 1})
    backend.hooks["ocsr"] = ocsr_answering(
        [],
        lambda m: {
            "model": m,
            "smiles": smiles,
            "token_confidence": None,
            "mean_confidence": None,
            "incomplete": False,
            "molblock": layout,
            "coordinate_source": "image + generated",
        },
    )
    rig = make_rig(backend=backend)
    job = await rig.run(await rig.pdf_job(1))
    (result,) = job.results
    assert result.coordinate_source == "image + generated"
    assert result.molfile == analyse_prediction(smiles, layout)[0].molfile
    assert result.molfile != analyse_smiles(smiles).molfile


async def test_positions_that_do_not_fit_leave_the_rdkit_layout(make_rig: RigFactory) -> None:
    backend = FakeBackend(layout={0: 1})
    backend.hooks["ocsr"] = ocsr_answering(
        [],
        lambda m: {
            "model": m,
            "smiles": "CCO",
            "mean_confidence": None,
            "molblock": image_layout("CCN"),
            "coordinate_source": "image",
        },
    )
    rig = make_rig(backend=backend)
    job = await rig.run(await rig.pdf_job(1))
    (result,) = job.results
    assert result.coordinate_source is None
    assert result.molfile == analyse_smiles("CCO").molfile


def test_the_ocsr_answer_of_decimer_3_parses() -> None:
    answer = OcsrAnswer.model_validate(
        {"model": "v3", "smiles": "C", "mean_confidence": None, "molblock": "x"}
    )
    assert answer.confidence is None
    assert answer.coordinate_source is None
    with pytest.raises(ValueError):
        OcsrAnswer.model_validate({"model": "v3-nc", "smiles": "C", "mean_confidence": None})


def test_explicit_hydrogens_of_the_layout_do_not_stop_it_fitting() -> None:
    # DECIMER's MOL block keeps explicit [H] atoms; the result drops them and keeps the rest.
    smiles = "[H][C@@]1(O)CCCC1"
    params = Chem.SmilesParserParams()
    params.removeHs = False
    with_h = Chem.MolFromSmiles(smiles, params)
    rdDepictor.Compute2DCoords(with_h)
    chemistry, used = analyse_prediction(smiles, str(Chem.MolToMolBlock(with_h)))
    assert used is True
    assert chemistry.smiles == analyse_smiles(smiles).smiles
    assert Chem.MolFromMolBlock(chemistry.molfile).GetNumAtoms() == 6  # no H atom left


def test_a_layout_with_other_bonds_does_not_fit() -> None:
    # Same elements in the same order, but a ring instead of a chain.
    chemistry, used = analyse_prediction("CCCCCC", image_layout("C1CCCCC1"))
    assert used is False
    assert chemistry == analyse_smiles("CCCCCC")


@pytest.mark.parametrize(
    "answer",
    [
        {"model": "v3", "smiles": "C", "mean_confidence": 0.5},  # DECIMER 3 has no confidence
        {"model": "v2", "smiles": "C", "mean_confidence": 0.5, "molblock": "x"},  # nor 2 a block
    ],
)
def test_an_ocsr_answer_against_its_models_contract_is_refused(answer: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        OcsrAnswer.model_validate(answer)
