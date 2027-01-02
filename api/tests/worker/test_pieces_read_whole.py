"""When seg finds only pieces of the drawing in a pasted image, the image is read whole.

seg can miss the drawing and box a wavy bond or a lone atom label instead (issue #27). cls sees each
crop anyway: when it says of every one that it is no structure, and of the whole image that it is
one, the pieces are dropped and the image is the one structure, as when seg finds nothing. Only for
a job of exactly one uploaded image; anything less certain keeps what seg cut out.

The fake cls tells a piece from the image by its size. The crops of the fake seg are white PNGs of
their box's size (`seg_boxes`).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping

import httpx
import pytest

from decimer_api.models import JobStatus
from tests.worker.conftest import Rig, all_done, assert_legal_progress
from tests.worker.fakes import FakeBackend, Hook, json_response, png_size, seg_json

RigFactory = Callable[..., Rig]
Box = tuple[int, int, int, int]
Size = tuple[int, int]

IMAGE = (200, 100)
PIECES: list[Box] = [(10, 10, 40, 16), (50, 60, 66, 90)]  # 30 x 6 and 16 x 30 pixels


def backend(
    *boxes: Box, structures: set[Size], hooks: Mapping[str, Hook] | None = None
) -> FakeBackend:
    """seg finds `boxes` on every page; cls calls an image a structure when its size is in
    `structures`."""

    def seg(_request: httpx.Request, parts: dict[str, bytes]) -> httpx.Response:
        width, height = png_size(parts["image"])
        return json_response(seg_json(int(parts["page_index"]), width, height, list(boxes)))

    def cls(_request: httpx.Request, parts: dict[str, bytes]) -> httpx.Response:
        found = png_size(parts["image"]) in structures
        return json_response({"is_structure": found, "score": 1e-9 if found else 0.9})

    return FakeBackend(hooks={"seg": seg, "cls": cls, **(hooks or {})})


def sent(rig: Rig, service: str) -> list[Size]:
    return [png_size(parts["image"]) for parts in rig.backend.parts_of(service)]


@pytest.mark.parametrize("boxes", [PIECES, PIECES[:1]])
async def test_an_image_whose_pieces_are_no_structures_is_read_whole(
    make_rig: RigFactory, boxes: list[Box]
) -> None:
    rig = make_rig(backend=backend(*boxes, structures={IMAGE}))
    done = await rig.run(await rig.image_job([IMAGE]))

    assert done.status is JobStatus.DONE
    (result,) = done.results
    assert (result.index, result.page_index, result.bbox) == (0, 0, (0, 0, *IMAGE))
    assert result.is_structure is True
    assert (done.structures_found, done.structures_dropped, done.truncated) == (1, 0, False)
    assert done.warnings == []
    assert sent(rig, "ocsr")[-1] == IMAGE
    # the crop is a link to the page, and no crop of a piece is left
    page, crop = rig.file(done, "page-0.png"), rig.file(done, "crop-0.png")
    assert crop.stat().st_ino == page.stat().st_ino and not crop.is_symlink()
    assert sorted(p.name for p in rig.file(done, ".").glob("crop-*")) == ["crop-0.png"]
    assert all_done(done)
    assert assert_legal_progress(rig.store.saves)[-1] == ("done",) * 4


async def test_what_was_said_about_the_pieces_is_not_said_about_the_image(
    make_rig: RigFactory,
) -> None:
    def ocsr(_request: httpx.Request, parts: dict[str, bytes]) -> httpx.Response | None:
        if png_size(parts["image"]) == IMAGE:
            return None
        return json_response({"smiles": "C.CCCC", "token_confidence": [], "mean_confidence": 0.9})

    rig = make_rig(backend=backend(*PIECES, structures={IMAGE}, hooks={"ocsr": ocsr}))
    done = await rig.run(await rig.image_job([IMAGE]))
    assert [result.smiles for result in done.results] == ["CCO"]
    assert done.warnings == []  # "Structure 1: the prediction had several fragments" was a piece


async def test_an_image_that_is_no_structure_either_keeps_its_pieces(make_rig: RigFactory) -> None:
    rig = make_rig(backend=backend(*PIECES, structures=set()))
    done = await rig.run(await rig.image_job([IMAGE]))
    assert [result.bbox for result in done.results] == PIECES
    assert IMAGE not in sent(rig, "ocsr")
    assert sent(rig, "cls").count(IMAGE) == 1
    assert all_done(done)
    assert assert_legal_progress(rig.store.saves)[-1] == ("done",) * 4


async def test_one_piece_that_is_a_structure_keeps_them_all(make_rig: RigFactory) -> None:
    rig = make_rig(backend=backend(*PIECES, structures={IMAGE, (16, 30)}))
    done = await rig.run(await rig.image_job([IMAGE]))
    assert [result.bbox for result in done.results] == PIECES
    assert IMAGE not in sent(rig, "cls") + sent(rig, "ocsr")


async def test_a_piece_cls_did_not_answer_for_keeps_them_all(make_rig: RigFactory) -> None:
    def cls(_request: httpx.Request, parts: dict[str, bytes]) -> httpx.Response:
        if png_size(parts["image"]) == (16, 30):
            return httpx.Response(422, json={"detail": "no"})
        return json_response({"is_structure": False, "score": 0.9})

    rig = make_rig(backend=backend(*PIECES, structures=set(), hooks={"cls": cls}))
    done = await rig.run(await rig.image_job([IMAGE]))
    assert [result.bbox for result in done.results] == PIECES
    assert IMAGE not in sent(rig, "cls") + sent(rig, "ocsr")


async def test_an_image_cls_cannot_judge_keeps_its_pieces_without_a_warning(
    make_rig: RigFactory,
) -> None:
    def cls(_request: httpx.Request, parts: dict[str, bytes]) -> httpx.Response:
        if png_size(parts["image"]) == IMAGE:
            return httpx.Response(422, json={"detail": "no"})
        return json_response({"is_structure": False, "score": 0.9})

    rig = make_rig(backend=backend(*PIECES, structures=set(), hooks={"cls": cls}))
    done = await rig.run(await rig.image_job([IMAGE]))
    assert [result.bbox for result in done.results] == PIECES
    assert done.warnings == []
    assert all_done(done)


async def test_structures_beyond_the_cap_are_unknown_so_the_pieces_stay(
    make_rig: RigFactory,
) -> None:
    rig = make_rig(backend=backend(*PIECES, structures={IMAGE}), api={"max_structures": 1})
    done = await rig.run(await rig.image_job([IMAGE]))
    assert [result.bbox for result in done.results] == PIECES[:1]
    assert (done.structures_found, done.structures_dropped) == (2, 1)
    assert IMAGE not in sent(rig, "cls") + sent(rig, "ocsr")


async def test_an_image_that_was_read_whole_is_not_read_again(make_rig: RigFactory) -> None:
    for boxes in ([(10, 5, 190, 95)], []):  # one box that fills the frame; nothing found
        rig = make_rig(backend=backend(*boxes, structures=set()))
        done = await rig.run(await rig.image_job([IMAGE]))
        assert [result.bbox for result in done.results] == [(0, 0, *IMAGE)]
        assert sent(rig, "ocsr") == sent(rig, "cls") == [IMAGE]


async def test_a_pdf_page_keeps_its_pieces(make_rig: RigFactory) -> None:
    rig = make_rig(backend=backend(*PIECES, structures={(600, 600)}))
    done = await rig.run(await rig.pdf_job(1))
    assert [result.bbox for result in done.results] == PIECES
    assert (600, 600) not in sent(rig, "cls") + sent(rig, "ocsr")
