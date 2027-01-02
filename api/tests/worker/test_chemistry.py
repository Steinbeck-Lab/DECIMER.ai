"""The RDKit step of the pipeline (and, later, of /validate): SMILES in, canonical values out."""

from __future__ import annotations

import math
import re
import xml.etree.ElementTree as ET  # noqa: S405  (our own RDKit output, not untrusted input)

import pytest
from rdkit import Chem

from decimer_api import chemistry
from decimer_api.chemistry import analyse_molfile, analyse_smiles, describe, from_cdk
from decimer_api.molfile import MolfileError, MolfileTooBig
from tests.cdk_molblocks import (
    ALANINE_MOLBLOCK,
    NINE_BONDS_MOLBLOCK,
    NINE_BONDS_SMILES,
    PENTAVALENT_MOLBLOCK,
    PENTAVALENT_SMILES,
)

ETHANOL_KEY = "LFQSCWFLJHTTHZ-UHFFFAOYSA-N"
L_ALANINE_KEY = "QNAYBMKLOCPYGJ-REOHCLBHSA-N"


def test_a_valid_smiles_gets_canonical_values() -> None:
    result = analyse_smiles("OCC")
    assert result.valid is True
    assert result.smiles == "CCO"  # canonical, not the input
    assert result.inchikey == ETHANOL_KEY
    assert result.molfile and result.svg


def test_the_inchikey_keeps_stereochemistry() -> None:
    assert analyse_smiles("N[C@@H](C)C(=O)O").inchikey == L_ALANINE_KEY
    assert analyse_smiles("N[C@H](C)C(=O)O").inchikey != L_ALANINE_KEY  # the D enantiomer


def test_the_molfile_is_v2000_with_2d_coordinates() -> None:
    lines = analyse_smiles("c1ccccc1O").molfile.splitlines()
    assert lines[3].rstrip().endswith("V2000")
    assert lines[1].strip().endswith("2D")
    atom_count = int(lines[3][0:3])
    coordinates = [
        (float(row[0:10]), float(row[10:20]), float(row[20:30]))
        for row in lines[4 : 4 + atom_count]
    ]
    assert all(z == 0.0 for _, _, z in coordinates)
    assert len({(x, y) for x, y, _ in coordinates}) == atom_count  # laid out, not stacked at 0


@pytest.mark.parametrize(
    "smiles", ["N[C@@H](C)C(=O)O", "C/C=C/C", "C[C@H]1CC[C@@H](C)CC1", "c1ccccc1"]
)
def test_the_molfile_round_trips_to_the_same_molecule(smiles: str) -> None:
    """Invariant: reading our molfile back (what Ketcher does) gives the same canonical SMILES,
    stereochemistry included. A molfile without wedge bonds would lose the centre."""
    result = analyse_smiles(smiles)
    back = Chem.MolFromMolBlock(result.molfile)
    assert back is not None
    assert Chem.MolToSmiles(back) == result.smiles


def test_the_svg_is_an_inline_svg_without_a_prolog() -> None:
    svg = analyse_smiles("CCO").svg
    assert svg.startswith("<svg")
    assert svg.rstrip().endswith("</svg>")
    assert "<?xml" not in svg
    assert "<script" not in svg.lower()
    root = ET.fromstring(svg)  # noqa: S314
    assert root.tag.endswith("svg")


def test_the_svg_has_no_background_rectangle() -> None:
    """The card behind the drawing supplies the background."""
    assert "fill:#FFFFFF" not in analyse_smiles("CCO").svg


@pytest.mark.parametrize("smiles", ["c1ccccc", "C(C", "not a smiles", "[RX]CC", "CCO foo"])
def test_an_invalid_smiles_keeps_the_raw_text_and_nothing_else(smiles: str) -> None:
    result = analyse_smiles(smiles)
    assert result.valid is False
    assert result.smiles == smiles
    assert (result.inchikey, result.molfile, result.svg) == ("", "", "")


@pytest.mark.parametrize("smiles", ["", "   ", "\n"])
def test_an_empty_prediction_is_invalid(smiles: str) -> None:
    """RDKit parses "" as a molecule with no atoms; that is not a structure."""
    result = analyse_smiles(smiles)
    assert result.valid is False
    assert (result.inchikey, result.molfile, result.svg) == ("", "", "")


def test_cxsmiles_extensions_are_not_honoured() -> None:
    """DECIMER writes plain SMILES. An extension block could put text into the drawing."""
    assert analyse_smiles("CCO |$a;b;c$|").valid is False


def test_a_structure_with_a_dummy_atom_is_valid_but_has_no_inchikey() -> None:
    """R groups: RDKit accepts them, InChI cannot represent them. The UI flags them as R-groups."""
    result = analyse_smiles("*CC(=O)O")
    assert result.valid is True
    assert result.inchikey == ""
    assert result.molfile and result.svg


def test_several_fragments_are_one_valid_structure() -> None:
    result = analyse_smiles("[Na+].[Cl-]")
    assert result.valid is True
    assert result.inchikey.endswith("-M")


def test_describe_takes_a_molecule_for_the_validate_endpoint() -> None:
    mol = Chem.MolFromSmiles("CCO")
    assert mol is not None
    assert describe(mol) == analyse_smiles("CCO")


def test_analysing_does_not_modify_the_input_molecule() -> None:
    mol = Chem.MolFromSmiles("CCO")
    assert mol is not None
    before = Chem.MolToMolBlock(mol)
    describe(mol)
    assert Chem.MolToMolBlock(mol) == before


def test_many_threads_get_the_same_answers_as_one() -> None:
    """The pipeline analyses several structures at once, each in its own thread."""
    from concurrent.futures import ThreadPoolExecutor

    smiles = ["C" * n + "O" for n in range(1, 25)] + ["N[C@@H](C)C(=O)O", "c1ccccc1O", "*CC"]
    serial = [analyse_smiles(s) for s in smiles]
    with ThreadPoolExecutor(max_workers=8) as pool:
        threaded = list(pool.map(analyse_smiles, smiles * 4))
    assert threaded == serial * 4


def test_a_molecule_with_no_atoms_is_not_a_structure() -> None:
    """An empty canvas gives a molfile with no atoms; RDKit reads it as a valid, empty molecule."""
    empty = Chem.MolFromSmiles("")
    assert empty is not None and empty.GetNumAtoms() == 0
    result = describe(empty)
    assert result.valid is False
    assert (result.inchikey, result.molfile, result.svg) == ("", "", "")


def test_a_layout_that_exists_is_kept() -> None:
    """The editor's coordinates are the user's picture; only a molecule without any is laid out."""
    molfile = (
        "\n  test\n\n  2  1  0  0  0  0  0  0  0  0999 V2000\n"
        "   12.5000   -7.2500    0.0000 C   0  0  0  0  0  0  0  0  0  0  0  0\n"
        "   14.0000   -7.2500    0.0000 O   0  0  0  0  0  0  0  0  0  0  0  0\n"
        "  1  2  1  0\nM  END\n"
    )
    mol = Chem.MolFromMolBlock(molfile)
    assert mol is not None
    assert "12.5000   -7.2500" in describe(mol).molfile


# --- R groups (what DECIMER writes: [R], [R1], [R2]) ---------------------------------------------


def test_a_numbered_r_group_becomes_a_labelled_attachment_point() -> None:
    """RDKit does not know the element "R" and refuses `[R1]`. DECIMER writes it for the R groups
    of a scheme, and the UI flags such a structure from the `*` in the SMILES."""
    result = analyse_smiles("[R1]CC(=O)O[R2]")
    assert result.valid is True
    assert result.smiles == "[1*]CC(=O)O[2*]"
    assert result.inchikey == ""  # InChI has no R groups
    assert result.molfile and result.svg


def test_an_unnumbered_r_group_is_a_plain_dummy_atom() -> None:
    result = analyse_smiles("[R]CC(=O)O")
    assert result.valid is True
    assert result.smiles == "*CC(=O)O"
    assert "*" in result.smiles  # what the UI's R-group test looks for


def test_the_molfile_of_a_numbered_r_group_has_r_atoms_and_an_rgp_line() -> None:
    lines = analyse_smiles("[R1]CC(=O)O[R2]").molfile.splitlines()
    atom_symbols = [row[31:34].strip() for row in lines[4:10]]
    assert atom_symbols.count("R#") == 2
    assert "M  RGP  2   1   1   6   2" in lines


@pytest.mark.parametrize("smiles", ["[R1]CC(=O)O[R2]", "[R3]C1CC1", "[R1]C([R1])C"])
def test_the_molfile_of_an_r_group_structure_round_trips(smiles: str) -> None:
    """What Ketcher reads back from our molfile is the structure we showed."""
    result = analyse_smiles(smiles)
    back = Chem.MolFromMolBlock(result.molfile)
    assert back is not None
    assert Chem.MolToSmiles(back) == result.smiles


def test_the_r_group_labels_survive_an_edit_in_the_editor() -> None:
    """`describe` of a molecule read from an editor molfile with R# atoms keeps them as R#."""
    first = analyse_smiles("[R1]CC(=O)O[R2]")
    mol = Chem.MolFromMolBlock(first.molfile)
    assert mol is not None
    again = describe(mol)
    assert again.smiles == first.smiles
    assert "M  RGP  2   1   1   6   2" in again.molfile.splitlines()


@pytest.mark.parametrize("smiles", ["[Rb+].[Cl-]", "[Rh]", "[Ra+2]", "C[Re]", "[Ru]"])
def test_real_elements_that_start_with_r_are_left_alone(smiles: str) -> None:
    """Only `[R]` and `[R<digits>]` are R groups."""
    result = analyse_smiles(smiles)
    assert result.valid is True
    assert "*" not in result.smiles


@pytest.mark.parametrize("smiles", ["[RX]CC", "[R1a]CC", "[R-]CC", "[R+]CC", "[R:1]CC", "[R123]CC"])
def test_anything_else_that_looks_like_an_r_group_is_invalid(smiles: str) -> None:
    assert analyse_smiles(smiles).valid is False


def test_a_dummy_atom_in_the_input_is_not_given_a_label() -> None:
    result = analyse_smiles("*CC(=O)O[R1]")
    assert result.smiles in ("*CC(=O)O[1*]", "[1*]OC(=O)C*")
    atom_symbols = [row[31:34].strip() for row in result.molfile.splitlines()[4:10]]
    assert atom_symbols.count("R#") == 1  # only the one that was written as R1


# --- CDK's molblock for a structure RDKit refused -------------------------------


def test_cdks_molblock_becomes_the_values_of_a_structure_rdkit_refused() -> None:
    assert analyse_smiles(PENTAVALENT_SMILES).valid is False  # the premise
    result = from_cdk(PENTAVALENT_SMILES, PENTAVALENT_MOLBLOCK)
    assert result is not None
    assert result.valid is False  # RDKit's word is not changed
    assert result.smiles == PENTAVALENT_SMILES  # as DECIMER wrote it, not canonicalised
    assert result.inchikey == ""
    assert result.molfile == PENTAVALENT_MOLBLOCK  # CDK's own text
    # RDKit's drawing of it: an inline SVG, no XML prolog, one path per bond of the molblock.
    assert result.svg.startswith("<svg") and "<?xml" not in result.svg
    root = ET.fromstring(result.svg)  # noqa: S314
    bonds = {
        part
        for path in root.iter("{http://www.w3.org/2000/svg}path")
        for part in path.get("class", "").split()
        if part.startswith("bond-")
    }
    assert bonds == {f"bond-{n}" for n in range(5)}


def test_the_drawing_follows_cdks_layout_not_a_new_one() -> None:
    """Move an atom of CDK's layout and the picture changes: it is drawn from the molblock."""
    mirrored = "\n".join(
        line[:10].replace("-", " ") + line[10:]
        if line.endswith("0  0  0  0") and "C " in line
        else line
        for line in PENTAVALENT_MOLBLOCK.split("\n")
    )
    assert mirrored != PENTAVALENT_MOLBLOCK
    plain = from_cdk(PENTAVALENT_SMILES, PENTAVALENT_MOLBLOCK)
    other = from_cdk(PENTAVALENT_SMILES, mirrored)
    assert plain is not None and other is not None and plain.svg != other.svg


def test_a_stereo_molblock_from_cdk_keeps_its_wedge_in_the_stored_text() -> None:
    result = from_cdk("C[C@H](N)C(=O)O", ALANINE_MOLBLOCK)
    assert result is not None and result.molfile == ALANINE_MOLBLOCK
    assert "  2  3  1  1  0  0  0" in result.molfile.splitlines()  # the wedge bond


def test_a_drawing_that_fails_is_an_empty_svg_not_a_lost_structure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken(*_args: object) -> None:
        raise RuntimeError("no drawing today")

    monkeypatch.setattr(chemistry.rdMolDraw2D, "MolDraw2DSVG", broken)
    result = from_cdk(PENTAVALENT_SMILES, PENTAVALENT_MOLBLOCK)
    assert result is not None
    assert (result.svg, result.molfile) == ("", PENTAVALENT_MOLBLOCK)


@pytest.mark.parametrize(
    "molblock",
    [
        "",
        "not a molfile",
        PENTAVALENT_MOLBLOCK.replace("M  END", ""),  # no M  END
        PENTAVALENT_MOLBLOCK.replace("M  END", "$$$$\nM  END"),  # an SDF separator
        PENTAVALENT_MOLBLOCK.replace("C   0", "C\x07  0", 1),  # a control character
        "\n  CDK\n\n  0  0  0  0  0  0  0  0  0  0999 V2000\nM  END\n",  # no atoms
        PENTAVALENT_MOLBLOCK.replace(
            "  1  6  1", "  1  7  1"
        ),  # a bond to an atom that is not there
    ],
)
def test_text_that_is_not_a_usable_molblock_is_an_error(molblock: str) -> None:
    """Chem broke its contract (a V2000 molblock, or a decline): the worker warns about it."""
    with pytest.raises(MolfileError) as error:
        from_cdk(PENTAVALENT_SMILES, molblock)
    assert not isinstance(error.value, MolfileTooBig)


def test_a_well_formed_molblock_that_the_gate_refuses_for_its_size_is_told_apart() -> None:
    """Nine bonds at one atom: CDK laid it out as drawn, and our molfile gate (at most 8 bonds at
    an atom, for what the editor sends) will not store it. That is no fault of chem's molblock, and
    the worker treats it as a decline."""
    assert analyse_smiles(NINE_BONDS_SMILES).valid is False
    with pytest.raises(MolfileTooBig):
        from_cdk(NINE_BONDS_SMILES, NINE_BONDS_MOLBLOCK)


def test_the_stored_molblock_is_the_cleaned_one() -> None:
    """Line breaks as `\\n`, ending at `M  END`: what any other stored molfile is."""
    result = from_cdk(PENTAVALENT_SMILES, PENTAVALENT_MOLBLOCK.replace("\n", "\r\n") + "trailing")
    assert result is not None and result.molfile == PENTAVALENT_MOLBLOCK


# --- a molfile RDKit reads but will not sanitize is still drawn (validate, export) ----------------


def test_a_molfile_rdkit_cannot_sanitize_is_invalid_but_drawn_as_it_is() -> None:
    result = analyse_molfile(PENTAVALENT_MOLBLOCK)
    assert (result.valid, result.smiles, result.inchikey, result.molfile) == (False, "", "", "")
    assert result.svg.startswith("<svg") and "<?xml" not in result.svg
    root = ET.fromstring(result.svg)  # noqa: S314
    bonds = {
        part
        for path in root.iter("{http://www.w3.org/2000/svg}path")
        for part in path.get("class", "").split()
        if part.startswith("bond-")
    }
    assert bonds == {f"bond-{n}" for n in range(5)}


def test_the_drawing_of_an_invalid_molfile_follows_its_coordinates() -> None:
    moved = PENTAVALENT_MOLBLOCK.replace("   -1.2990    0.7500", "   -4.2990    0.7500")
    assert moved != PENTAVALENT_MOLBLOCK
    assert analyse_molfile(moved).svg != analyse_molfile(PENTAVALENT_MOLBLOCK).svg


def test_a_molfile_with_no_atoms_has_no_drawing() -> None:
    empty = "\n  Ketcher\n\n  0  0  0  0  0  0  0  0  0  0999 V2000\nM  END\n"
    assert analyse_molfile(empty).svg == ""


def test_a_drawing_that_fails_leaves_the_invalid_answer_with_an_empty_svg(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """RDKit cannot draw some molfiles (`Cannot normalize a zero length vector`, found by fuzzing
    with atoms at one point). For a structure RDKit refused that is the user's molfile, not a
    fault: an empty drawing, and nothing in the log above debug (a client could otherwise fill
    it)."""

    def broken(*_args: object) -> None:
        raise RuntimeError("no drawing today")

    monkeypatch.setattr(chemistry.rdMolDraw2D, "MolDraw2DSVG", broken)
    with caplog.at_level("DEBUG", logger="decimer_api.chemistry"):
        result = analyse_molfile(PENTAVALENT_MOLBLOCK)
    assert (result.valid, result.svg) == (False, "")
    assert [r for r in caplog.records if r.levelno >= 30] == []


def test_a_drawing_that_fails_for_a_structure_rdkit_accepted_is_a_warning(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def broken(*_args: object) -> None:
        raise RuntimeError("no drawing today")

    monkeypatch.setattr(chemistry.rdMolDraw2D, "MolDraw2DSVG", broken)
    with caplog.at_level("DEBUG", logger="decimer_api.chemistry"):
        result = analyse_molfile(ALANINE_MOLBLOCK)
    assert (result.valid, result.svg) == (True, "")  # as before: valid, with no picture
    assert [r.getMessage() for r in caplog.records if r.levelno >= 30] == ["drawing failed"]


def test_a_valid_molfile_is_unchanged_by_all_this() -> None:
    result = analyse_molfile(ALANINE_MOLBLOCK)
    assert result.valid is True and result.smiles == "C[C@H](N)C(=O)O" and result.svg


# 2,2',6,6'-tetraphenylbiphenyl (issue #24, from the input image of #5): RDKit's default 2D
# layout puts two of its phenyl rings on top of each other.
TETRAPHENYLBIPHENYL = "c1ccc(-c2cccc(-c3ccccc3)c2-c2c(-c3ccccc3)cccc2-c2ccccc2)cc1"


def _layout_faults(molfile: str) -> int:
    """Pairs of atoms closer than 0.3 bond lengths, plus pairs of bonds that cross."""
    mol = Chem.MolFromMolBlock(molfile)
    assert mol is not None
    conf = mol.GetConformer()
    xy = [(conf.GetAtomPosition(i).x, conf.GetAtomPosition(i).y) for i in range(mol.GetNumAtoms())]
    bonds = [(b.GetBeginAtomIdx(), b.GetEndAtomIdx()) for b in mol.GetBonds()]
    lengths = sorted(math.dist(xy[i], xy[j]) for i, j in bonds)
    limit = 0.3 * lengths[len(lengths) // 2]
    close = sum(
        1 for i in range(len(xy)) for j in range(i + 1, len(xy)) if math.dist(xy[i], xy[j]) < limit
    )

    def side(a: tuple[float, float], b: tuple[float, float], c: tuple[float, float]) -> float:
        return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])

    crossing = sum(
        1
        for k, (a, b) in enumerate(bonds)
        for c, d in bonds[k + 1 :]
        if len({a, b, c, d}) == 4
        and side(xy[a], xy[b], xy[c]) * side(xy[a], xy[b], xy[d]) < 0
        and side(xy[c], xy[d], xy[a]) * side(xy[c], xy[d], xy[b]) < 0
    )
    return close + crossing


def test_a_crowded_structure_is_laid_out_without_overlapping_rings() -> None:
    result = analyse_smiles(TETRAPHENYLBIPHENYL)
    assert result.valid
    assert _layout_faults(result.molfile) == 0
    mol = Chem.MolFromMolBlock(result.molfile)
    assert mol is not None
    conf = mol.GetConformer()
    ends = [(b.GetBeginAtomIdx(), b.GetEndAtomIdx()) for b in mol.GetBonds()]
    lengths = sorted((conf.GetAtomPosition(i) - conf.GetAtomPosition(j)).Length() for i, j in ends)
    assert lengths[len(lengths) // 2] == pytest.approx(chemistry.RDKIT_BOND_LENGTH, abs=1e-3)


def test_a_clean_layout_is_rdkits_default_layout() -> None:
    from rdkit.Chem import rdDepictor

    mol = Chem.MolFromSmiles("CN1C=NC2=C1C(=O)N(C(=O)N2C)C")
    rdDepictor.Compute2DCoords(mol)
    assert analyse_smiles("CN1C=NC2=C1C(=O)N(C(=O)N2C)C").molfile == Chem.MolToMolBlock(mol)


# --- double bonds without a defined geometry (issue #26) ------------------------------------------

# The molecule of issue #6, without its E/Z marks: three open-chain double bonds, one in a ring.
TRIENE = "CC=CC(C)=CC1C(C=CC)C(C)=CC(C)C1C"


def _crossed_in_the_drawing(svg: str) -> set[int]:
    """The bonds drawn as two lines that cross each other, by RDKit's bond index."""
    lines: dict[int, list[tuple[tuple[float, float], tuple[float, float]]]] = {}
    for path in ET.fromstring(svg).iter("{http://www.w3.org/2000/svg}path"):  # noqa: S314
        match = re.match(r"bond-(\d+) ", path.get("class", ""))
        ends = re.fullmatch(
            r"M ([-\d.]+),([-\d.]+) L ([-\d.]+),([-\d.]+)", path.get("d", "").strip()
        )
        if match and ends:
            x0, y0, x1, y1 = map(float, ends.groups())
            lines.setdefault(int(match.group(1)), []).append(((x0, y0), (x1, y1)))

    def side(a: tuple[float, float], b: tuple[float, float], c: tuple[float, float]) -> float:
        return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])

    return {
        bond
        for bond, drawn in lines.items()
        for n, (a, b) in enumerate(drawn)
        for c, d in drawn[n + 1 :]
        if side(a, b, c) * side(a, b, d) < 0 and side(c, d, a) * side(c, d, b) < 0
    }


def _crossed_in_the_molfile(molfile: str) -> set[int]:
    """The double bonds with the stereo flag 3 (cis or trans, not known)."""
    rows = molfile.splitlines()
    atoms, bonds = int(rows[3][0:3]), int(rows[3][3:6])
    return {
        n
        for n, row in enumerate(rows[4 + atoms : 4 + atoms + bonds])
        if row[6:9].strip() == "2" and row[9:12].strip() == "3"
    }


@pytest.mark.parametrize(
    ("smiles", "undefined"),
    [
        ("CC=CC", {1}),
        ("C/C=C/C", set()),
        (TRIENE, {1, 4, 8}),
        ("CC=NO", {1}),
        ("C1CCCC=CCC1", {4}),  # a ring of eight can hold both
        ("C/C=C/C=CC", {3}),  # next to a defined one
        ("CC(C)=CCO", set()),  # two equal ends: nothing to define
        ("C1=CCCCC1", set()),
        ("CC=C=CC", set()),
        ("NC(=N)c1ccccc1", set()),  # the H of an NH is not drawn as an atom
        ("C=Cc1ccccc1", set()),
    ],
)
def test_the_drawing_and_the_molfile_cross_the_undefined_double_bonds_and_no_others(
    smiles: str, undefined: set[int]
) -> None:
    result = analyse_smiles(smiles)
    assert _crossed_in_the_drawing(result.svg) == undefined
    assert _crossed_in_the_molfile(result.molfile) == undefined
    assert analyse_molfile(result.molfile).smiles == result.smiles


def test_an_undefined_double_bond_from_the_editor_stays_undefined() -> None:
    """What `/validate` gets when the user edits such a structure: the flag 3 comes back."""
    edited = analyse_molfile(analyse_smiles(TRIENE).molfile)
    assert edited.valid and "/" not in edited.smiles and "\\" not in edited.smiles
    assert len(_crossed_in_the_molfile(edited.molfile)) == 3
    assert len(_crossed_in_the_drawing(edited.svg)) == 3


def test_marking_undefined_double_bonds_does_not_modify_the_input_molecule() -> None:
    mol = Chem.MolFromSmiles(TRIENE)
    assert mol is not None
    describe(mol)
    assert all(bond.GetStereo() == Chem.BondStereo.STEREONONE for bond in mol.GetBonds())
