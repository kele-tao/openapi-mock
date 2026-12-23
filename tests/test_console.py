"""The built-in web console at /__mock: its model, its page and its HTTP behaviour."""

from __future__ import annotations

import json
import pathlib
import time
import urllib.error
import urllib.request

from conftest import running

from openapi_mock.console import (
    CONSOLE_API_PATH,
    CONSOLE_PATH,
    build_payload,
    console_flags,
    render_console_html,
    stringify,
    type_label,
)
from openapi_mock.loader import load_spec
from openapi_mock.requests import request_body_schema, response_schema
from openapi_mock.validator import validate


def fetch(url: str, method: str = "GET") -> tuple[int, dict[str, str], str]:
    """One request against the live server; returns (status, headers, body text)."""
    request = urllib.request.Request(url, method=method)  # noqa: S310
    try:
        with urllib.request.urlopen(request, timeout=5) as response:  # noqa: S310
            return response.status, dict(response.headers.items()), response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers.items()), exc.read().decode("utf-8")


def payload_of(petstore: pathlib.Path) -> dict:
    return build_payload(load_spec(petstore), base_url="http://127.0.0.1:8787", seed=42)


def test_console_page_is_served(server) -> None:
    status, headers, body = fetch(server.base_url + CONSOLE_PATH)
    assert status == 200
    assert headers["Content-Type"].startswith("text/html")
    assert "openapi-mock console" in body
    assert "console-data" in body
    assert "Petstore Orders API" in body


def test_console_has_no_external_assets(server) -> None:
    """Offline by design: the page must not pull a font, a script or a stylesheet."""
    _, _, body = fetch(server.base_url + CONSOLE_PATH)
    assert "<script src" not in body
    assert "<link" not in body
    assert "cdn." not in body
    assert "@import" not in body


def test_console_trailing_slash_is_the_same_page(server) -> None:
    first = fetch(server.base_url + CONSOLE_PATH)
    second = fetch(server.base_url + CONSOLE_PATH + "/")
    assert first[0] == second[0] == 200
    assert first[2] == second[2]


def test_console_api_model_counts(petstore: pathlib.Path) -> None:
    payload = payload_of(petstore)
    assert payload["stats"] == {
        "operations": 17,
        "secured": 15,
        "deprecated": 1,
        "complexity": 1517,
        "warnings": 0,
    }
    assert payload["spec"]["title"] == "Petstore Orders API"
    assert payload["spec"]["openapi"] == "3.0.3"
    assert payload["spec"]["seed"] == 42
    assert payload["tags"] == ["pets", "orders", "customers", "ops"]
    assert [scheme["name"] for scheme in payload["securitySchemes"]] == ["bearerAuth", "apiKey"]


def test_console_api_is_served_as_json(server) -> None:
    status, headers, body = fetch(server.base_url + CONSOLE_API_PATH)
    assert status == 200
    assert headers["Content-Type"].startswith("application/json")
    payload = json.loads(body)
    assert len(payload["operations"]) == 17
    assert payload["spec"]["baseUrl"] == server.base_url


def test_console_api_is_byte_stable(server) -> None:
    first = fetch(server.base_url + CONSOLE_API_PATH)[2]
    second = fetch(server.base_url + CONSOLE_API_PATH)[2]
    assert first == second


def test_console_operation_lists_parameters_and_responses(petstore: pathlib.Path) -> None:
    payload = payload_of(petstore)
    operations = {item["id"]: item for item in payload["operations"]}
    get_pet = operations["getPet"]
    assert get_pet["method"] == "GET"
    assert get_pet["path"] == "/pets/{petId}"
    assert get_pet["response"] == "200 object:11"
    assert get_pet["auth"] == "bearerAuth"
    pet_id = get_pet["parameters"][0]
    assert pet_id["name"] == "petId"
    assert pet_id["location"] == "path"
    assert pet_id["required"] is True
    assert pet_id["type"] == "string · uuid"
    assert pet_id["example"]
    statuses = [item["status"] for item in get_pet["responses"]]
    assert statuses == ["200", "404"]
    assert get_pet["responses"][0]["example"]["id"]


def test_console_marks_deprecated_operations(petstore: pathlib.Path) -> None:
    operations = {item["id"]: item for item in payload_of(petstore)["operations"]}
    assert operations["deletePet"]["deprecated"] is True
    assert operations["listPets"]["deprecated"] is False
    assert operations["deletePet"]["responses"][0]["label"] == "no body"


def test_console_prefills_request_bodies(petstore: pathlib.Path) -> None:
    operations = {item["id"]: item for item in payload_of(petstore)["operations"]}
    body = operations["createPet"]["requestBody"]
    assert body["mediaType"] == "application/json"
    assert body["required"] is True
    assert isinstance(body["example"], dict)
    assert body["example"]["name"]
    assert operations["listPets"]["requestBody"] is None


def test_console_prefilled_examples_satisfy_the_spec(petstore: pathlib.Path) -> None:
    """Every example the console offers must pass the same validator a request does."""
    spec = load_spec(petstore)
    payload = build_payload(spec, base_url="http://127.0.0.1:8787", seed=42)
    checked = 0
    for operation, model in zip(spec.operations, payload["operations"], strict=True):
        body_schema = request_body_schema(operation)
        if model["requestBody"] is not None and body_schema is not None:
            assert validate(model["requestBody"]["example"], body_schema, "body") == []
            checked += 1
        for response in model["responses"]:
            example = response["example"]
            if example is None:
                continue
            schema = response_schema(operation, response["status"])
            if schema is None:
                continue
            assert validate(example, schema, "response") == [], operation.operation_id
            checked += 1
    assert checked >= 25


def test_console_prefilled_request_is_accepted_by_the_server(
    server, petstore: pathlib.Path
) -> None:
    """The values the console prefills produce a 2xx, not a 422."""
    payload = payload_of(petstore)
    target = next(item for item in payload["operations"] if item["id"] == "listPets")
    query = "&".join(
        param["name"] + "=" + param["example"]
        for param in target["parameters"]
        if param["location"] == "query"
    )
    status, _, _ = fetch(server.base_url + target["path"] + "?" + query)
    assert status == 200

    create = next(item for item in payload["operations"] if item["id"] == "createPet")
    request = urllib.request.Request(  # noqa: S310
        server.base_url + create["path"],
        data=json.dumps(create["requestBody"]["example"]).encode("utf-8"),
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=5) as response:  # noqa: S310
        assert response.status == 201


def test_console_flags_only_list_non_default_options(petstore: pathlib.Path) -> None:
    assert console_flags() == []
    spec = load_spec(petstore)
    payload = build_payload(
        spec,
        base_url="http://127.0.0.1:8787",
        seed=7,
        latency_ms=50,
        error_rate=0.1,
        stateful=True,
        cors=True,
    )
    assert payload["spec"]["flags"] == ["latency 50ms", "error-rate 0.1", "stateful", "cors"]
    assert payload["spec"]["seed"] == 7


def test_console_escapes_spec_strings(tmp_path: pathlib.Path) -> None:
    """A hostile title or summary must never become markup in the page."""
    payload = {
        "openapi": "3.0.3",
        "info": {"title": "<script>alert('x')</script>", "version": "1.0.0"},
        "paths": {
            "/x": {
                "get": {
                    "operationId": "x",
                    "summary": "</script><img src=x onerror=alert(1)>",
                    "responses": {"200": {"description": "ok"}},
                }
            }
        },
    }
    spec_path = tmp_path / "hostile.json"
    spec_path.write_text(json.dumps(payload), encoding="utf-8")
    spec = load_spec(spec_path)
    page = render_console_html(build_payload(spec, base_url="http://127.0.0.1:1"))
    assert "<script>alert" not in page
    assert "onerror=alert" in page  # kept as data, never as markup
    assert "\\u003c/script\\u003e" in page
    assert "<title>&lt;script&gt;alert(&#x27;x&#x27;)&lt;/script&gt;" in page


def test_console_answers_before_latency_and_error_injection(petstore: pathlib.Path) -> None:
    with running(petstore, latency_ms=300, error_rate=1.0) as instance:
        started = time.perf_counter()
        status, _, _ = fetch(instance.base_url + CONSOLE_PATH)
        elapsed = (time.perf_counter() - started) * 1000
        assert status == 200
        assert elapsed < 250
        assert fetch(instance.base_url + CONSOLE_API_PATH)[0] == 200


def test_console_traffic_is_not_recorded(petstore: pathlib.Path, tmp_path: pathlib.Path) -> None:
    from openapi_mock.requests import read_log

    log = tmp_path / "requests.log"
    with running(petstore, record_path=log) as instance:
        fetch(instance.base_url + CONSOLE_PATH)
        fetch(instance.base_url + CONSOLE_API_PATH)
        fetch(instance.base_url + "/health")
    records = read_log(log)
    assert len(records) == 1
    assert records[0][1].path == "/health"


def test_console_only_answers_get(server) -> None:
    status, headers, body = fetch(server.base_url + CONSOLE_PATH, method="POST")
    assert status == 405
    assert headers["Content-Type"].startswith("application/problem+json")
    assert json.loads(body)["title"] == "Method Not Allowed"


def test_console_head_returns_headers_without_body(server) -> None:
    status, headers, body = fetch(server.base_url + CONSOLE_PATH, method="HEAD")
    assert status == 200
    assert body == ""
    assert int(headers["Content-Length"]) > 10_000


def test_console_works_when_stateful(petstore: pathlib.Path) -> None:
    with running(petstore, stateful=True) as instance:
        assert fetch(instance.base_url + CONSOLE_PATH)[0] == 200
        request = urllib.request.Request(  # noqa: S310
            instance.base_url + "/pets",
            data=json.dumps({"name": "Nori", "status": "available"}).encode("utf-8"),
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(request, timeout=5) as response:  # noqa: S310
            assert response.status == 201
        assert fetch(instance.base_url + CONSOLE_API_PATH)[0] == 200


def test_console_path_wins_over_a_spec_route_of_the_same_name(tmp_path: pathlib.Path) -> None:
    payload = {
        "openapi": "3.0.3",
        "info": {"title": "Collide", "version": "1.0.0"},
        "paths": {
            "/__mock": {
                "get": {
                    "operationId": "collide",
                    "responses": {
                        "200": {
                            "description": "ok",
                            "content": {"application/json": {"schema": {"type": "object"}}},
                        }
                    },
                }
            }
        },
    }
    spec_path = tmp_path / "collide.json"
    spec_path.write_text(json.dumps(payload), encoding="utf-8")
    with running(spec_path) as instance:
        status, headers, body = fetch(instance.base_url + CONSOLE_PATH)
        assert status == 200
        assert headers["Content-Type"].startswith("text/html")
        assert "console-data" in body


def test_type_label_describes_format_and_enum() -> None:
    assert type_label({"type": "string", "format": "uuid"}) == "string · uuid"
    assert type_label({"type": "string", "enum": ["a", "b"]}) == 'string · enum ["a", "b"]'
    assert type_label({"type": "integer", "minimum": 1}) == "integer"
    assert type_label({}) == "any"
    assert type_label(None) == "any"


def test_stringify_renders_wire_values() -> None:
    assert stringify(None) == ""
    assert stringify(True) == "true"
    assert stringify(20) == "20"
    assert stringify(["a", "b"]) == "a,b"
    assert stringify({"k": 1}) == '{"k": 1}'


def test_console_model_covers_every_operation(petstore: pathlib.Path) -> None:
    """One console record per spec operation, in table order, keyed by method + path."""
    spec = load_spec(petstore)
    payload = build_payload(spec, base_url="http://127.0.0.1:8787", seed=42)
    assert [item["id"] for item in payload["operations"]] == [
        operation.operation_id for operation in spec.operations
    ]
    keys = {(item["method"], item["path"]) for item in payload["operations"]}
    assert len(keys) == len(spec.operations)
    for item in payload["operations"]:
        assert item["summary"] or item["path"]
        assert item["responses"], item["id"]
