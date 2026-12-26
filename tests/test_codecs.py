# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""Unit tests for shared wire codecs, strict JSON helpers, and timeout/status types."""

import json
from enum import StrEnum
from http import HTTPStatus
from typing import cast

import httpx2
import pytest
import respx2

import pachinko_client._codecs as codecs_mod
from pachinko_client import PachinkoClient
from pachinko_client._codecs import (
    MAX_RANK,
    MIN_RANK,
    JsonObjectReader,
    LeaseId,
    coerce_lease_id,
    decode_payload,
    encode_path_segment,
    encode_payload,
    parse_json_object,
    validate_identifier,
    validate_rank,
)
from pachinko_client._errors import (
    BODY_EXCERPT_MAX_CHARS,
    InvalidArgumentError,
    ProtocolError,
    truncate_body_excerpt,
)
from pachinko_client._types import (
    DEFAULT_TIMEOUT,
    ClientTimeout,
    HealthStatus,
    ReadinessStatus,
)

VALID_UUIDV7 = "0195c1e0-7c00-7000-8000-000000000001"
VALID_UUIDV4 = "550e8400-e29b-41d4-a716-446655440000"
HTTP_OK = 200
SAMPLE_COUNT = 3
DEFAULT_CONNECT_TIMEOUT = 5.0
DEFAULT_READ_TIMEOUT = 35.0
DEFAULT_WRITE_TIMEOUT = 10.0
DEFAULT_POOL_TIMEOUT = 5.0


class _SampleEnum(StrEnum):
    ALPHA = "alpha"
    BETA = "beta"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("orders", "orders"),
        ("a/b", "a%2Fb"),
        ("100%", "100%25"),
        ("q?x=1", "q%3Fx%3D1"),
        ("a#b", "a%23b"),
        ("a+b", "a%2Bb"),
        ("hello world", "hello%20world"),
        ("é", "%C3%A9"),
        ("日本", "%E6%97%A5%E6%9C%AC"),
        ("k-\U0001f680", "k-%F0%9F%9A%80"),
        ("%2F", "%252F"),
        (".", "%2E"),
        ("..", "%2E%2E"),
        ("...", "..."),
        (".hidden", ".hidden"),
    ],
)
def test_encode_path_segment_table(raw: str, expected: str) -> None:
    """Path-segment encoder encodes reserved chars once and protects `.` and `..`."""
    assert encode_path_segment(raw) == expected


@pytest.mark.parametrize("bad", ["", "\ud800", "a\udfff", 123, None, b"abc"])
def test_encode_path_segment_rejects_invalid_values(bad: object) -> None:
    """Empty strings, non-strings, and lone surrogates fail with InvalidArgumentError."""
    with pytest.raises(InvalidArgumentError):
        encode_path_segment(cast("str", bad))


def test_validate_identifier_rules() -> None:
    """Identifiers require strict UTF-8 and obey allow_empty."""
    assert validate_identifier("a/b 日本", field="pocket_key") == "a/b 日本"
    assert validate_identifier("", field="record_key", allow_empty=True) == ""

    with pytest.raises(InvalidArgumentError, match="pocket_key"):
        validate_identifier("", field="pocket_key")
    with pytest.raises(InvalidArgumentError, match="consumer_id"):
        validate_identifier("bad\ud800id", field="consumer_id")
    bad_value: object = 42
    with pytest.raises(InvalidArgumentError, match="record_key"):
        validate_identifier(cast("str", bad_value), field="record_key")


@pytest.mark.parametrize(
    ("raw_bytes", "expected_b64"),
    [
        (b"", ""),
        (b"a", "YQ=="),
        (b"ab", "YWI="),
        (b"abc", "YWJj"),
        (b"\x00\xff\x10", "AP8Q"),
    ],
)
def test_encode_and_decode_payload_roundtrip(raw_bytes: bytes, expected_b64: str) -> None:
    """Payload base64 codec round-trips empty and binary payloads canonically."""
    encoded = encode_payload(raw_bytes)
    assert encoded == expected_b64
    assert decode_payload(encoded) == raw_bytes


def test_encode_and_decode_all_byte_values_roundtrip() -> None:
    """All 256 byte values round-trip losslessly through canonical base64."""
    payload = bytes(range(256))
    encoded = encode_payload(payload)
    assert encoded.isascii()
    assert decode_payload(encoded) == payload


@pytest.mark.parametrize("bad_payload", ["abc", bytearray(b"abc"), memoryview(b"abc"), 1, None])
def test_encode_payload_rejects_non_bytes(bad_payload: object) -> None:
    """encode_payload accepts strictly bytes."""
    with pytest.raises(InvalidArgumentError):
        encode_payload(cast("bytes", bad_payload))


@pytest.mark.parametrize(
    "bad_encoded",
    [
        123,
        None,
        b"YWJj",
        "YWJ",
        "YWJj=",
        "====",
        "YWJj\n",
        " YWJj",
        "YW Jj",
        "日本",
        "AB==",
        "YWJ=",
        "-_==",
        "abc_",
    ],
)
def test_decode_payload_rejects_non_canonical_and_malformed(bad_encoded: object) -> None:
    """decode_payload enforces version-independent canonical RFC 4648 padded base64."""
    with pytest.raises(InvalidArgumentError):
        decode_payload(cast("str", bad_encoded))


@pytest.mark.parametrize("valid_rank", [MIN_RANK, -1, 0, 1, MAX_RANK])
def test_validate_rank_accepts_signed_int64_bounds(valid_rank: int) -> None:
    """Signed 64-bit integer bounds are accepted inclusively on input and JSON reader."""
    assert validate_rank(valid_rank) == valid_rank
    reader = parse_json_object(json.dumps({"rank": valid_rank}).encode(), status_code=HTTP_OK)
    assert reader.require_rank("rank") == valid_rank


@pytest.mark.parametrize(
    "bad_rank",
    [
        MIN_RANK - 1,
        MAX_RANK + 1,
        pytest.param(10**5000, id="huge-pos-int"),
        pytest.param(-(10**5000), id="huge-neg-int"),
        True,
        False,
        1.0,
        "1",
        None,
    ],
)
def test_validate_rank_and_response_rank_reject_invalid(bad_rank: object) -> None:
    """Out-of-range (including huge ints), bool, and non-int ranks fail cleanly."""
    with pytest.raises(InvalidArgumentError):
        validate_rank(cast("int", bad_rank))
    reader = JsonObjectReader(
        _data={"rank": bad_rank},
        status_code=HTTP_OK,
        body_excerpt="rank-body",
    )
    with pytest.raises(ProtocolError) as exc_info:
        reader.require_rank("rank")
    assert exc_info.value.status_code == HTTP_OK
    assert exc_info.value.body_excerpt == "rank-body"


@pytest.mark.parametrize("raw_uuid", [VALID_UUIDV7, VALID_UUIDV4])
def test_lease_id_and_coerce_lease_id_accept_valid_shapes(raw_uuid: str) -> None:
    """LeaseId accepts 36-char lower-case UUIDs (v7 and non-v7); coerce accepts LeaseId or str."""
    lease_id = LeaseId(raw_uuid)
    assert lease_id.value == raw_uuid
    assert str(lease_id) == raw_uuid
    assert coerce_lease_id(raw_uuid) == lease_id
    assert coerce_lease_id(lease_id) is lease_id
    reader = parse_json_object(json.dumps({"lease_id": raw_uuid}).encode(), status_code=HTTP_OK)
    assert reader.require_lease_id("lease_id") == lease_id


@pytest.mark.parametrize(
    "bad_lease_id",
    [
        "",
        VALID_UUIDV7.upper(),
        "0195c1e0-7c00-7000-8000-00000000000A",
        "0195c1e07c0070008000000000000001",
        "0195c1e0-7c00-7000-8000-00000000000g",
        f"{VALID_UUIDV7}\n",
        f" {VALID_UUIDV7}",
        123,
        None,
    ],
)
def test_lease_id_and_coerce_reject_invalid_shapes(bad_lease_id: object) -> None:
    """Invalid lease-id shapes fail fast with InvalidArgumentError / ProtocolError."""
    with pytest.raises(InvalidArgumentError):
        LeaseId(cast("str", bad_lease_id))
    with pytest.raises(InvalidArgumentError):
        coerce_lease_id(cast("str", bad_lease_id))
    reader = JsonObjectReader(
        _data={"lease_id": bad_lease_id},
        status_code=HTTP_OK,
        body_excerpt="lease-body",
    )
    with pytest.raises(ProtocolError) as exc_info:
        reader.require_lease_id("lease_id")
    assert exc_info.value.status_code == HTTP_OK
    assert exc_info.value.body_excerpt == "lease-body"


def test_json_object_reader_accepts_valid_nested_fields_and_ignores_extra_keys() -> None:
    """JsonObjectReader extracts typed fields, nested object lists, and ignores extra keys."""
    expected_records: list[dict[str, object]] = [
        {"record_key": "r1", "rank": 0, "payload": "YWJj", "mark": "alpha", "extra": True},
        {"record_key": "", "rank": MAX_RANK, "payload": "", "mark": "beta"},
    ]
    body_obj: dict[str, object] = {
        "name": "ok",
        "count": SAMPLE_COUNT,
        "expires_at": 0,
        "kind": "alpha",
        "outcomes": ["alpha", "beta"],
        "lease_id": VALID_UUIDV7,
        "records": expected_records,
        "extra": 9,
    }
    body = json.dumps(body_obj)
    reader = parse_json_object(body.encode("utf-8"), status_code=HTTP_OK)
    assert isinstance(reader, JsonObjectReader)
    assert reader.status_code == HTTP_OK
    assert reader.body_excerpt == body[:BODY_EXCERPT_MAX_CHARS]
    assert reader.require_str("name") == "ok"
    assert reader.require_int("count") == SAMPLE_COUNT
    assert reader.require_non_negative_int("expires_at") == 0
    assert reader.require_enum("kind", _SampleEnum) is _SampleEnum.ALPHA
    assert reader.require_enum_list("outcomes", _SampleEnum) == (
        _SampleEnum.ALPHA,
        _SampleEnum.BETA,
    )
    assert reader.require_lease_id("lease_id") == LeaseId(VALID_UUIDV7)

    nested = reader.require_object_list("records")
    assert len(nested) == len(expected_records)
    assert nested[0].status_code == HTTP_OK
    assert nested[0].body_excerpt == reader.body_excerpt
    assert nested[0].require_str("record_key") == "r1"
    assert nested[0].require_rank("rank") == 0
    assert nested[0].require_payload("payload") == b"abc"
    assert nested[0].require_enum("mark", _SampleEnum) is _SampleEnum.ALPHA
    assert nested[1].require_str("record_key") == ""
    assert nested[1].require_rank("rank") == MAX_RANK
    assert nested[1].require_payload("payload") == b""
    assert nested[1].require_enum("mark", _SampleEnum) is _SampleEnum.BETA


@pytest.mark.parametrize("constant", [b"NaN", b"Infinity", b"-Infinity"])
def test_parse_json_object_rejects_non_standard_constants(constant: bytes) -> None:
    """NaN, Infinity, and -Infinity are rejected with ProtocolError."""
    body = b'{"x": ' + constant + b"}"
    with pytest.raises(ProtocolError) as exc_info:
        parse_json_object(body, status_code=HTTP_OK)
    assert exc_info.value.status_code == HTTP_OK
    assert exc_info.value.body_excerpt == body.decode("utf-8")


def test_json_object_reader_fail_closed_and_old_free_helpers_removed() -> None:
    """Malformed JSON, bad field types, and non-object items fail closed with ProtocolError."""
    for removed_name in (
        "require_str_field",
        "require_int_field",
        "require_non_negative_int_field",
        "require_list_field",
        "require_enum_field",
        "decode_response_rank",
        "decode_response_payload",
        "decode_response_lease_id",
    ):
        assert not hasattr(codecs_mod, removed_name), removed_name

    with pytest.raises(ProtocolError):
        parse_json_object(b"not-json", status_code=HTTP_OK)
    with pytest.raises(ProtocolError):
        parse_json_object(b"[]", status_code=HTTP_OK)

    huge_int_body = b'{"n": ' + (b"9" * 5000) + b"}"
    with pytest.raises(ProtocolError) as huge_err:
        parse_json_object(huge_int_body, status_code=HTTP_OK)
    assert huge_err.value.status_code == HTTP_OK
    assert huge_err.value.body_excerpt is not None
    assert len(huge_err.value.body_excerpt) == BODY_EXCERPT_MAX_CHARS

    deeply_nested = (b"[" * 2000) + (b"]" * 2000)
    with pytest.raises(ProtocolError) as nested_err:
        parse_json_object(deeply_nested, status_code=HTTP_OK)
    assert nested_err.value.status_code == HTTP_OK

    invalid_utf8 = b'{"k": "bad\xff\xfe"}'
    with pytest.raises(ProtocolError) as utf8_err:
        parse_json_object(invalid_utf8, status_code=HTTP_OK)
    assert utf8_err.value.status_code == HTTP_OK
    assert utf8_err.value.body_excerpt == '{"k": "bad\ufffd\ufffd"}'

    reader = parse_json_object(
        json.dumps(
            {
                "flag": True,
                "neg": -1,
                "num": 7,
                "kind": "unknown",
                "not_list": "abc",
                "bad_enum_list_type": [1],
                "bad_enum_list_val": ["alpha", "bogus"],
                "bad_payload": "YWJj=",
                "bad_records": [{"ok": True}, "not-an-object"],
            }
        ).encode("utf-8"),
        status_code=HTTP_OK,
    )
    for bad_call in (
        lambda: reader.require_str("missing"),
        lambda: reader.require_str("num"),
        lambda: reader.require_int("missing"),
        lambda: reader.require_int("flag"),
        lambda: reader.require_non_negative_int("flag"),
        lambda: reader.require_non_negative_int("neg"),
        lambda: reader.require_enum("kind", _SampleEnum),
        lambda: reader.require_enum_list("not_list", _SampleEnum),
        lambda: reader.require_enum_list("bad_enum_list_type", _SampleEnum),
        lambda: reader.require_enum_list("bad_enum_list_val", _SampleEnum),
        lambda: reader.require_payload("bad_payload"),
        lambda: reader.require_payload("num"),
        lambda: reader.require_object_list("not_list"),
        lambda: reader.require_object_list("bad_records"),
    ):
        with pytest.raises(ProtocolError) as err:
            bad_call()
        assert err.value.status_code == HTTP_OK
        assert err.value.body_excerpt == reader.body_excerpt


def test_truncate_body_excerpt_caps_at_256_chars() -> None:
    """ProtocolError body_excerpt helper returns None on empty and truncates at 256 chars."""
    assert truncate_body_excerpt(None) is None
    assert truncate_body_excerpt("") is None
    short = "x" * BODY_EXCERPT_MAX_CHARS
    assert truncate_body_excerpt(short) == short
    long_text = "é" * (BODY_EXCERPT_MAX_CHARS + 50)
    truncated = truncate_body_excerpt(long_text)
    assert truncated is not None
    assert len(truncated) == BODY_EXCERPT_MAX_CHARS


def test_client_timeout_and_probe_result_types() -> None:
    """DEFAULT_TIMEOUT, ClientTimeout validation, HealthStatus, and ReadinessStatus work."""
    expected_default = ClientTimeout(
        connect=DEFAULT_CONNECT_TIMEOUT,
        read=DEFAULT_READ_TIMEOUT,
        write=DEFAULT_WRITE_TIMEOUT,
        pool=DEFAULT_POOL_TIMEOUT,
    )
    assert expected_default == DEFAULT_TIMEOUT
    disabled = ClientTimeout(connect=None, read=None, write=None, pool=None)
    assert disabled.read is None
    assert HealthStatus().ok is True
    assert ReadinessStatus(ready=True) == ReadinessStatus(ready=True, message=None)
    assert ReadinessStatus(ready=False, message="starting").message == "starting"


@pytest.mark.parametrize(
    "bad_phase",
    [
        True,
        False,
        0,
        -1,
        -0.5,
        float("nan"),
        float("inf"),
        float("-inf"),
        pytest.param(10**400, id="overflow-int"),
        pytest.param(10**5000, id="huge-pos-int"),
        pytest.param(-(10**5000), id="huge-neg-int"),
        "5",
    ],
)
def test_client_timeout_rejects_invalid_phase_values(bad_phase: object) -> None:
    """ClientTimeout rejects bool, non-numeric, non-finite, huge-int, and non-positive values."""
    with pytest.raises(InvalidArgumentError):
        ClientTimeout(read=cast("float | None", bad_phase))


class _RouteProbeClient(PachinkoClient):
    """Test subclass exposing `_request` to verify `PachinkoClient` URL merging on the wire."""

    async def probe_route(self, method: str, route_path: str) -> httpx2.Response:
        return await self._request(method, route_path)


@pytest.mark.parametrize(
    ("base_url", "segment", "expected_raw_path"),
    [
        ("http://pachinko.invalid", ".", b"/consumers/%2E/pull"),
        ("http://pachinko.invalid", "..", b"/consumers/%2E%2E/pull"),
        ("http://pachinko.invalid/api/v1", ".", b"/api/v1/consumers/%2E/pull"),
        ("http://pachinko.invalid/api/v1", "..", b"/api/v1/consumers/%2E%2E/pull"),
    ],
)
async def test_dot_segments_survive_url_normalization_over_respx2(
    respx2_router: respx2.MockRouter,
    base_url: str,
    segment: str,
    expected_raw_path: bytes,
) -> None:
    """`.` and `..` encoded as `%2E` and `%2E%2E` survive PachinkoClient owned and supplied."""
    encoded = encode_path_segment(segment)
    route_path = f"/consumers/{encoded}/pull"
    route = respx2_router.route(method="POST", host="pachinko.invalid").respond(
        HTTPStatus.OK,
        json={},
    )

    async with _RouteProbeClient(base_url) as owned_client:
        owned_response = await owned_client.probe_route("POST", route_path)
    assert owned_response.status_code == HTTPStatus.OK

    async with (
        httpx2.AsyncClient() as supplied,
        _RouteProbeClient(base_url, http_client=supplied) as supplied_client,
    ):
        supplied_response = await supplied_client.probe_route("POST", route_path)
    assert supplied_response.status_code == HTTPStatus.OK

    assert [call.request.url.raw_path for call in route.calls] == [
        expected_raw_path,
        expected_raw_path,
    ]
