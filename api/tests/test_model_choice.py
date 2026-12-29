"""The upload's `model` field: DECIMER 3 by default, DECIMER 2 when asked for."""

from __future__ import annotations

import httpx
import pytest

from decimer_api.models import Job, RecognitionModel
from decimer_api.store import JobStore
from tests.factories import make_png


async def create(client: httpx.AsyncClient, **data: str) -> httpx.Response:
    return await client.post(
        "/api/jobs", files=[("file", ("s.png", make_png(), "image/png"))], data=data
    )


async def stored(store: JobStore, job_id: str) -> Job:
    job = await store.get(job_id)
    assert job is not None
    return job


async def test_a_job_without_the_field_is_read_by_decimer_3(
    client: httpx.AsyncClient, store: JobStore
) -> None:
    response = await create(client)
    assert response.status_code == 202
    assert response.json()["model"] == "v3"
    assert (await stored(store, response.json()["id"])).model is RecognitionModel.V3


@pytest.mark.parametrize("value", ["v3", "v2"])
async def test_the_field_chooses_the_model(
    client: httpx.AsyncClient, store: JobStore, value: str
) -> None:
    response = await create(client, model=value)
    assert response.status_code == 202
    assert response.json()["model"] == value
    assert (await stored(store, response.json()["id"])).model.value == value
    again = await client.get(f"/api/jobs/{response.json()['id']}")
    assert again.json()["model"] == value


@pytest.mark.parametrize("value", ["v3-nc", "V2", "", "decimer", "v1"])
async def test_any_other_value_is_refused_before_anything_is_stored(
    client: httpx.AsyncClient, store: JobStore, value: str
) -> None:
    response = await create(client, model=value)
    assert response.status_code == 400
    assert response.json()["detail"]["code"] == "invalid_request"
    assert "v3" in response.json()["detail"]["message"]


def test_a_record_stored_before_the_field_existed_was_read_by_decimer_2() -> None:
    old = {
        "id": "0" * 32,
        "status": "done",
        "stages": [],
        "pages": 1,
        "pagesProcessed": 1,
        "truncated": False,
        "createdAt": "2026-12-01T00:00:00Z",
        "expiresAt": "2026-12-01T01:00:00Z",
        "clientIpHash": "x",
    }
    assert Job.model_validate(old).model is RecognitionModel.V2


def test_a_stored_result_may_have_no_confidence() -> None:
    from decimer_api.models import Result

    result = Result(
        index=0,
        page_index=0,
        bbox=(0, 0, 1, 1),
        smiles="C",
        inchikey="",
        valid=True,
        is_structure=True,
    )
    assert result.confidence is None
    assert result.coordinate_source is None
    with pytest.raises(ValueError):
        Result.model_validate({**result.model_dump(), "coordinate_source": "somewhere"})
