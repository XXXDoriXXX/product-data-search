from picklens.ui.routes import spec_label, spec_value


def test_ui_formats_canonical_labels_units_and_flags() -> None:
    assert spec_label("width", "Розміри пристрою (ШхВхГ), мм") == "Ширина"
    assert spec_label("raw:колір_ручок", "Колір ручок") == "Колір ручок"
    assert spec_value("60", "cm", 60.0) == "60 см"
    assert spec_value("●", None, None) == "так"
    assert spec_value("10", "pcs", 10.0) == "10 шт"
