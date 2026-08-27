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

import gradio as gr

# The entry document embeds the full app config, which only changes when the
# server (and therefore the whole GUI process) restarts. A short freshness
# window lets a returning browser skip re-downloading the document entirely
# while staying short enough that a server restart is picked up quickly.
HTML_CACHE_CONTROL = "private, max-age=300"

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
        res.headers["cache-control"] = HTML_CACHE_CONTROL
        return res

    gr.routes.templates.TemplateResponse = perf_template_response
    _PERF_PATCH_INSTALLED = True
