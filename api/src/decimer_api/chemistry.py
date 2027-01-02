"""Canonical values for one structure, computed with RDKit.

Shared by the worker (`check` stage) and by `/validate`: both must give the
screen and the export the same SMILES, InChIKey, molfile and drawing.

`analyse_smiles` never raises for a bad SMILES; the answer says `valid=False`. What "valid" means:
RDKit parses and sanitizes the SMILES and the molecule has at least one atom.

* An invalid SMILES keeps its raw text; InChIKey, molfile and SVG are empty.
* A valid one gets its canonical (isomeric) SMILES, a V2000 molfile with 2D coordinates and wedge
  bonds, and an inline SVG that starts with `<svg` (RDKit's XML prolog is removed) and has no
  background rectangle.
* A double bond that could be cis or trans and is not defined is crossed, in the drawing and in the
  molfile (stereo flag 3), so that neither shows a geometry nobody gave.
* The InChIKey is empty for a valid structure InChI cannot represent, for example one with a
  dummy atom (`*`, an R group). The UI flags those as R groups from the SMILES.

CXSMILES extensions and a trailing name are refused on purpose: DECIMER writes plain SMILES, and
an extension block can carry atom labels that would end up in the drawing.

R groups. DECIMER writes the R groups of a scheme as `[R]`, `[R1]`, `[R2]`, which RDKit refuses
(there is no element R). Exactly `[R]` and `[R<one or two digits>]` are rewritten before parsing:
`[R1]` becomes the isotope-labelled dummy atom `[1*]`, the usual SMILES form of an attachment
point, and a bare `[R]` becomes `*`. The structure is then valid, its canonical SMILES contains a
`*` (which is what the UI looks for to show the R-group note), its InChIKey is empty (InChI has no
R groups), and the molfile carries `R#` atoms with an `M  RGP` line, which Ketcher shows as R1,
R2. `[Rb]`, `[Rh]`, `[Ra]`, `[Re]`, `[Ru]` are elements and are left alone; `[R1a]`, `[R+]` and
the like stay invalid.

A SMILES RDKit refuses may still be read by CDK; the worker asks chem for CDK's
V2000 molblock and `from_cdk` turns it into the result's values: the molfile is CDK's own, the SVG
is RDKit's drawing of it (read WITHOUT sanitizing, which is what lets it draw what it refused),
the SMILES is the one DECIMER wrote, and `valid` stays False (it is RDKit's word) with an empty
InChIKey. Whether CDK alone accepted a structure is not a field of `Chemistry`: the caller knows,
and says so in `Result.valid_by`.

Atom positions from the image. DECIMER 3 reads where the atoms are in the image and the ocsr
service sends them as a V2000 MOL block (`layout`), its atoms in the order of the atoms of the
SMILES. `analyse_prediction(smiles, layout)` copies those positions onto its own reading of the
SMILES, atom by atom, scaled to RDKit's bond length, so that the drawing and the molfile look like
the picture: every atom where the image had it ("image"), or the scaffold from the image and the
rest laid out around it ("image + generated"; DECIMER placed those atoms with RDKit already). The
R-group labels the MOL block carries as atom aliases (`R1`, `R2`) become the `[1*]` attachment
points described above, and another alias (an abbreviation the model left, such as `NHBoc`) is
drawn as that text. When the MOL block does not fit the SMILES atom by atom (a fragment was trimmed
away is fine: its atoms are the first ones; anything else is not), the layout is RDKit's own, as
without it; `analyse_prediction` says which. RDKit's own layout is its default one, or CoordGen's
when the default one puts atoms on top of each other (`_compute_layout`).

`analyse_molfile` does the same for a molfile that came from the editor (`/validate`, `/export`).
A text that is not a molfile at all raises `MolfileError`; one that is a molfile but not a valid
structure (an impossible valence, no atoms) is `valid=False`, like an invalid SMILES. A molfile
RDKit reads but will not sanitize is still DRAWN, unsanitized, like what only CDK accepted (empty
SMILES, InChIKey and molfile, as for any invalid structure; the drawing is all the user needs to
see what they drew): otherwise an edit of a structure that stays hypervalent blanks its tile.
`clean_molfile` is what a client's molfile must pass before it is stored, written to a file or
parsed. It also refuses, from the text alone and before RDKit sees a byte, a molfile that is cheap
to write and ruinous to read, or too ambiguous to count the way RDKit will (see `molfile.py`).

The functions are synchronous and CPU-bound (milliseconds); async callers use `asyncio.to_thread`.
"""

from __future__ import annotations

import logging
import math
import re
from dataclasses import dataclass

from rdkit import Chem, Geometry, RDLogger
from rdkit.Chem import rdDepictor
from rdkit.Chem.Draw import rdMolDraw2D

from .molfile import MolfileError, clean_molfile

log = logging.getLogger("decimer_api.chemistry")

# RDKit writes every parse error to stderr; a bad prediction is a normal outcome here.
RDLogger.DisableLog("rdApp.*")  # type: ignore[attr-defined]  # missing from the RDKit stubs

DRAWING_SIZE = (300, 300)

# `[R]`, `[R1]`, `[R12]`; the number, if any, is the group's label.
R_GROUP_ATOM = re.compile(r"\[R(\d{0,2})\]")


# A dummy atom's alias in the MOL block that is an R group label: `R`, `R1`, `R12`.
R_GROUP_ALIAS = re.compile(r"R(\d{0,2})")

# RDKit's 2D layouts use this bond length (Å-like units); an image layout is scaled to it.
RDKIT_BOND_LENGTH = 1.5


@dataclass(frozen=True)
class Chemistry:
    """The derived values of one structure. `smiles` is the input text when `valid` is False."""

    smiles: str
    inchikey: str
    valid: bool
    molfile: str
    svg: str


def _parser_params(*, keep_hs: bool = False) -> Chem.SmilesParserParams:
    params = Chem.SmilesParserParams()
    # `keep_hs`: explicit `[H]` atoms stay atoms, as in DECIMER 3's MOL block.
    params.removeHs = not keep_hs  # type: ignore[assignment]
    # RDKit's stubs type these properties as the class itself, not as bool.
    params.allowCXSMILES = False  # type: ignore[assignment]
    params.parseName = False  # type: ignore[assignment]
    params.sanitize = True  # type: ignore[assignment]
    return params


def _invalid(smiles: str) -> Chemistry:
    return Chemistry(smiles=smiles, inchikey="", valid=False, molfile="", svg="")


def analyse_smiles(smiles: str) -> Chemistry:
    """Parse `smiles` and describe it; see the module docstring."""
    return analyse_prediction(smiles, None)[0]


def analyse_prediction(smiles: str, layout: str | None) -> tuple[Chemistry, bool]:
    """`analyse_smiles`, with `layout`: a MOL block with the atom positions read from the image
    (DECIMER 3), used when it fits the SMILES atom by atom. The flag says whether it was used."""
    text = smiles.strip()
    if not text:
        return _invalid(smiles), False
    mol = Chem.MolFromSmiles(_rewrite_r_groups(text), _parser_params())
    if mol is None:
        return _invalid(smiles), False
    if layout:
        # DECIMER's MOL block keeps explicit [H] atoms, so the atoms are matched on a reading that
        # keeps them too; RemoveHs then drops them and keeps the positions of the rest.
        with_hs = Chem.MolFromSmiles(_rewrite_r_groups(text), _parser_params(keep_hs=True))
        placed = _with_image_layout(with_hs, layout) if with_hs is not None else None
        if placed is not None:
            described = describe(Chem.RemoveHs(placed))
            return described, described.valid
    return describe(mol), False


def _with_image_layout(mol: Chem.Mol, layout: str) -> Chem.Mol | None:
    """A copy of `mol` with the 2D positions (and R labels) of `layout`, or None when the MOL
    block cannot be read or does not fit `mol` atom by atom."""
    try:
        block = _read_unsanitized(clean_molfile(layout))
    except MolfileError:
        log.warning("the image layout is no usable molfile; RDKit lays the structure out")
        return None
    n = mol.GetNumAtoms()
    if block is None or block.GetNumConformers() == 0 or block.GetNumAtoms() < n:
        return None
    # The atoms of a trimmed SMILES (its first fragment) are the first atoms of the MOL block:
    # the same element at every index, and the same bonds between them.
    if any(
        mol.GetAtomWithIdx(i).GetAtomicNum() != block.GetAtomWithIdx(i).GetAtomicNum()
        for i in range(n)
    ) or {_ends(b) for b in mol.GetBonds()} != {
        _ends(b) for b in block.GetBonds() if max(_ends(b)) < n
    }:
        log.debug("the image layout does not fit the SMILES atom by atom; RDKit lays it out")
        return None
    source = block.GetConformer()
    points = [source.GetAtomPosition(i) for i in range(n)]
    xs, ys = [p.x for p in points], [p.y for p in points]
    if not all(math.isfinite(v) for v in (*xs, *ys)):
        return None
    lengths = [
        math.dist((xs[b.GetBeginAtomIdx()], ys[b.GetBeginAtomIdx()]),
                  (xs[b.GetEndAtomIdx()], ys[b.GetEndAtomIdx()]))
        for b in mol.GetBonds()
    ]  # fmt: skip
    lengths = sorted(length for length in lengths if length > 0)
    if n > 1 and not lengths:
        return None  # every atom at one point: nothing to draw from
    scale = RDKIT_BOND_LENGTH / lengths[len(lengths) // 2] if lengths else 1.0
    placed = Chem.Mol(mol)
    conformer = Chem.Conformer(n)
    for i in range(n):
        conformer.SetAtomPosition(i, Geometry.Point3D(xs[i] * scale, ys[i] * scale, 0.0))
    conformer.Set3D(False)
    placed.RemoveAllConformers()
    placed.AddConformer(conformer, assignId=True)
    for i in range(n):
        atom = placed.GetAtomWithIdx(i)
        if atom.GetAtomicNum() != 0:
            continue
        alias = _alias(block.GetAtomWithIdx(i))
        if not alias:
            continue
        match = R_GROUP_ALIAS.fullmatch(alias)
        if match:
            label = int(match.group(1) or 0)
            if 1 <= label <= 99 and atom.GetIsotope() == 0:
                atom.SetIsotope(label)  # `[1*]`, as `[R1]` in a SMILES becomes
        else:
            atom.SetProp("dummyLabel", alias)
            atom.SetProp("molFileAlias", alias)
    return placed


def _ends(bond: Chem.Bond) -> tuple[int, int]:
    begin, end = bond.GetBeginAtomIdx(), bond.GetEndAtomIdx()
    return (begin, end) if begin < end else (end, begin)


def _alias(atom: Chem.Atom) -> str:
    for prop in ("molFileAlias", "dummyLabel"):
        if atom.HasProp(prop):
            text = str(atom.GetProp(prop)).strip()
            if text and text != "*":
                return text
    return ""


def describe(mol: Chem.Mol) -> Chemistry:
    """Describe a sanitized molecule. The molecule is not modified. One with no atoms (an empty
    canvas, a molfile with nothing in it) is not a structure."""
    if mol.GetNumAtoms() == 0:
        return _invalid("")
    smiles: str = Chem.MolToSmiles(mol)
    return Chemistry(
        smiles=smiles,
        inchikey=_inchikey(mol),
        valid=True,
        molfile=_molfile(mol),
        svg=_svg(mol),
    )


def _rewrite_r_groups(text: str) -> str:
    """`[R1]` -> `[1*]`, `[R]` and `[R0]` -> `[*]`. Nothing else is touched."""

    def dummy(match: re.Match[str]) -> str:
        label = int(match.group(1) or 0)
        return f"[{label}*]" if label > 0 else "[*]"

    return R_GROUP_ATOM.sub(dummy, text)


def _inchikey(mol: Chem.Mol) -> str:
    try:
        key: str = Chem.MolToInchiKey(mol)  # type: ignore[no-untyped-call]
    except Exception:
        log.warning("InChIKey failed", exc_info=True)
        return ""
    return key or ""


def _laid_out(mol: Chem.Mol) -> Chem.Mol:
    """A copy with 2D coordinates: the ones it has (a molfile from the editor keeps its layout),
    else a computed layout. A dummy atom with an isotope number (`[1*]`) is marked as the R
    group of that number, so that the molfile writes `R#` and the drawing says R1."""
    copy = Chem.Mol(mol)
    for atom in copy.GetAtoms():
        label = atom.GetIsotope()
        if atom.GetAtomicNum() == 0 and 1 <= label <= 99 and not atom.HasProp("_MolFileRLabel"):
            atom.SetIntProp("_MolFileRLabel", label)
            atom.SetProp("dummyLabel", f"R{label}")
    _mark_undefined_double_bonds(copy)
    if copy.GetNumConformers() == 0:
        _compute_layout(copy)
    return copy


def _mark_undefined_double_bonds(mol: Chem.Mol) -> None:
    """Say so on every double bond that could be cis or trans and whose geometry is not known.

    The coordinates of such a bond always look like one of the two. Marked (`STEREOANY`), it is
    drawn as two crossed lines and gets the stereo flag 3 in the molfile, which Ketcher shows the
    same way. Without the mark RDKit draws it as if it were defined (issue #26), and leaves the
    flag out next to a double bond that is defined (`C/C=C/C=CC`): the editor then reads a
    geometry from the coordinates."""
    try:
        Chem.FindPotentialStereoBonds(mol)
        # It leaves rings out; from eight atoms on, a ring can hold either geometry.
        for found in Chem.FindPotentialStereo(Chem.Mol(mol)):
            if (
                found.type == Chem.StereoType.Bond_Double
                and found.specified == Chem.StereoSpecified.Unspecified
                and (bond := mol.GetBondWithIdx(found.centeredOn)).IsInRing()
            ):
                bond.SetStereo(Chem.BondStereo.STEREOANY)
    except Exception:  # a molecule RDKit has not sanitized: drawn as it is
        log.debug("undefined double bonds were not marked", exc_info=True)


# Two atoms closer than this many bond lengths overlap (the limit DECIMER 3 uses for its layouts).
OVERLAP = 0.3


def _compute_layout(mol: Chem.Mol) -> None:
    """Give `mol` RDKit's default 2D layout. When that layout puts atoms on top of each other or
    bonds across each other (a crowded biaryl, issue #24), CoordGen's layout, scaled to RDKit's
    bond length, is used instead if it has fewer such atoms and its molfile reads back as the same
    molecule (stereo included)."""
    rdDepictor.Compute2DCoords(mol)
    faults = _layout_faults(mol)
    if not faults:
        return
    other = Chem.Mol(mol)
    other.RemoveAllConformers()
    try:
        from rdkit.Chem import rdCoordGen  # not in every RDKit build

        rdCoordGen.AddCoords(other)
    except Exception:
        log.debug("CoordGen failed; the default layout stays", exc_info=True)
        return
    if other.GetNumConformers() == 0 or len(_layout_faults(other)) >= len(faults):
        return
    if not _reads_back_the_same(other):
        return
    conf = other.GetConformer()
    lengths = sorted(_bond_lengths(other))
    unit = lengths[len(lengths) // 2] if lengths else 0.0
    if unit > 1e-6:
        scale = RDKIT_BOND_LENGTH / unit
        for i in range(other.GetNumAtoms()):
            p = conf.GetAtomPosition(i)
            conf.SetAtomPosition(i, Geometry.Point3D(p.x * scale, p.y * scale, 0.0))
    mol.RemoveAllConformers()
    mol.AddConformer(conf, assignId=True)


def _reads_back_the_same(mol: Chem.Mol) -> bool:
    """The molfile of `mol` (with its 2D layout) reads back as the same molecule: a layout can
    flip a cis/trans double bond."""
    try:
        back = Chem.MolFromMolBlock(Chem.MolToMolBlock(mol))
        return back is not None and Chem.MolToSmiles(back) == Chem.MolToSmiles(mol)
    except Exception:
        return False


def _bond_lengths(mol: Chem.Mol) -> list[float]:
    conf = mol.GetConformer()
    ends = [(b.GetBeginAtomIdx(), b.GetEndAtomIdx()) for b in mol.GetBonds()]
    return [float((conf.GetAtomPosition(i) - conf.GetAtomPosition(j)).Length()) for i, j in ends]


def _layout_faults(mol: Chem.Mol) -> set[int]:
    """The atoms of a 2D layout that are closer than OVERLAP bond lengths (the median bond) to
    another atom, and the atoms of bonds that cross another bond."""
    lengths = sorted(_bond_lengths(mol))
    if not lengths:
        return set()
    limit = OVERLAP * lengths[len(lengths) // 2]
    conf = mol.GetConformer()
    xy = [(conf.GetAtomPosition(i).x, conf.GetAtomPosition(i).y) for i in range(mol.GetNumAtoms())]
    faults: set[int] = set()
    for i in range(len(xy)):
        for j in range(i + 1, len(xy)):
            if math.dist(xy[i], xy[j]) < limit:
                faults |= {i, j}
    bonds = [(b.GetBeginAtomIdx(), b.GetEndAtomIdx()) for b in mol.GetBonds()]

    def side(a: int, b: int, c: int) -> float:
        return float(
            (xy[b][0] - xy[a][0]) * (xy[c][1] - xy[a][1])
            - (xy[b][1] - xy[a][1]) * (xy[c][0] - xy[a][0])
        )

    eps = 1e-9
    for k, (a, b) in enumerate(bonds):
        for c, d in bonds[k + 1 :]:
            if (
                len({a, b, c, d}) == 4
                and side(a, b, c) * side(a, b, d) < -eps
                and side(c, d, a) * side(c, d, b) < -eps
            ):
                faults |= {a, b, c, d}
    return faults


def _molfile(mol: Chem.Mol) -> str:
    try:
        block: str = Chem.MolToMolBlock(_laid_out(mol))
    except Exception:
        log.warning("molfile failed", exc_info=True)
        return ""
    return block


def _svg(mol: Chem.Mol, *, expected_to_fail: bool = False) -> str:
    """The drawing of `mol`, or "" when RDKit cannot draw it. A failure is logged as a warning (a
    structure RDKit accepted should always draw), or at debug level when `expected_to_fail`: one
    RDKit refused, which a client's molfile can make undrawable (every atom at one point) as often
    as it likes."""
    try:
        drawer = rdMolDraw2D.MolDraw2DSVG(*DRAWING_SIZE)
        drawer.drawOptions().clearBackground = False  # type: ignore[assignment]
        drawer.DrawMolecule(_laid_out(mol))
        drawer.FinishDrawing()
        text: str = drawer.GetDrawingText()
    except Exception:
        log.log(
            logging.DEBUG if expected_to_fail else logging.WARNING, "drawing failed", exc_info=True
        )
        return ""
    # RDKit starts with an XML declaration, which is not wanted when the SVG is inlined in HTML.
    start = text.find("<svg")
    return text[start:].strip() if start >= 0 else ""


def _svg_unsanitized(mol: Chem.Mol) -> str:
    """The drawing of a molecule RDKit has read but not sanitized (it refused it, or never tried):
    drawn as it is, from its own coordinates. Valences are worked out without the checks. A drawing
    that fails is an empty SVG."""
    try:
        mol.UpdatePropertyCache(strict=False)
    except Exception:
        log.debug("valences of an unsanitized molecule failed", exc_info=True)
        return ""
    return _svg(mol, expected_to_fail=True)


def _read_unsanitized(molfile: str) -> Chem.Mol | None:
    """RDKit's reading of a cleaned molfile without sanitizing; None when it cannot read it."""
    try:
        return Chem.MolFromMolBlock(molfile, sanitize=False, removeHs=False, strictParsing=False)
    except Exception:  # RDKit raises ValueError and RuntimeError for some inputs
        return None


def from_cdk(smiles: str, molblock: str) -> Chemistry:
    """What a structure that RDKit refused and CDK laid out is, as a result: `smiles` (DECIMER's
    own text, as the invalid result has it), no InChIKey, `valid=False`, the cleaned molblock as the
    molfile and RDKit's drawing of it. Raises `MolfileTooBig` for a molblock that is well formed
    but more than the molfile gate lets through (the same gate every stored molfile passes, so
    that the editor's validate can read it again: the structure stays invalid, as if CDK had
    declined), and `MolfileError` for text that is no usable molfile (see `clean_molfile`), that
    RDKit cannot read at all, or that has no atoms: chem broke its contract. A drawing that fails
    is an empty SVG, not a failure: the molfile is what the user edits and exports."""
    molfile = clean_molfile(molblock)
    mol = _read_unsanitized(molfile)
    if mol is None:
        raise MolfileError("RDKit cannot read it as a molfile")
    if mol.GetNumAtoms() == 0:
        raise MolfileError("it has no atoms")
    return Chemistry(
        smiles=smiles, inchikey="", valid=False, molfile=molfile, svg=_svg_unsanitized(mol)
    )


def analyse_molfile(molfile: str) -> Chemistry:
    """Parse a molfile and describe it. It goes through `clean_molfile` again (cheap, and a no-op
    on a molfile that was cleaned), so that no caller can hand RDKit what the cost gate would have
    refused. Raises `MolfileError` when RDKit cannot read it as a molfile; a structure it reads but
    cannot sanitize comes back with `valid=False`, empty values and its drawing as it is; one with
    no atoms, `valid=False` and empty values."""
    molfile = clean_molfile(molfile)
    mol = _read_unsanitized(molfile)
    if mol is None:
        raise MolfileError("it cannot be read as a molfile")
    drawn = Chem.Mol(mol)  # sanitizing changes `mol`, also when it fails half way
    try:
        Chem.SanitizeMol(mol)
        mol = Chem.RemoveHs(mol)
    except Exception:
        # RDKit's word is `valid=False`, but the drawing is the molfile as it is.
        return Chemistry(
            smiles="", inchikey="", valid=False, molfile="", svg=_svg_unsanitized(drawn)
        )
    return describe(mol)
