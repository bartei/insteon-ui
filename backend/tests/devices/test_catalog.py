import pytest

from insteon_ui.devices import catalog


def test_exact_lookups():
    assert catalog.identify(0x01, 0x20).model == "2477D"
    assert catalog.identify(0x01, 0x20).category == catalog.DIMMER
    assert catalog.identify(0x02, 0x2A).model == "2477S"
    assert catalog.identify(0x02, 0x2A).category == catalog.SWITCH
    assert catalog.identify(0x02, 0x2C).category == catalog.KEYPAD
    assert catalog.identify(0x01, 0x09).category == catalog.KEYPAD  # keypad dimmer
    assert catalog.identify(0x05, 0x08).model == "2441TH"
    assert catalog.identify(0x07, 0x00).category == catalog.IOLINC
    assert catalog.identify(0x10, 0x0A).description == "Smoke Bridge"
    assert catalog.identify(0x01, 0x2E).category == catalog.FANLINC


def test_devcat_fallback():
    # unknown subcat resolves to the devcat default
    p = catalog.identify(0x01, 0xEE)
    assert p.category == catalog.DIMMER
    p2 = catalog.identify(0x02, 0xEE)
    assert p2.category == catalog.SWITCH
    p3 = catalog.identify(0x03, 0xEE)
    assert p3.category == catalog.PLM


def test_unknown_devcat():
    p = catalog.identify(0xAB, 0xCD)
    assert p.category == catalog.UNKNOWN


def test_functional_model():
    assert catalog.functional_model(catalog.identify(0x01, 0x20)) == "2477D"
    assert catalog.functional_model(catalog.identify(0x02, 0x2C)) == "2487S"
    assert catalog.functional_model(catalog.identify(0x03, 0x2B)) == "2413U"
    assert catalog.functional_model(catalog.identify(0x02, 0x08)) == "2477S"  # outlet
    # a category we don't control yet -> generic
    assert catalog.functional_model(catalog.identify(0x05, 0x08)) == "generic"
    assert catalog.functional_model(catalog.identify(0x10, 0x01)) == "generic"


@pytest.mark.parametrize(("cat", "sub", "model", "category"), [
    # these named another product or were missing
    (0x01, 0x0E, "2457D2", catalog.DIMMER),  # LampLinc module
    (0x02, 0x37, "2635-222", catalog.SWITCH),  # on/off module
    (0x03, 0x33, "2245-555", catalog.PLM),  # hub
    (0x00, 0x1A, "2342-222", catalog.REMOTE),  # Mini Remote, 8 scene
    # these had the wrong category, so the wrong device class and controls
    (0x01, 0x0D, "2454D", catalog.DIMMER),  # SocketLinc, was a keypad
    (0x01, 0x25, "2475DA2", catalog.DIMMER),  # ballast dimmer, was a keypad
    (0x02, 0x1E, "2487S", catalog.KEYPAD),  # KeypadLinc, was a switch
    # these were missing, so the category default gave them the wrong controls
    (0x01, 0x0C, "2486DWH8", catalog.KEYPAD),
    (0x02, 0x25, "2484SWH8", catalog.KEYPAD),
    (0x02, 0x26, "2485SWH6", catalog.KEYPAD),
    # these differ from pyinsteon on purpose: keep them when syncing again
    (0x01, 0x34, "2452-222", catalog.DIMMER),  # pyinsteon: 2252-222
    (0x03, 0x37, "2245-222", catalog.PLM),  # pyinsteon: no model number
    (0x02, 0x3A, "2487S", catalog.KEYPAD),  # not in pyinsteon
    (0x02, 0x44, "2487S", catalog.KEYPAD),  # not in pyinsteon
])
def test_matches_pyinsteon(cat, sub, model, category):
    product = catalog.identify(cat, sub)
    assert (product.model, product.category) == (model, category)
