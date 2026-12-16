"""Validate real HTTP responses against the canonical `openapi.yaml`.

Only responses are validated, never requests: several scenarios deliberately
send invalid input (CIDR, host names), and the contract documents the problem
that answers it. `openapi-core` has no `httpx` integration, so the two small
adapters below wrap `httpx.Response` and the request it answers.
"""

import copy
import json
from dataclasses import dataclass, field
from typing import Any

import httpx
import yaml
from openapi_core import Config, OpenAPI
from openapi_core.datatypes import RequestParameters

from app.main import OPENAPI_PATH

type DocumentedResponse = tuple[str, int, str | None]

UNROUTED_PATH = "/__unrouted__"
UNROUTED_OPERATION = "<unrouted>"

_PREFIX = "/api/v1/geolocation/"
_ME_PATH = f"{_PREFIX}me"
_BY_IP_PATH = f"{_PREFIX}{{ip}}"
_PROBLEM = "application/problem+json"


def load_document() -> dict[str, Any]:
    """The canonical contract, parsed straight from the file."""
    with OPENAPI_PATH.open(encoding="utf-8") as file:
        document = yaml.safe_load(file)
    assert isinstance(document, dict)
    return document


def _path_pattern(url_path: str) -> str:
    """The template a request path belongs to, never matched by `openapi-core`."""
    if url_path == _ME_PATH:
        return _ME_PATH
    if url_path.startswith(_PREFIX):
        return _BY_IP_PATH
    return UNROUTED_PATH


@dataclass
class _Request:
    """Only what `openapi-core` needs to pick the operation by its template."""

    path_pattern: str
    host_url: str = "http://testserver"
    method: str = "get"
    body: bytes | None = None
    content_type: str = ""
    parameters: RequestParameters = field(default_factory=RequestParameters)

    @property
    def path(self) -> str:
        return self.path_pattern


@dataclass(frozen=True)
class _Response:
    source: httpx.Response

    @property
    def status_code(self) -> int:
        return self.source.status_code

    @property
    def content_type(self) -> str:
        return str(self.source.headers.get("content-type", "")).lower()

    @property
    def headers(self) -> httpx.Headers:
        # Case-insensitive, unlike `dict(headers)`, so `Cache-Control` matches.
        return self.source.headers

    @property
    def data(self) -> bytes:
        return self.source.content


def _with_unrouted_operation(spec: dict[str, Any]) -> dict[str, Any]:
    """A copy whose in-memory-only path documents the `RouteNotFound` response."""
    extended = copy.deepcopy(spec)
    extended["paths"][UNROUTED_PATH] = {
        "get": {
            "operationId": UNROUTED_OPERATION,
            "responses": {"404": {"$ref": "#/components/responses/RouteNotFound"}},
        }
    }
    return extended


def _operation_ids(spec: dict[str, Any]) -> dict[str, str]:
    return {
        path: item["get"]["operationId"]
        for path, item in spec["paths"].items()
        if "get" in item
    }


def _problem_codes(response: dict[str, Any]) -> list[str]:
    schema = response["content"][_PROBLEM]["schema"]
    codes: list[str] = []
    for member in schema["allOf"]:
        codes.extend(member.get("properties", {}).get("code", {}).get("enum", []))
    return codes


def _resolve(spec: dict[str, Any], node: dict[str, Any]) -> dict[str, Any]:
    ref = node.get("$ref")
    if ref is None:
        return node
    target: Any = spec
    for part in ref.removeprefix("#/").split("/"):
        target = target[part]
    assert isinstance(target, dict)
    return target


class ContractValidator:
    """One `openapi-core` validator that remembers what it accepted."""

    def __init__(self, spec: dict[str, Any]) -> None:
        self._spec = _with_unrouted_operation(spec)
        self._openapi = OpenAPI.from_dict(
            self._spec,
            # Without it a problem body stays raw bytes and never validates.
            config=Config(extra_media_type_deserializers={_PROBLEM: json.loads}),
        )
        self._operations = _operation_ids(self._spec)
        self._recorded: set[DocumentedResponse] = set()

    @property
    def recorded(self) -> frozenset[DocumentedResponse]:
        return frozenset(self._recorded)

    def validate(self, response: httpx.Response) -> None:
        """Raise the `openapi-core` error if the response breaks the contract."""
        pattern = _path_pattern(response.request.url.path)
        self._openapi.validate_response(_Request(pattern), _Response(response))
        code = None
        if response.headers.get("content-type", "").startswith(_PROBLEM):
            code = response.json()["code"]
        self._recorded.add((self._operations[pattern], response.status_code, code))

    def documented(self) -> frozenset[DocumentedResponse]:
        """Every `(operation, status, code)` the document promises."""
        pairs: set[DocumentedResponse] = set()
        for path, operation_id in self._operations.items():
            responses = self._spec["paths"][path]["get"]["responses"]
            for status, node in responses.items():
                resolved = _resolve(self._spec, node)
                if _PROBLEM in resolved.get("content", {}):
                    pairs.update(
                        (operation_id, int(status), code)
                        for code in _problem_codes(resolved)
                    )
                else:
                    pairs.add((operation_id, int(status), None))
        return frozenset(pairs)


def missing_pairs(
    documented: frozenset[DocumentedResponse], recorded: frozenset[DocumentedResponse]
) -> frozenset[DocumentedResponse]:
    """The documented responses no validated response has exercised."""
    return documented - recorded
