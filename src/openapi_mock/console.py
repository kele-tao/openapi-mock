"""The built-in web console served at /__mock: a JSON model and one HTML page.

The console is a single self-contained document: no CDN, no build step, no
third-party JavaScript. Its model is built from the same resolved spec the server
answers with, so what the page documents and what a request returns cannot drift.
"""

from __future__ import annotations

import html
import json
from typing import Any

from .generate import Generator
from .loader import Operation, Spec
from .report import auth_label, operation_complexity, response_label, response_schema_of
from .schema import merge_all_of, schema_label, schema_type

CONSOLE_PATH = "/__mock"
CONSOLE_API_PATH = "/__mock/api.json"

NO_BODY_STATUSES = {204, 205, 304}


# ---------------------------------------------------------------------------
# Model
# ---------------------------------------------------------------------------


def _short_json(value: Any) -> str:
    text = json.dumps(value, ensure_ascii=False)
    return text if len(text) <= 40 else text[:37] + "..."


def type_label(schema: Any) -> str:
    """Human type of a schema: kind, format and enum values in one string."""
    if not isinstance(schema, dict) or not schema:
        return "any"
    merged = merge_all_of(schema)
    kind = schema_type(merged) or "any"
    bits = [kind]
    fmt = merged.get("format")
    if isinstance(fmt, str):
        bits.append(fmt)
    enum = merged.get("enum")
    if isinstance(enum, list) and enum:
        shown = ", ".join(_short_json(item) for item in enum[:6])
        if len(enum) > 6:
            shown += ", ..."
        bits.append("enum [" + shown + "]")
    return " · ".join(bits)


def example_value(schema: Any, name: str, seed: int) -> Any:
    """The value the console prefills: an explicit default/example, else generated."""
    if not isinstance(schema, dict) or not schema:
        return None
    merged = merge_all_of(schema)
    if "default" in merged:
        return merged["default"]
    if "example" in merged:
        return merged["example"]
    return Generator(seed=seed).sample(schema, name)


def stringify(value: Any) -> str:
    """Render a prefilled parameter value the way a wire value looks."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (list, tuple)):
        return ",".join(stringify(item) for item in value)
    if isinstance(value, dict):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def _parameter_models(operation: Operation, seed: int) -> list[dict[str, Any]]:
    models: list[dict[str, Any]] = []
    for param in operation.parameters:
        if not isinstance(param, dict):
            continue
        name = str(param.get("name") or "")
        schema = param.get("schema") if isinstance(param.get("schema"), dict) else {}
        models.append(
            {
                "name": name,
                "location": str(param.get("in") or "query"),
                "required": bool(param.get("required")) or param.get("in") == "path",
                "type": type_label(schema),
                "description": str(param.get("description") or ""),
                "example": stringify(example_value(schema, name, seed)),
            }
        )
    return models


def _pick_media(content: dict[str, Any]) -> tuple[str, dict[str, Any] | None]:
    for media in ("application/json", "application/*+json", "text/json"):
        entry = content.get(media)
        if isinstance(entry, dict) and isinstance(entry.get("schema"), dict):
            return media, entry["schema"]
    for media, entry in content.items():
        if "json" in media.lower() and isinstance(entry, dict) and isinstance(entry.get("schema"), dict):
            return media, entry["schema"]
    return "", None


def _body_model(operation: Operation, seed: int) -> dict[str, Any] | None:
    body = operation.request_body
    if not isinstance(body, dict):
        return None
    content = body.get("content")
    if not isinstance(content, dict) or not content:
        return None
    media, schema = _pick_media(content)
    if schema is None:
        return None
    example = example_value(schema, operation.operation_id + " body", seed)
    return {
        "mediaType": media,
        "required": bool(body.get("required")),
        "label": schema_label(schema),
        "example": example,
    }


def _ordered_statuses(operation: Operation) -> list[str]:
    numeric = sorted(status for status in operation.responses if status.isdigit())
    named = sorted(status for status in operation.responses if not status.isdigit())
    return numeric + named


def _response_models(operation: Operation, seed: int) -> list[dict[str, Any]]:
    models: list[dict[str, Any]] = []
    for status in _ordered_statuses(operation):
        response = operation.responses[status]
        if not isinstance(response, dict):
            continue
        schema = response_schema_of(response)
        has_body = schema is not None and not (
            status.isdigit() and int(status) in NO_BODY_STATUSES
        )
        example = None
        if has_body:
            example = Generator(seed=seed).sample(
                schema, operation.operation_id + " " + status
            )
        models.append(
            {
                "status": status,
                "description": str(response.get("description") or ""),
                "label": schema_label(schema) if has_body else "no body",
                "example": example,
            }
        )
    return models


def console_flags(
    *,
    seed: int = 0,
    latency_ms: int = 0,
    error_rate: float = 0.0,
    stateful: bool = False,
    cors: bool = False,
) -> list[str]:
    """The active serve flags, in the order the banner prints them."""
    flags: list[str] = []
    if latency_ms:
        flags.append("latency " + str(latency_ms) + "ms")
    if error_rate:
        flags.append("error-rate " + str(error_rate))
    if stateful:
        flags.append("stateful")
    if cors:
        flags.append("cors")
    return flags


def build_payload(
    spec: Spec,
    *,
    base_url: str,
    seed: int = 0,
    latency_ms: int = 0,
    error_rate: float = 0.0,
    stateful: bool = False,
    cors: bool = False,
) -> dict[str, Any]:
    """The console model: spec metadata, summary stats and one record per operation."""
    operations: list[dict[str, Any]] = []
    for operation in spec.operations:
        operations.append(
            {
                "id": operation.operation_id,
                "method": operation.method.upper(),
                "path": operation.path,
                "summary": operation.summary,
                "description": operation.description,
                "tags": list(operation.tags),
                "deprecated": operation.deprecated,
                "auth": auth_label(operation, spec),
                "complexity": operation_complexity(operation),
                "response": response_label(operation),
                "parameters": _parameter_models(operation, seed),
                "requestBody": _body_model(operation, seed),
                "responses": _response_models(operation, seed),
            }
        )
    secured = sum(1 for item in operations if item["auth"] != "-")
    document_tags = [
        str(tag.get("name"))
        for tag in (spec.document.get("tags") or [])
        if isinstance(tag, dict) and tag.get("name")
    ]
    schemes = []
    for name, scheme in spec.security_schemes.items():
        if isinstance(scheme, dict):
            schemes.append(
                {
                    "name": str(name),
                    "type": str(scheme.get("type") or ""),
                    "scheme": str(scheme.get("scheme") or ""),
                }
            )
        else:
            schemes.append({"name": str(name), "type": "", "scheme": ""})
    return {
        "spec": {
            "title": spec.title,
            "version": spec.version,
            "openapi": spec.openapi_version,
            "file": spec.path,
            "baseUrl": base_url,
            "seed": seed,
            "flags": console_flags(
                seed=seed,
                latency_ms=latency_ms,
                error_rate=error_rate,
                stateful=stateful,
                cors=cors,
            ),
            "consolePath": CONSOLE_PATH,
        },
        "stats": {
            "operations": len(operations),
            "secured": secured,
            "deprecated": sum(1 for item in operations if item["deprecated"]),
            "complexity": sum(item["complexity"] for item in operations),
            "warnings": len(spec.warnings),
        },
        "tags": document_tags,
        "securitySchemes": schemes,
        "warnings": list(spec.warnings),
        "operations": operations,
    }


# ---------------------------------------------------------------------------
# Page
# ---------------------------------------------------------------------------


def render_console_html(payload: dict[str, Any]) -> str:
    """Wrap the console model in the self-contained page."""
    title = str(payload.get("spec", {}).get("title") or "OpenAPI")
    embedded = (
        json.dumps(payload, ensure_ascii=False)
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
    )
    return HTML_TEMPLATE.replace("__TITLE__", html.escape(title, quote=True)).replace(
        "__PAYLOAD__", embedded
    )


HTML_TEMPLATE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__TITLE__ · openapi-mock console</title>
<style>
  :root {
    --bg: #0a0e17; --bg-soft: #0f1522; --panel: #111a29; --panel-2: #0c1320;
    --line: #1e2a3d; --line-soft: #182233; --text: #e6edf7; --muted: #8b9bb4; --dim: #5d6d85;
    --accent: #38bdf8; --accent-2: #22d3ee; --green: #34d399; --blue: #60a5fa;
    --amber: #fbbf24; --purple: #c084fc; --red: #f87171; --slate: #94a3b8;
    --mono: ui-monospace, SFMono-Regular, "JetBrains Mono", "Cascadia Mono", Consolas, monospace;
    --sans: ui-sans-serif, system-ui, -apple-system, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;
  }
  * { box-sizing: border-box; }
  html, body { height: 100%; }
  body {
    margin: 0; color: var(--text); font: 14px/1.5 var(--sans); -webkit-font-smoothing: antialiased;
    background: radial-gradient(1200px 600px at 85% -10%, #12233a 0%, var(--bg) 55%) no-repeat fixed;
    background-color: var(--bg);
  }
  button, input, textarea { font: inherit; color: inherit; }
  code, pre { font-family: var(--mono); }

  /* top bar */
  .topbar {
    position: sticky; top: 0; z-index: 20; height: 58px; padding: 0 22px;
    display: flex; align-items: center; justify-content: space-between; gap: 16px;
    background: rgba(10, 14, 23, .86); backdrop-filter: blur(10px); border-bottom: 1px solid var(--line);
  }
  .brand { display: flex; align-items: center; gap: 10px; min-width: 0; }
  .logo {
    width: 22px; height: 22px; border-radius: 7px; flex: none;
    background: linear-gradient(135deg, var(--accent-2), var(--blue));
    box-shadow: 0 0 18px rgba(56, 189, 248, .45);
  }
  .brand-name { font-weight: 700; letter-spacing: .01em; }
  .brand-sep { color: var(--dim); }
  .brand-spec { color: var(--muted); font-weight: 600; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .topmeta { display: flex; align-items: center; gap: 10px; }
  .chip {
    display: inline-flex; align-items: center; gap: 6px; padding: 3px 9px; border-radius: 999px;
    border: 1px solid var(--line); background: var(--panel-2); white-space: nowrap;
    color: var(--muted); font: 600 11.5px/1.4 var(--sans);
  }
  .chip.accent { color: var(--accent-2); border-color: rgba(34, 211, 238, .35); background: rgba(34, 211, 238, .08); }
  .chip.warn { color: var(--amber); border-color: rgba(251, 191, 36, .35); background: rgba(251, 191, 36, .08); }
  .chip.tag { color: var(--slate); }
  .urlpill {
    cursor: pointer; border: 1px solid var(--line); border-radius: 9px; padding: 6px 12px;
    background: var(--panel-2); color: var(--accent); font: 600 12.5px/1 var(--mono);
  }
  .urlpill:hover { border-color: rgba(56, 189, 248, .5); }

  /* shell */
  .shell { display: flex; height: calc(100vh - 58px); }
  .sidebar {
    width: 322px; flex: none; display: flex; flex-direction: column;
    border-right: 1px solid var(--line); background: rgba(15, 21, 34, .72);
  }
  .searchbox { padding: 14px 14px 8px; }
  .searchbox input {
    width: 100%; padding: 9px 12px; border-radius: 10px;
    border: 1px solid var(--line); background: var(--panel-2); color: var(--text);
    font-size: 13px; outline: none;
  }
  .searchbox input::placeholder { color: var(--dim); }
  .searchbox input:focus { border-color: rgba(56, 189, 248, .55); box-shadow: 0 0 0 3px rgba(56, 189, 248, .12); }
  .sidenote { padding: 2px 16px 10px; color: var(--dim); font-size: 11.5px; letter-spacing: .02em; }
  .nav { flex: 1; overflow-y: auto; padding: 0 8px 18px; }
  .nav-group { margin-top: 10px; }
  .nav-group-title {
    padding: 6px 10px 4px; color: var(--dim);
    font: 700 10.5px/1.4 var(--sans); letter-spacing: .12em; text-transform: uppercase;
  }
  .nav-item {
    display: flex; align-items: flex-start; gap: 10px; width: 100%;
    padding: 8px 10px; margin: 1px 0; border: 0; border-radius: 9px;
    background: transparent; text-align: left; cursor: pointer;
    border-left: 2px solid transparent;
  }
  .nav-item:hover { background: rgba(56, 189, 248, .07); }
  .nav-item.active { background: rgba(56, 189, 248, .12); border-left-color: var(--accent); }
  .nav-labels { display: flex; flex-direction: column; gap: 2px; min-width: 0; }
  .nav-path { font: 600 12.5px/1.35 var(--mono); color: var(--text); word-break: break-all; }
  .nav-item.active .nav-path { color: #fff; }
  .nav-sub { font: 500 11px/1.3 var(--mono); color: var(--dim); }
  .nav-empty { padding: 20px 14px; color: var(--dim); font-size: 13px; }

  /* method badges */
  .badge {
    flex: none; display: inline-flex; align-items: center; justify-content: center;
    min-width: 52px; padding: 3px 6px; border-radius: 6px;
    font: 700 10.5px/1.3 var(--mono); letter-spacing: .04em;
    border: 1px solid transparent;
  }
  .badge.big { min-width: 70px; padding: 6px 10px; font-size: 13px; border-radius: 8px; }
  .m-get { color: var(--green); background: rgba(52, 211, 153, .12); border-color: rgba(52, 211, 153, .32); }
  .m-post { color: var(--blue); background: rgba(96, 165, 250, .12); border-color: rgba(96, 165, 250, .32); }
  .m-put { color: var(--amber); background: rgba(251, 191, 36, .12); border-color: rgba(251, 191, 36, .32); }
  .m-patch { color: var(--purple); background: rgba(192, 132, 252, .12); border-color: rgba(192, 132, 252, .32); }
  .m-delete { color: var(--red); background: rgba(248, 113, 113, .12); border-color: rgba(248, 113, 113, .32); }
  .m-head, .m-options, .m-trace { color: var(--slate); background: rgba(148, 163, 184, .12); border-color: rgba(148, 163, 184, .3); }

  /* main */
  .main { flex: 1; overflow-y: auto; padding: 26px 30px 60px; }
  .main-inner { max-width: 980px; }
  .op-head { margin-bottom: 18px; }
  .op-line { display: flex; align-items: center; gap: 12px; flex-wrap: wrap; }
  .op-path { font: 600 20px/1.3 var(--mono); color: #fff; letter-spacing: -.01em; }
  .op-meta { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; margin-top: 10px; }
  .op-id { font: 600 12.5px/1.4 var(--mono); color: var(--accent-2); }
  .op-summary { margin: 12px 0 0; color: var(--text); font-size: 15px; }
  .op-desc { margin: 6px 0 0; color: var(--muted); font-size: 13.5px; }

  .card {
    background: var(--panel); border: 1px solid var(--line); border-radius: 14px;
    margin-bottom: 16px; box-shadow: 0 14px 34px rgba(0, 0, 0, .28); overflow: hidden;
  }
  .card-head {
    display: flex; align-items: center; gap: 10px; flex-wrap: wrap; padding: 12px 18px;
    border-bottom: 1px solid var(--line-soft); background: rgba(12, 19, 32, .6);
  }
  .card-title { font: 700 11.5px/1.4 var(--sans); letter-spacing: .12em; text-transform: uppercase; color: var(--muted); }
  .card-note { color: var(--dim); font-size: 12px; }

  .params { padding: 4px 18px 6px; }
  .param-row {
    display: grid; grid-template-columns: minmax(170px, 1fr) minmax(200px, 1.35fr) minmax(120px, 1fr);
    gap: 14px; align-items: center; padding: 10px 0; border-bottom: 1px dashed var(--line-soft);
  }
  .param-row:last-child { border-bottom: 0; }
  .param-label { display: flex; flex-direction: column; gap: 3px; font-weight: 400; }
  .param-name { font: 600 13px/1.35 var(--mono); color: var(--text); }
  .req { color: var(--amber); font: 600 10.5px/1.3 var(--sans); letter-spacing: .04em; }
  .param-type { color: var(--dim); font: 500 11.5px/1.4 var(--mono); word-break: break-word; }
  .param-input {
    width: 100%; padding: 8px 11px; border-radius: 9px;
    border: 1px solid var(--line); background: var(--panel-2); color: var(--text);
    font: 500 12.5px/1.4 var(--mono); outline: none;
  }
  .param-input:focus { border-color: rgba(56, 189, 248, .55); box-shadow: 0 0 0 3px rgba(56, 189, 248, .12); }
  .param-desc { color: var(--muted); font-size: 12.5px; }

  .body-head { display: flex; align-items: center; gap: 10px; padding: 12px 18px 8px; border-top: 1px solid var(--line-soft); }
  .body-input {
    display: block; width: calc(100% - 36px); margin: 0 18px; padding: 12px 14px;
    border-radius: 10px; border: 1px solid var(--line); background: var(--panel-2);
    color: #d8e4f5; font: 500 12.5px/1.6 var(--mono); resize: vertical; min-height: 120px;
    outline: none; tab-size: 2;
  }
  .body-input:focus { border-color: rgba(56, 189, 248, .55); box-shadow: 0 0 0 3px rgba(56, 189, 248, .12); }

  .actions { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; padding: 14px 18px 16px; }
  .send {
    cursor: pointer; border: 0; border-radius: 10px; padding: 10px 20px;
    background: linear-gradient(135deg, var(--accent-2), var(--accent));
    color: #04121f; font-weight: 700; letter-spacing: .01em;
    box-shadow: 0 8px 22px rgba(34, 211, 238, .25);
  }
  .send:hover { filter: brightness(1.07); }
  .send:disabled { opacity: .6; cursor: progress; }
  .ghost {
    cursor: pointer; border: 1px solid var(--line); border-radius: 10px; padding: 9px 14px;
    background: transparent; color: var(--muted); font-weight: 600; font-size: 13px;
  }
  .ghost:hover { color: var(--text); border-color: var(--line-soft); }
  .curl {
    flex: 1 1 260px; min-width: 0; padding: 8px 12px; border-radius: 9px;
    background: var(--panel-2); border: 1px solid var(--line-soft);
    color: var(--muted); font: 500 11.5px/1.5 var(--mono);
    overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
  }
  .empty-request { padding: 16px 18px; color: var(--dim); font-size: 13px; }

  .status {
    display: inline-flex; align-items: center; padding: 3px 10px; border-radius: 999px;
    font: 700 11.5px/1.4 var(--mono); border: 1px solid transparent;
  }
  .status.small { padding: 2px 8px; font-size: 11px; }
  .status.s-2xx { color: var(--green); background: rgba(52, 211, 153, .12); border-color: rgba(52, 211, 153, .32); }
  .status.s-3xx { color: var(--accent-2); background: rgba(34, 211, 238, .1); border-color: rgba(34, 211, 238, .3); }
  .status.s-4xx { color: var(--amber); background: rgba(251, 191, 36, .1); border-color: rgba(251, 191, 36, .32); }
  .status.s-5xx { color: var(--red); background: rgba(248, 113, 113, .1); border-color: rgba(248, 113, 113, .32); }
  .metric { color: var(--muted); font: 600 11.5px/1.4 var(--mono); }

  .code-block {
    margin: 0; padding: 14px 18px 16px; max-height: 320px; overflow: auto;
    background: var(--panel-2); color: #d8e4f5;
    font: 500 12.5px/1.62 var(--mono); white-space: pre; tab-size: 2;
  }
  .tok-key { color: #7dd3fc; }
  .tok-str { color: #86efac; }
  .tok-num { color: #fcd34d; }
  .tok-lit { color: #f0abfc; }

  .headers { border-bottom: 1px solid var(--line-soft); }
  .headers summary { cursor: pointer; padding: 10px 18px; color: var(--muted); font-size: 12.5px; }
  .header-list { padding: 0 18px 12px; display: grid; gap: 4px; }
  .header-row { display: flex; gap: 12px; font: 500 12px/1.5 var(--mono); }
  .header-key { color: var(--dim); min-width: 150px; }
  .header-val { color: var(--muted); word-break: break-all; }

  .resp-entry { border-bottom: 1px solid var(--line-soft); }
  .resp-entry:last-child { border-bottom: 0; }
  .resp-entry summary { cursor: pointer; display: flex; align-items: center; gap: 10px; padding: 11px 18px; list-style: none; }
  .resp-entry summary::-webkit-details-marker { display: none; }
  .resp-desc { color: var(--muted); font-size: 13px; flex: 1; }

  .notes { padding: 12px 18px 16px; margin: 0; list-style: none; display: grid; gap: 6px; }
  .notes li { color: var(--muted); font-size: 12.5px; }
  .notes li::before { content: "·"; color: var(--amber); margin-right: 8px; font-weight: 700; }

  .blank { padding: 60px 20px; text-align: center; color: var(--dim); }
  @media (max-width: 900px) {
    .sidebar { width: 250px; }
    .param-row { grid-template-columns: 1fr; gap: 6px; }
  }
</style>
</head>
<body>
<header class="topbar">
  <div class="brand">
    <span class="logo" aria-hidden="true"></span>
    <span class="brand-name">openapi-mock</span>
    <span class="brand-sep">/</span>
    <span class="brand-spec" id="spec-title"></span>
    <span class="chip" id="spec-version"></span>
  </div>
  <div class="topmeta">
    <span class="chip" id="flags-chip"></span>
    <span class="chip" id="seed-chip"></span>
    <span class="chip" id="spec-openapi"></span>
    <button class="urlpill" id="base-url" type="button" title="Copy the base URL"></button>
  </div>
</header>
<div class="shell">
  <aside class="sidebar">
    <div class="searchbox">
      <input id="search" type="search" placeholder="Filter endpoints  ( / )" autocomplete="off" spellcheck="false" aria-label="Filter endpoints">
    </div>
    <div class="sidenote" id="side-stats"></div>
    <nav class="nav" id="nav" aria-label="Endpoints"></nav>
  </aside>
  <main class="main" id="main"></main>
</div>
<script id="console-data" type="application/json">__PAYLOAD__</script>
<script>
(function () {
  "use strict";

  var data = JSON.parse(document.getElementById("console-data").textContent);
  var spec = data.spec || {};
  var ops = data.operations || [];
  var state = { selected: null, visible: ops.slice() };

  var STATUS_TEXT = {
    200: "OK", 201: "Created", 202: "Accepted", 204: "No Content",
    301: "Moved Permanently", 304: "Not Modified",
    400: "Bad Request", 401: "Unauthorized", 403: "Forbidden", 404: "Not Found",
    405: "Method Not Allowed", 409: "Conflict", 422: "Unprocessable Entity",
    429: "Too Many Requests", 500: "Internal Server Error", 503: "Service Unavailable"
  };

  // --- DOM helpers: everything goes through textContent, never innerHTML ---
  function h(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) { node.className = cls; }
    if (text !== undefined && text !== null && text !== "") { node.textContent = String(text); }
    return node;
  }
  function add(parent, tag, cls, text) {
    var node = h(tag, cls, text);
    parent.appendChild(node);
    return node;
  }
  function clear(node) {
    while (node.firstChild) { node.removeChild(node.firstChild); }
  }
  function methodClass(method) { return "m-" + String(method).toLowerCase(); }
  function statusBand(code) {
    var number = parseInt(code, 10) || 0;
    if (number >= 500) { return "s-5xx"; }
    if (number >= 400) { return "s-4xx"; }
    if (number >= 300) { return "s-3xx"; }
    return "s-2xx";
  }
  function formatBytes(count) {
    if (count < 1024) { return count + " B"; }
    if (count < 1048576) { return (count / 1024).toFixed(1) + " KB"; }
    return (count / 1048576).toFixed(2) + " MB";
  }
  function copyText(text) {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).catch(function () {});
    }
  }
  function flash(button, label, original) {
    button.textContent = label;
    window.setTimeout(function () { button.textContent = original; }, 1100);
  }

  // JSON colouring built from text nodes: a response can never inject markup.
  var TOKEN_RE = /("(?:\\.|[^"\\])*")(\s*:)?|\b(true|false|null)\b|-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?/g;
  function highlight(text) {
    var fragment = document.createDocumentFragment();
    var last = 0;
    var match;
    TOKEN_RE.lastIndex = 0;
    while ((match = TOKEN_RE.exec(text)) !== null) {
      if (match.index > last) {
        fragment.appendChild(document.createTextNode(text.slice(last, match.index)));
      }
      var cls = "tok-num";
      if (match[1] !== undefined) { cls = match[2] ? "tok-key" : "tok-str"; }
      else if (match[3] !== undefined) { cls = "tok-lit"; }
      fragment.appendChild(h("span", cls, match[0]));
      last = TOKEN_RE.lastIndex;
    }
    if (last < text.length) { fragment.appendChild(document.createTextNode(text.slice(last))); }
    return fragment;
  }

  function prettyJson(value) {
    try { return JSON.stringify(value, null, 2); } catch (error) { return String(value); }
  }

  // --- top bar ------------------------------------------------------------
  document.getElementById("spec-title").textContent = spec.title || "API";
  document.getElementById("spec-version").textContent = "v" + (spec.version || "0");
  document.getElementById("spec-openapi").textContent = "OpenAPI " + (spec.openapi || "3");
  document.getElementById("seed-chip").textContent = "seed " + spec.seed;
  var flagsChip = document.getElementById("flags-chip");
  if (spec.flags && spec.flags.length) {
    flagsChip.textContent = spec.flags.join(" · ");
    flagsChip.className = "chip accent";
  } else {
    flagsChip.style.display = "none";
  }
  var urlButton = document.getElementById("base-url");
  urlButton.textContent = spec.baseUrl || "";
  urlButton.addEventListener("click", function () {
    copyText(spec.baseUrl || "");
    flash(urlButton, "copied", spec.baseUrl || "");
  });
  document.getElementById("side-stats").textContent =
    data.stats.operations + " endpoints · " + data.stats.secured + " need auth" +
    (data.stats.deprecated ? " · " + data.stats.deprecated + " deprecated" : "");

  // --- sidebar ------------------------------------------------------------
  var nav = document.getElementById("nav");
  var search = document.getElementById("search");
  var main = document.getElementById("main");

  function isActive(op) {
    return !!state.selected && state.selected.method === op.method && state.selected.path === op.path;
  }

  function renderNav() {
    clear(nav);
    var query = (search.value || "").trim().toLowerCase();
    var visible = ops.filter(function (op) {
      if (!query) { return true; }
      var haystack = [op.method, op.path, op.id, op.summary, (op.tags || []).join(" "), op.auth].join(" ").toLowerCase();
      return haystack.indexOf(query) !== -1;
    });
    state.visible = visible;
    if (!visible.length) {
      add(nav, "div", "nav-empty", "No endpoint matches \"" + query + "\"");
      return;
    }
    var order = [];
    var groups = {};
    visible.forEach(function (op) {
      var name = (op.tags && op.tags.length) ? op.tags[0] : "untagged";
      if (!groups[name]) { groups[name] = []; order.push(name); }
      groups[name].push(op);
    });
    // Groups follow the tag order the document declares, unknown tags after them.
    var declared = data.tags || [];
    order.sort(function (left, right) {
      var a = declared.indexOf(left);
      var b = declared.indexOf(right);
      return (a === -1 ? 999 : a) - (b === -1 ? 999 : b);
    });
    order.forEach(function (name) {
      var section = add(nav, "div", "nav-group");
      add(section, "div", "nav-group-title", name);
      groups[name].forEach(function (op) {
        var item = add(section, "button", "nav-item" + (isActive(op) ? " active" : ""));
        item.type = "button";
        add(item, "span", "badge " + methodClass(op.method), op.method);
        var labels = add(item, "span", "nav-labels");
        add(labels, "span", "nav-path", op.path);
        add(labels, "span", "nav-sub", op.id + (op.deprecated ? " · deprecated" : ""));
        item.addEventListener("click", function () { select(op); });
      });
    });
  }

  search.addEventListener("input", renderNav);
  search.addEventListener("keydown", function (event) {
    if (event.key === "Enter" && state.visible.length) { select(state.visible[0]); }
    if (event.key === "Escape") { search.value = ""; renderNav(); search.blur(); }
  });
  document.addEventListener("keydown", function (event) {
    var target = document.activeElement;
    var typing = target && (target.tagName === "INPUT" || target.tagName === "TEXTAREA");
    if (event.key === "/" && !typing) {
      event.preventDefault();
      search.focus();
    }
  });

  // --- response panels ----------------------------------------------------
  function renderResponsePanel(card, model) {
    clear(card);
    var head = add(card, "div", "card-head");
    add(head, "span", "card-title", "Response");
    if (model.live) {
      add(head, "span", "status " + statusBand(model.status), model.status + " " + (model.statusText || STATUS_TEXT[model.status] || ""));
      add(head, "span", "metric", model.ms.toFixed(1) + " ms");
      add(head, "span", "metric", formatBytes(model.bytes));
    } else {
      add(head, "span", "status " + statusBand(model.status), model.status + " " + (STATUS_TEXT[model.status] || ""));
      add(head, "span", "chip", "example");
      add(head, "span", "card-note", "generated for seed " + spec.seed);
    }
    if (model.headers && model.headers.length) {
      var details = add(card, "details", "headers");
      add(details, "summary", "", model.headers.length + " response headers");
      var list = add(details, "div", "header-list");
      model.headers.forEach(function (pair) {
        var row = add(list, "div", "header-row");
        add(row, "span", "header-key", pair[0]);
        add(row, "span", "header-val", pair[1]);
      });
    }
    var pre = add(card, "pre", "code-block");
    if (model.bodyText === "") {
      pre.textContent = "(empty body)";
    } else {
      pre.appendChild(highlight(model.bodyText));
    }
  }

  function exampleResponse(op) {
    var wanted = String(op.response || "").split(" ")[0];
    var matches = op.responses.filter(function (item) { return item.status === wanted; });
    var pool = matches.length ? matches : op.responses;
    var withBody = pool.filter(function (item) { return item.example !== null && item.example !== undefined; });
    if (withBody.length) { return withBody[0]; }
    if (pool.length) { return pool[0]; }
    return null;
  }

  function renderNotes(op) {
    var card = add(main, "section", "card");
    var head = add(card, "div", "card-head");
    add(head, "span", "card-title", "Declared responses");
    add(head, "span", "card-note", op.responses.length + " in the spec");
    op.responses.forEach(function (resp) {
      var entry = add(card, "details", "resp-entry");
      var summary = add(entry, "summary", "");
      add(summary, "span", "status small " + statusBand(resp.status), resp.status);
      add(summary, "span", "resp-desc", resp.description || "(no description)");
      add(summary, "span", "chip", resp.label);
      if (resp.example !== null && resp.example !== undefined) {
        var pre = add(entry, "pre", "code-block");
        pre.appendChild(highlight(prettyJson(resp.example)));
      } else {
        var note = add(entry, "div", "card-note");
        note.style.padding = "0 18px 14px";
        note.textContent = "no JSON body";
      }
    });
  }

  // --- main view ----------------------------------------------------------
  function renderMain(op) {
    clear(main);
    var inner = add(main, "div", "main-inner");

    var head = add(inner, "section", "op-head");
    var line = add(head, "div", "op-line");
    add(line, "span", "badge big " + methodClass(op.method), op.method);
    add(line, "code", "op-path", op.path);
    var meta = add(head, "div", "op-meta");
    add(meta, "span", "op-id", op.id);
    if (op.auth && op.auth !== "-") { add(meta, "span", "chip", "auth " + op.auth); }
    add(meta, "span", "chip", "complexity " + op.complexity);
    (op.tags || []).forEach(function (tag) { add(meta, "span", "chip tag", tag); });
    if (op.deprecated) { add(meta, "span", "chip warn", "deprecated"); }
    if (op.summary) { add(head, "p", "op-summary", op.summary); }
    if (op.description) { add(head, "p", "op-desc", op.description); }

    // ---- request card
    var form = add(inner, "form", "card");
    var requestHead = add(form, "div", "card-head");
    add(requestHead, "span", "card-title", "Request");
    add(requestHead, "span", "card-note", "prefilled with schema examples · edit any field");

    var inputs = op.parameters.map(function (param) {
      return { param: param, input: null };
    });

    if (op.parameters.length) {
      var params = add(form, "div", "params");
      op.parameters.forEach(function (param, index) {
        var row = add(params, "div", "param-row");
        var label = add(row, "label", "param-label");
        label.setAttribute("for", "field-" + index);
        add(label, "span", "param-name", param.name);
        if (param.required) { add(label, "span", "req", "required"); }
        add(label, "span", "param-type", param.location + " · " + param.type);
        var input = add(row, "input", "param-input");
        input.id = "field-" + index;
        input.type = "text";
        input.spellcheck = false;
        input.value = param.example || "";
        input.placeholder = param.required ? "required" : "optional";
        if (param.description) { input.title = param.description; }
        inputs[index].input = input;
        add(row, "div", "param-desc", param.description || "");
        input.addEventListener("input", function () { updateCurl(); });
      });
    } else if (!op.requestBody) {
      add(form, "div", "empty-request", "This operation takes no parameters and no request body — press Send to see what the mock answers.");
    }

    var bodyInput = null;
    if (op.requestBody) {
      var bodyHead = add(form, "div", "body-head");
      add(bodyHead, "span", "card-title", "Body");
      add(bodyHead, "span", "chip accent", op.requestBody.mediaType || "application/json");
      add(bodyHead, "span", "param-type", op.requestBody.label + (op.requestBody.required ? " · required" : " · optional"));
      bodyInput = add(form, "textarea", "body-input");
      bodyInput.spellcheck = false;
      bodyInput.value = prettyJson(op.requestBody.example);
      bodyInput.addEventListener("input", function () { updateCurl(); });
    }

    var actions = add(form, "div", "actions");
    var sendButton = add(actions, "button", "send", "Send request");
    sendButton.type = "submit";
    var resetButton = add(actions, "button", "ghost", "Reset");
    resetButton.type = "button";
    var curlBox = add(actions, "code", "curl");
    var curl = "";

    function currentUrl() {
      var path = op.path;
      var query = [];
      inputs.forEach(function (pair) {
        var value = pair.input.value;
        if (pair.param.location === "path") {
          path = path.split("{" + pair.param.name + "}").join(encodeURIComponent(value));
        } else if (pair.param.location === "query" && value !== "") {
          query.push(encodeURIComponent(pair.param.name) + "=" + encodeURIComponent(value));
        }
      });
      return (spec.baseUrl || "") + path + (query.length ? "?" + query.join("&") : "");
    }

    function currentHeaders() {
      var headers = {};
      inputs.forEach(function (pair) {
        if (pair.param.location === "header" && pair.input.value !== "") {
          headers[pair.param.name] = pair.input.value;
        }
      });
      return headers;
    }

    function currentBody() {
      if (!bodyInput || bodyInput.value.trim() === "") { return null; }
      if (op.method === "GET" || op.method === "HEAD") { return null; }
      return bodyInput.value;
    }

    function updateCurl() {
      var parts = ["curl -s"];
      if (op.method !== "GET" && op.method !== "HEAD") { parts.push("-X " + op.method); }
      var headers = currentHeaders();
      if (bodyInput && currentBody() !== null) {
        headers["Content-Type"] = op.requestBody.mediaType || "application/json";
      }
      Object.keys(headers).forEach(function (name) {
        parts.push("-H '" + name + ": " + headers[name] + "'");
      });
      var body = currentBody();
      if (body !== null) {
        parts.push("-d '" + body.replace(/\s+/g, " ").replace(/'/g, "'\\''") + "'");
      }
      parts.push("'" + currentUrl() + "'");
      curl = parts.join(" ");
      curlBox.textContent = curl;
      curlBox.title = "Copy: " + curl;
    }

    resetButton.addEventListener("click", function () {
      inputs.forEach(function (pair) { pair.input.value = pair.param.example || ""; });
      if (bodyInput) { bodyInput.value = prettyJson(op.requestBody.example); }
      updateCurl();
    });
    curlBox.addEventListener("click", function () {
      copyText(curl);
      flash(curlBox, "copied to clipboard", curl);
    });

    // ---- response card (starts with the example, switches to live output)
    var responseCard = add(inner, "section", "card");
    var initial = exampleResponse(op);
    if (initial) {
      renderResponsePanel(responseCard, {
        live: false,
        status: initial.status,
        bodyText: initial.example === null || initial.example === undefined ? "" : prettyJson(initial.example),
        headers: [],
        ms: 0,
        bytes: 0
      });
    } else {
      var emptyHead = add(responseCard, "div", "card-head");
      add(emptyHead, "span", "card-title", "Response");
      add(emptyHead, "span", "card-note", "send a request to see the answer");
    }

    form.addEventListener("submit", function (event) {
      event.preventDefault();
      send();
    });

    function send() {
      var headers = currentHeaders();
      var body = currentBody();
      if (body !== null) { headers["Content-Type"] = op.requestBody.mediaType || "application/json"; }
      var url = currentUrl();
      sendButton.disabled = true;
      sendButton.textContent = "Sending...";
      var started = performance.now();
      fetch(url, { method: op.method, headers: headers, body: body === null ? undefined : body })
        .then(function (response) {
          var elapsed = Math.max(0, performance.now() - started);
          var collected = [];
          response.headers.forEach(function (value, key) { collected.push([key, value]); });
          return response.text().then(function (raw) {
            sendButton.disabled = false;
            sendButton.textContent = "Send request";
            var text = raw;
            try { text = JSON.stringify(JSON.parse(raw), null, 2); } catch (error) { text = raw; }
            renderResponsePanel(responseCard, {
              live: true,
              status: response.status,
              statusText: response.statusText,
              headers: collected,
              bodyText: text,
              ms: elapsed,
              bytes: raw.length
            });
          });
        })
        .catch(function (error) {
          sendButton.disabled = false;
          sendButton.textContent = "Send request";
          renderResponsePanel(responseCard, {
            live: true,
            status: 0,
            statusText: "fetch failed",
            headers: [],
            bodyText: String(error && error.message ? error.message : error),
            ms: 0,
            bytes: 0
          });
        });
    }

    updateCurl();
    renderNotes(op);
  }

  function renderBlank() {
    clear(main);
    add(main, "div", "blank", "The spec declares no operations to explore.");
  }

  function select(op) {
    state.selected = op;
    var hash = "#/" + encodeURIComponent(op.id);
    if (location.hash !== hash) {
      try { history.replaceState(null, "", hash); } catch (error) { location.hash = hash; }
    }
    renderNav();
    renderMain(op);
  }

  function fromHash() {
    var wanted = "";
    try { wanted = decodeURIComponent((location.hash || "").replace(/^#\/?/, "")); } catch (error) { wanted = ""; }
    if (!wanted) { return null; }
    return ops.filter(function (op) { return op.id === wanted; })[0] || null;
  }

  window.addEventListener("hashchange", function () {
    var wanted = fromHash();
    if (wanted && !isActive(wanted)) { select(wanted); }
  });

  renderNav();
  var first = fromHash();
  if (first) {
    select(first);
  } else if (ops.length) {
    select(ops[0]);
  } else {
    renderBlank();
  }
})();
</script>
</body>
</html>
"""


__all__ = [
    "CONSOLE_API_PATH",
    "CONSOLE_PATH",
    "build_payload",
    "console_flags",
    "example_value",
    "render_console_html",
    "stringify",
    "type_label",
]
