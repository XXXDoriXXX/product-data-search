from pds.config import get_settings
from pds.domain import SourceType
from pds.registry import DomainRegistry, domain_of


def test_registry_resolves_subdomains_and_prefixes() -> None:
    registry = DomainRegistry.load(get_settings().domains_dir)
    rozetka = registry.for_url("https://bt.rozetka.com.ua/ua/samsung_rb38t600fsa_ua/p123/")
    assert rozetka is not None
    assert rozetka.domain == "rozetka.com.ua"
    assert registry.for_url("https://example.com/x") is None


def test_registry_lists_manufacturer_sites_per_brand() -> None:
    registry = DomainRegistry.load(get_settings().domains_dir)
    samsung = registry.manufacturers_for("samsung")
    assert [d.domain for d in samsung] == ["samsung.com"]
    assert samsung[0].source_type == SourceType.MANUFACTURER


def test_domain_of_strips_www_and_mobile_prefixes() -> None:
    assert domain_of("https://www.foxtrot.com.ua/uk/shop/x.html") == "foxtrot.com.ua"
    assert domain_of("https://m.rozetka.com.ua/x") == "rozetka.com.ua"
    assert domain_of("https://m.ua/desc/samsung/") == "m.ua"
    assert domain_of("https://www.m.ua/desc/samsung/") == "m.ua"
    assert domain_of("https://www.ua/index.html") == "www.ua"


def test_site_search_can_be_disabled_per_domain() -> None:
    registry = DomainRegistry.load(get_settings().domains_dir)
    comfy = registry.get("comfy.ua")
    assert comfy is not None
    assert comfy.site_search is True
    electrolux = registry.get("electrolux.ua")
    assert electrolux is not None
    assert electrolux.site_search is False


def test_domain_aliases_resolve_to_the_real_site() -> None:
    registry = DomainRegistry.load(get_settings().domains_dir)
    config = registry.for_url("https://www.bosch-home.com.ua/uk/mkt-product/WAN28263UA")
    assert config is not None
    assert config.domain == "bosch-home.ua"
    assert registry.get("bosch-home.com.ua") is config
