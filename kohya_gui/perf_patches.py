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
        _compress_template_body(res, kwargs.get("request"))
        res.headers["cache-control"] = HTML_CACHE_CONTROL
        return res

    gr.routes.templates.TemplateResponse = perf_template_response
    _PERF_PATCH_INSTALLED = True
