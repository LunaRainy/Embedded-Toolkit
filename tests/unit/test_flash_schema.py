import json

import pytest

from embedded_toolkit.core.flash import FlashLayout, Partition


@pytest.mark.parametrize("field", ["base", "size", "alignment", "version"])
@pytest.mark.parametrize("value", [True, 4096.0, "4096", None])
def test_layout_requires_explicit_integer_fields(field, value):
    document = {"base": 0, "size": 4096, "alignment": 1, "partitions": []}
    document[field] = value
    with pytest.raises(ValueError, match=f"Flash.{field}.*integer"):
        FlashLayout.from_json(json.dumps(document))


@pytest.mark.parametrize("field", ["start", "size", "alignment", "fill"])
@pytest.mark.parametrize("value", [False, 1.0, "1", None])
def test_partition_integer_errors_locate_row_and_column(field, value):
    partition = {"name": "APP", "start": 0, "size": 1, field: value}
    document = {"base": 0, "size": 4096, "partitions": [partition]}
    with pytest.raises(ValueError, match=rf"partitions\[0\].{field}.*integer"):
        FlashLayout.from_json(json.dumps(document))


@pytest.mark.parametrize("field", ["name", "description", "firmware"])
def test_partition_text_errors_are_locatable(field):
    partition = {"name": "APP", "start": 0, "size": 1, field: 42}
    document = {"base": 0, "size": 4096, "partitions": [partition]}
    with pytest.raises(ValueError, match=rf"partitions\[0\].{field}.*text"):
        FlashLayout.from_json(json.dumps(document))


@pytest.mark.parametrize(
    "text, message",
    [
        ('{"base":0,"base":4096,"size":4096,"partitions":[]}', "Duplicate.*base"),
        ('{"base":0,"size":NaN,"partitions":[]}', "Non-finite.*NaN"),
        ('{"base":0,"size":Infinity,"partitions":[]}', "Non-finite.*Infinity"),
        ('{"base":0,"size":4096,"partitions":[false]}', r"partitions\[0\].*object"),
        ('{"base":0,"size":4096,"partitions":[{"unknown":1}]}', "invalid fields"),
        ('{"base":0,"size":4096,"partitions":[],"unknown":1}', "invalid fields"),
    ],
)
def test_json_schema_rejects_ambiguous_or_malformed_values(text, message):
    with pytest.raises(ValueError, match=message):
        FlashLayout.from_json(text)


def test_editing_can_load_missing_firmware_without_weakening_merge_checks(tmp_path):
    layout = FlashLayout(
        0, 4096, partitions=[Partition("APP", 0, 4096, firmware=str(tmp_path / "missing.bin"))]
    )
    editable = FlashLayout.from_json(layout.to_json(), check_files=False)
    assert editable.partitions[0].firmware.endswith("missing.bin")
    with pytest.raises(FileNotFoundError):
        editable.validate()


def test_direct_models_have_the_same_array_limits():
    for partitions in [None, [None], [Partition("A", 0, 1)] * 4097]:
        with pytest.raises(ValueError, match="partitions"):
            FlashLayout(0, 4096, partitions=partitions).validate()


def test_deeply_nested_json_is_reported_clearly():
    with pytest.raises(ValueError, match="nesting"):
        FlashLayout.from_json("[" * 2000 + "0" + "]" * 2000)
