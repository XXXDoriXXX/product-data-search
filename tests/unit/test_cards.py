from decimal import Decimal

from picklens.domain import Listing, PriceKind
from picklens.service.cards import card_identity, group_listings


def listing(title: str, price: str | None, shop: str = "Shop", **extra: object) -> Listing:
    return Listing(
        title=title,
        url=f"https://{shop.lower()}.ua/{abs(hash(title + shop))}",
        domain=f"{shop.lower()}.ua",
        shop=shop,
        price=Decimal(price) if price else None,
        **extra,
    )


def test_identity_takes_brand_words_before_the_model_code() -> None:
    assert card_identity("Крісло офісне GT Racer B-710 Black") == ("GT Racer", "B-710", "gtracer:B710")
    assert card_identity("Крісло gt racer b-710 чорний") == ("gt racer", "b-710", "gtracer:B710")
    assert card_identity("Крісло офісне ергономічне T2505 PROLINE") == ("PROLINE", "T2505", "proline:T2505")
    assert card_identity("Пральна машина Samsung WW60A3120BE/LE") == (
        "Samsung",
        "WW60A3120BE/LE",
        "samsung:WW60A3120BE",
    )


def test_short_codes_with_a_brand_still_count() -> None:
    assert card_identity("Крісло офісне GT Racer B-30 Velvet чорний") == ("GT Racer", "B-30", "gtracer:B30")
    assert card_identity("Крісло офісне Mesh 30") is None


def test_card_name_prefers_the_spelling_with_capitals() -> None:
    cards, _ = group_listings(
        [
            listing("Крісло gt racer b-710 чорне", "1800", "Olx"),
            listing("Крісло офісне GT Racer B-710 Black", "2350", "Comfy"),
        ]
    )
    assert (cards[0].brand, cards[0].model) == ("GT Racer", "B-710")


def test_identity_ignores_dimensions_and_titles_without_codes() -> None:
    assert card_identity("Крісло офісне Homart 61x60x91 см OC-625") == ("Homart", "OC-625", "homart:OC625")
    assert card_identity("Крісло офісне Лотос 61х60х91 см F838-1 білий") is None
    assert card_identity("Крісло офісне чорне") is None


def test_same_model_from_many_shops_becomes_one_card() -> None:
    items = [
        listing("Крісло офісне GT Racer B-710 Black", "2350", "Comfy", rating=3.5, rating_count=20),
        listing("Офісне крісло GT Racer B-710 Black", "2499", "Allo"),
        listing(
            "Крісло GT Racer B-710 чорний", "2790", "Prom", seller_positive_percent=93, seller_reviews=480
        ),
        listing(
            "Офісне крісло для персоналу GT Racer B-710 BLACK", "2050", "Hotline", price_kind=PriceKind.FROM
        ),
        listing("Крісло GT Racer B-4011B чорний", "2153", "Epicentr"),
        listing("Крісло офісне чорне", "999", "Olx"),
        listing("Bonro B-710 крісло", "1500", "Rozetka"),
    ]
    cards, rest = group_listings(items)
    b710 = next(card for card in cards if card.key == "gtracer:B710")
    assert b710.brand == "GT Racer"
    assert b710.model == "B-710"
    assert [offer.shop for offer in b710.offers] == ["Hotline", "Comfy", "Allo", "Prom"]
    assert b710.min_price == Decimal("2350")
    assert b710.max_price == Decimal("2790")
    assert b710.shops == 4
    assert (b710.rating, b710.rating_count) == (3.5, 20)
    assert {card.key for card in cards} == {"gtracer:B710"}
    assert {item.title for item in rest} == {
        "Крісло GT Racer B-4011B чорний",
        "Крісло офісне чорне",
        "Bonro B-710 крісло",
    }


def test_wholesale_and_used_offers_do_not_set_the_new_price_range() -> None:
    items = [
        listing("Крісло Homart OC-625", "2099", "Prom"),
        listing("Крісло Homart OC-625", "1500", "Opt", price_kind=PriceKind.WHOLESALE),
        listing("Крісло Homart OC-625 б/у", "900", "Olx", condition="used"),
    ]
    cards, rest = group_listings(items)
    assert rest == []
    card = cards[0]
    assert card.min_price == Decimal("2099")
    assert card.used_min_price == Decimal("900")
    assert card.shops == 3
