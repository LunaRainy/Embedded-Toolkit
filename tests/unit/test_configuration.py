import json

import pytest

from embedded_toolkit.core.configuration import dump_config_json, load_config_json


def test_strings_do_not_count_as_nested_structures():
    value = {"payload": '[[[["quoted"\\\\]]]]', "unicode": "测试🙂"}
    assert load_config_json(dump_config_json(value)) == value
    assert load_config_json('{"text":"' + "[" * 1000 + '"}') == {"text": "[" * 1000}


def test_nesting_byte_and_number_budgets():
    with pytest.raises(ValueError, match="nesting.*character offset"):
        load_config_json("[" * 129 + "0" + "]" * 129)
    with pytest.raises(ValueError, match="size.*limit"):
        load_config_json('"测试"', max_bytes=5)
    with pytest.raises(ValueError, match="Non-finite.*NaN"):
        load_config_json('{"value":NaN}')
    with pytest.raises(ValueError, match="Duplicate.*value"):
        load_config_json('{"outer":{"value":1,"value":2}}')
    with pytest.raises(ValueError):
        dump_config_json({"value": float("inf")})


def test_serializer_rejects_unloadable_output():
    nested = 0
    for _ in range(129):
        nested = [nested]
    with pytest.raises(ValueError, match="nesting"):
        dump_config_json(nested)


def test_parser_recursion_boundary_is_reported(monkeypatch):
    from embedded_toolkit.core import configuration

    def fail(*args, **kwargs):
        raise RecursionError("parser stack exhausted")

    monkeypatch.setattr(configuration.json, "loads", fail)
    with pytest.raises(ValueError, match="parser resource"):
        load_config_json("{}")
    monkeypatch.setattr(configuration.json.JSONEncoder, "iterencode", fail)
    with pytest.raises(ValueError, match="serializer resource"):
        dump_config_json({})


@pytest.mark.parametrize("text", ['{"n":1e999}', '{"n":-1e999}', '"\\ud800"', '{"\\udfff":1}'])
def test_reject_nonfinite_overflow_and_unpaired_unicode(text):
    with pytest.raises(ValueError):
        load_config_json(text)


def test_unicode_scalar_pair_and_finite_float_round_trip():
    value = load_config_json('{"text":"\\ud83d\\ude00", "value": 1e30}')
    assert value == {"text": "😀", "value": 1e30}
    assert load_config_json(dump_config_json(value)) == value


def test_serializer_stops_before_expanded_indentation_exceeds_budget(monkeypatch):
    from embedded_toolkit.core import configuration

    monkeypatch.setattr(configuration, "MAX_CONFIG_BYTES", 1024)
    value = [0] * 300
    assert len(json.dumps(value, separators=(",", ":"))) < 1024
    with pytest.raises(ValueError, match="during serialization"):
        dump_config_json(value)
