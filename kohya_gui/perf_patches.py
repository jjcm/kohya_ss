"""Load-time performance patches for the local GUI shell.

Gradio serves the entry document (index.html plus the inlined app config)
without any cache headers, so every visit re-downloads a multi-megabyte
document. These patches tune how the in-repo server shell is delivered
without touching the prebuilt Gradio frontend bundle.

Install order matters: call ``install_perf_patches()`` after
``install_offline_template_patches()`` (and after ``add_javascript()`` when a
language is set) so this wraps the fully rewritten response.
"""

from __future__ import annotations

import gzip

import brotli  # ships with gradio (used by its asset compression middleware)
import gradio as gr

# The entry document embeds the full app config, which only changes when the
# server (and therefore the whole GUI process) restarts. A short freshness
# window lets a returning browser skip re-downloading the document entirely
# while staying short enough that a server restart is picked up quickly.
HTML_CACHE_CONTROL = "private, max-age=300"

# Gradio's own compression middleware only handles paths with a whitelisted
# file extension, so the extension-less entry document — by far the largest
# response the GUI serves (multi-MB inlined config) — always goes out
# uncompressed. Compress it here at the template layer instead. Quality
# mirrors the middleware's speed-oriented setting.
_BROTLI_QUALITY = 4
_GZIP_LEVEL = 6
_MIN_COMPRESS_SIZE = 1024


def _compress_template_body(res, request) -> None:
    if request is None or not getattr(res, "body", None):
        return
    if len(res.body) < _MIN_COMPRESS_SIZE or "content-encoding" in res.headers:
        return
    accept_encoding = request.headers.get("accept-encoding", "")
    if "br" in accept_encoding:
        res.body = brotli.compress(
            res.body, quality=_BROTLI_QUALITY, mode=brotli.MODE_TEXT
        )
        encoding = "br"
    elif "gzip" in accept_encoding:
        res.body = gzip.compress(res.body, compresslevel=_GZIP_LEVEL)
        encoding = "gzip"
    else:
        return
    # Mutate headers in place: init_headers() would swap raw_headers out from
    # under the cached MutableHeaders view and drop these edits.
    res.headers["content-encoding"] = encoding
    res.headers["vary"] = "Accept-Encoding"
    res.headers["content-length"] = str(len(res.body))


# The template inlines the full API schema (window.gradio_api_info) into the
# document even though the frontend falls back to fetching it from the API
# info endpoint when the global is absent. For a large app this blob dwarfs
# the rest of the document and must be downloaded and parsed before first
# render, so serve it from the endpoint instead.
_API_INFO_MARKER = b"<script>window.gradio_api_info = "
_SCRIPT_CLOSE = b"</script>"


def _strip_inline_api_info(res) -> None:
    body = getattr(res, "body", None)
    if not body:
        return
    start = body.find(_API_INFO_MARKER)
    if start == -1:
        return
    end = body.find(_SCRIPT_CLOSE, start)
    if end == -1:
        return
    res.body = body[:start] + body[end + len(_SCRIPT_CLOSE) :]
    res.headers["content-length"] = str(len(res.body))


class _CompressApiInfoMiddleware:
    """Compress the API-info endpoint the frontend fetches at boot.

    Gradio's compression middleware skips extension-less paths, so this large
    JSON response would otherwise travel uncompressed. The response is a
    buffered JSON document (never a stream), so collecting and re-emitting it
    compressed is safe.
    """

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http" or not scope.get("path", "").endswith(
            "/gradio_api/info"
        ):
            return await self.app(scope, receive, send)
        accept_encoding = ""
        for key, value in scope.get("headers", []):
            if key == b"accept-encoding":
                accept_encoding = value.decode("latin-1")
                break
        if "br" in accept_encoding:
            encoding = "br"
        elif "gzip" in accept_encoding:
            encoding = "gzip"
        else:
            return await self.app(scope, receive, send)

        start_message = None
        chunks: list[bytes] = []

        async def buffering_send(message) -> None:
            nonlocal start_message
            if message["type"] == "http.response.start":
                start_message = message
            elif message["type"] == "http.response.body":
                chunks.append(message.get("body", b""))
                if not message.get("more_body", False):
                    await _flush()
            else:
                await send(message)

        async def _flush() -> None:
            nonlocal start_message
            body = b"".join(chunks)
            if start_message is None:
                return
            if start_message.get("status") == 200 and len(body) >= _MIN_COMPRESS_SIZE:
                if encoding == "br":
                    body = brotli.compress(
                        body, quality=_BROTLI_QUALITY, mode=brotli.MODE_TEXT
                    )
                else:
                    body = gzip.compress(body, compresslevel=_GZIP_LEVEL)
                headers = [
                    (k, v)
                    for k, v in start_message.get("headers", [])
                    if k.lower() not in (b"content-length", b"content-encoding")
                ]
                headers.append((b"content-encoding", encoding.encode()))
                headers.append((b"vary", b"Accept-Encoding"))
                headers.append((b"content-length", str(len(body)).encode()))
                start_message = {**start_message, "headers": headers}
            await send(start_message)
            await send({"type": "http.response.body", "body": body})

        await self.app(scope, receive, buffering_send)


_PERF_PATCH_INSTALLED = False


def install_perf_patches() -> None:
    """Wrap the current Gradio TemplateResponse with delivery optimizations.

    Idempotent. Chains on top of whatever ``gr.routes.templates.TemplateResponse``
    currently is (the offline patch and optional localization patch).
    """
    global _PERF_PATCH_INSTALLED
    if _PERF_PATCH_INSTALLED:
        return

    base = gr.routes.templates.TemplateResponse

    def perf_template_response(*args, **kwargs):
        res = base(*args, **kwargs)
        _strip_inline_api_info(res)
        _compress_template_body(res, kwargs.get("request"))
        res.headers["cache-control"] = HTML_CACHE_CONTROL
        return res

    gr.routes.templates.TemplateResponse = perf_template_response

    base_create_app = gr.routes.App.create_app

    def perf_create_app(*args, **kwargs):
        app = base_create_app(*args, **kwargs)
        app.add_middleware(_CompressApiInfoMiddleware)
        return app

    gr.routes.App.create_app = staticmethod(perf_create_app)
    _PERF_PATCH_INSTALLED = True
