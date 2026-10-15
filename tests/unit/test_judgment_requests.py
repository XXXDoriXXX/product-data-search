import uuid

from picklens.db.models import PendingTask
from picklens.service.judgments import to_request

RECORD = {
    "url": "https://hotline.ua/ua/bt-blendery/tefal-hb943838/",
    "domain": "hotline.ua",
    "offers": [
        {
            "price": "2599.00",
            "currency": "UAH",
            "availability": "in_stock",
            "shop": "Comfy",
            "condition": "new",
            "city": None,
            "url": "https://hotline.ua/ua/bt-blendery/tefal-hb943838/",
            "snippet": "price=2599",
        },
        {
            "price": None,
            "currency": "UAH",
            "availability": "out_of_stock",
            "shop": "Allo",
            "condition": "new",
        },
    ],
}


def identity_task(payload_record: dict[str, object] | None) -> PendingTask:
    payload: dict[str, object] = {
        "query": {"brand": "Tefal", "model": "HB943838", "core": "HB943838", "suffix": None},
        "candidate": {"url": RECORD["url"], "gtins": ["3016661158339"], "title": "Tefal HB943 (HB943838)"},
        "evidence": ["structured model field says HB943"],
    }
    if payload_record is not None:
        payload["record"] = payload_record
    return PendingTask(
        id=uuid.uuid4(), kind="identity", query_canonical="tefal:HB943838", candidate_key="k", payload=payload
    )


def test_identity_question_carries_the_page_offers_as_unverified() -> None:
    request = to_request(identity_task(RECORD))
    assert [(o.shop, str(o.price), o.availability) for o in request.unverified_offers] == [
        ("Comfy", "2599.00", "in_stock"),
        ("Allo", "None", "out_of_stock"),
    ]
    assert request.unverified_offers[0].url == RECORD["url"]
    assert request.candidate["gtins"] == ["3016661158339"]


def test_older_tasks_without_a_stored_record_still_load() -> None:
    assert to_request(identity_task(None)).unverified_offers == []
