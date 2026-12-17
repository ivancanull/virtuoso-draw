from virtuoso_draw.backends.bridge_worker import same_value


def test_attofarad_cdf_storage_preserves_generated_value():
    assert same_value("4.500000e-18", "4.5a")
    assert same_value("1e-17", "10.000000a")
    assert not same_value("1e-17", "10f")
