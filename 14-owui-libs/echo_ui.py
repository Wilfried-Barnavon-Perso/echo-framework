# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO UI Rendering Engine
author: Wilfried BARNAVON
version: 6.68.27.1
description: Composant système interne : ECHO UI Rendering Engine.
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.68.27.1: Helpers SSOT jauge (résolution modèle, masquage identité forcée, fusion transitoires), send_to_user, rédaction étendue et refresh BG poussé.
# 6.65.3.1: Ajout de EchoUI.redact_snapshot_for_viewer() pour masquer identité, quotas et coûts aux non-propriétaires.
# 6.63.3.1: Prise en charge des instances dérivées multi-instances dans la jauge et le formatage des libellés moteur.
# 6.62.6.1: Suppression de get_print_isolation_js (porté vers echoPrint.ts) et du garde mort window.EchoWM.isReplaying.
# 6.61.3.1: resolve_engine_gauge_snapshot_sync (repli MODEL_ZEPHYR, cred_uid/cred_root, usage_ledger sur user_id réel, masquage forced).


import asyncio
import inspect
import os
import sys
import orjson
from typing import Optional, Any, List, Dict
from urllib.parse import quote
from fastapi.responses import HTMLResponse

# Importations ECHO Standard
sys.path.append("/app/backend/echo_libs")

from echo_assets import render_asset_tags  # noqa: E402
from echo_constants import (  # noqa: E402
    ECHO_MAX_CONTEXT_SIZE,
)
from echo_i18n import normalize_lang, t  # noqa: E402
from echo_visuals import VisualEngine  # noqa: E402


class EchoRichUI:
    """Usine de rendu de composants visuels riches pour ECHO."""

    ECHO_ICONS = {
        "X": "<line x1='18' y1='6' x2='6' y2='18'/><line x1='6' y1='6' x2='18' y2='18'/>",
        "Minus": "<line x1='5' y1='12' x2='19' y2='12'/>",
        "Maximize": "<path d='M8 3H5a2 2 0 0 0-2 2v3m18 0V5a2 2 0 0 0-2-2h-3m0 18h3a2 2 0 0 0 2-2v-3M3 16v3a2 2 0 0 0 2 2h3'/>",
        "Eye": "<path d='M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z'/><circle cx='12' cy='12' r='3'/>",
        "Edit": "<path d='M17 3a2.828 2.828 0 1 1 4 4L7.5 20.5 2 22l1.5-5.5L17 3z'/>",
        "Trash": "<polyline points='3 6 5 6 21 6'/><path d='M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2'/>",
        "ChevronLeft": "<polyline points='15 18 9 12 15 6'/>",
        "ChevronRight": "<polyline points='9 18 15 12 9 6'/>",
        "Download": "<path d='M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4'/><polyline points='7 10 12 15 17 10'/><line x1='12' y1='15' x2='12' y2='3'/>",
        "Export": "<path d='M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4'/><polyline points='17 8 12 3 7 8'/><line x1='12' y1='3' x2='12' y2='15'/>",
        "Check": "<polyline points='20 6 9 17 4 12'/>",
        "Copy": "<rect x='9' y='9' width='13' height='13' rx='2' ry='2'/><path d='M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1'/>",
        "Present": "<path d='M6 8l4 4-4 4M18 8l-4 4 4 4M12 4v16'/>",
        "CornerUpLeft": "<polyline points='9 14 4 9 9 4'/><path d='M20 20v-7a4 4 0 0 0-4-4H4'/>",
        "RotateCcw": "<polyline points='1 4 1 10 7 10'/><path d='M3.51 9a9 9 0 0 1 14.85-3.36L23 10M1 14l4.64 4.36A9 9 0 0 0 20.49 15'/>",
        "SkipBack": "<polygon points='19 20 9 12 19 4 19 20'/><line x1='5' y1='19' x2='5' y2='5'/>",
        "SkipForward": "<polygon points='5 4 15 12 5 20 5 4'/><line x1='19' y1='5' x2='19' y2='19'/>",
        "Play": "<polygon points='5 3 19 12 5 21 5 3'/>",
        "Rewind": "<polygon points='11 19 2 12 11 5 11 19'/><polygon points='22 19 13 12 22 5 22 19'/>",
        "Pause": "<rect x='6' y='4' width='4' height='16'/><rect x='14' y='4' width='4' height='16'/>",
        "Crop": "<path d='M8 3H5a2 2 0 0 0-2 2v3m18 0V5a2 2 0 0 0-2-2h-3m0 18h3a2 2 0 0 0 2-2v-3M3 16v3a2 2 0 0 0 2 2h3'/>",
        "Cpu": "<rect x='4' y='4' width='16' height='16' rx='2' ry='2'/><rect x='9' y='9' width='6' height='6'/><line x1='9' y1='1' x2='9' y2='4'/><line x1='15' y1='1' x2='15' y2='4'/><line x1='9' y1='20' x2='9' y2='23'/><line x1='15' y1='20' x2='15' y2='23'/><line x1='20' y1='9' x2='23' y2='9'/><line x1='20' y1='14' x2='23' y2='14'/><line x1='1' y1='9' x2='4' y2='9'/><line x1='1' y1='14' x2='4' y2='14'/>",
        "Shrink": "<path d='M4 14h6v6m10-10h-6V4m0 6 7-7M3 21l7-7'/>",
        "Lock": "<rect x='3' y='11' width='18' height='11' rx='2' ry='2'/><path d='M7 11V7a5 5 0 0 1 10 0v4'/>",
        "Unlock": "<rect x='3' y='11' width='18' height='11' rx='2' ry='2'/><path d='M7 11V7a5 5 0 0 1 9.9-1'/>",
        "Codex": "<path d='M2 3h6a4 4 0 0 1 4 4v14a3 3 0 0 0-3-3H2z'/><path d='M22 3h-6a4 4 0 0 0-4 4v14a3 3 0 0 1 3-3h7z'/>",
        "ExternalLink": "<path d='M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6'/><polyline points='15 3 21 3 21 9'/><line x1='10' y1='14' x2='21' y2='3'/>"
    }

    @staticmethod
    def get_icon(name: str, size: int = 16, color: str = "currentColor", stroke_width: int = 2, css_class: str = "") -> str:
        """Générateur SVG universel."""
        path = EchoRichUI.ECHO_ICONS.get(name, "")
        cls = f" class='{css_class}'" if css_class else ""
        return f"<svg width='{size}' height='{size}' viewBox='0 0 24 24' fill='none' stroke='{color}' stroke-width='{stroke_width}' stroke-linecap='round' stroke-linejoin='round'{cls}>{path}</svg>"

    @staticmethod
    def _get_boilerplate(
        content: str,
        title: str = "ECHO Visual",
        lang: Optional[str] = None,
        csp: Optional[str] = None,
    ) -> str:
        """Encapsulation HTML standard avec détection de thème hybride (Open WebUI Native)."""
        norm_lang = normalize_lang(lang)
        csp_meta = ""
        if csp and str(csp).strip():
            safe_csp = (
                str(csp)
                .replace("&", "&amp;")
                .replace('"', "&quot;")
                .replace("<", "&lt;")
                .replace(">", "&gt;")
            )
            csp_meta = f'\n      <meta http-equiv="Content-Security-Policy" content="{safe_csp}">'
        max_icon_j = orjson.dumps(EchoRichUI.get_icon("Maximize", size=14)).decode("utf-8")
        shrink_icon_j = orjson.dumps(EchoRichUI.get_icon("Shrink", size=14)).decode("utf-8")
        lbl_exit_j = orjson.dumps(t("echo.lib.ui.exit_fullscreen", norm_lang)).decode("utf-8")
        lbl_fs_j = orjson.dumps(t("echo.lib.ui.fullscreen", norm_lang)).decode("utf-8")
        title_exit_j = orjson.dumps(
            t("echo.lib.ui.exit_fullscreen_title", norm_lang)
        ).decode("utf-8")
        title_fs_j = orjson.dumps(
            t("echo.lib.ui.fullscreen_title", norm_lang)
        ).decode("utf-8")
        return f"""
    <!DOCTYPE html>
    <html lang="{norm_lang}" class="dark">
    <head>
      <meta charset="UTF-8">{csp_meta}
      <meta name="viewport" content="width=device-width, initial-scale=1.0">
      <title>{title}</title>
      <style>
        :root {{
          --echo-bg: #ffffff;
          --echo-text: #171717;
          --echo-hud-bg: #ffffff;
          --echo-hud-border: #e5e5e5;
          --echo-hud-text: #525252;
          --echo-btn-bg: #f3f4f6;
          --echo-btn-border: #d1d5db;
          --echo-btn-text: #171717;
          --echo-accent: #3b82f6;
        }}
        html.dark {{
          --echo-bg: #171717;
          --echo-text: #ececec;
          --echo-hud-bg: #171717;
          --echo-hud-border: #2e2e2e;
          --echo-hud-text: #a3a3a3;
          --echo-btn-bg: #262626;
          --echo-btn-border: #404040;
          --echo-btn-text: #ececec;
        }}
        html.oled-dark {{
          --echo-bg: #000000;
          --echo-text: #ffffff;
          --echo-hud-bg: #000000;
          --echo-hud-border: #262626;
          --echo-hud-text: #a3a3a3;
          --echo-btn-bg: #141414;
          --echo-btn-border: #262626;
          --echo-btn-text: #ffffff;
        }}
        html {{
          --bg-primary: var(--echo-bg);
          --bg-secondary: var(--echo-hud-bg);
          --text-primary: var(--echo-text);
          --text-secondary: var(--echo-hud-text);
          --border: var(--echo-hud-border);
          --accent: var(--echo-accent);
        }}
        html, body {{
          margin: 0; padding: 0; background: var(--echo-bg); color: var(--echo-text);
          font-family: ui-sans-serif, system-ui, -apple-system, sans-serif; overflow: hidden; transition: background 0.15s, color 0.15s;
        }}
        .echo-container {{ width: 100%; display: flex; flex-direction: column; }}
        #echo-iv-root {{
          display: flex;
          flex-direction: column;
          width: 100%;
          border: 1px solid var(--echo-hud-border);
          border-radius: 10px;
          overflow: hidden;
          background: var(--echo-bg);
          box-sizing: border-box;
        }}
        html.echo-is-fullscreen,
        html.echo-is-fullscreen body,
        html.echo-is-fullscreen .echo-container,
        html.echo-is-fullscreen #echo-iv-root {{
          width: 100vw !important;
          height: 100dvh !important;
          max-height: 100dvh !important;
          border-radius: 0 !important;
          border: none !important;
          margin: 0 !important;
        }}
        html.echo-is-fullscreen #canvas-area {{
          flex: 1 1 auto !important;
          height: calc(100dvh - 46px) !important;
          min-height: 0 !important;
        }}
        html.echo-is-fullscreen #visual-stage,
        html.echo-is-fullscreen #visual-target,
        html.echo-is-fullscreen #visual-target-container,
        html.echo-is-fullscreen #celestial-map {{
          height: 100% !important;
          min-height: 0 !important;
        }}
        #hud-bar {{
          margin-bottom: 0 !important;
          border: none !important;
          border-bottom: 1px solid var(--echo-hud-border) !important;
          border-radius: 0 !important;
          padding: 8px 12px !important;
          display: flex;
          align-items: center;
          justify-content: space-between;
          gap: 8px;
          flex-wrap: wrap;
          background: var(--echo-bg);
          z-index: 100;
          color: var(--echo-hud-text);
          font-size: 12px;
        }}
        .echo-iv-title-group {{
          display: flex;
          align-items: center;
          gap: 8px;
          min-width: 0;
          flex: 1;
        }}
        .echo-iv-title {{
          font-weight: 600;
          font-size: 13px;
          color: var(--echo-text);
          white-space: nowrap;
          overflow: hidden;
          text-overflow: ellipsis;
        }}
        .echo-iv-dims {{
          font-size: 11px;
          color: var(--echo-hud-text);
          font-family: 'JetBrains Mono', monospace;
          white-space: nowrap;
          padding: 2px 6px;
          border-radius: 4px;
          background: var(--echo-btn-bg);
          border: 1px solid var(--echo-hud-border);
        }}
        .echo-iv-actions {{
          display: flex;
          align-items: center;
          gap: 6px;
          flex-wrap: wrap;
        }}
        .echo-iv-btn {{
          display: inline-flex;
          align-items: center;
          justify-content: center;
          gap: 5px;
          height: 28px;
          padding: 0 9px;
          border-radius: 6px;
          border: 1px solid var(--echo-btn-border);
          background: var(--echo-btn-bg);
          color: var(--echo-text);
          font-size: 11px;
          font-weight: 600;
          cursor: pointer;
          transition: all 0.15s ease;
          user-select: none;
        }}
        .echo-iv-btn:hover {{
          border-color: var(--echo-accent);
          color: var(--echo-accent);
        }}
        .echo-iv-btn.is-active {{
          border-color: var(--echo-accent);
          background: rgba(59, 130, 246, 0.14);
          color: var(--echo-accent);
        }}
        .echo-iv-btn:disabled {{
          opacity: 0.55;
          cursor: default;
        }}
        #canvas-area {{
          width: 100%;
          min-height: 80px;
          position: relative;
          overflow: hidden;
          display: flex;
          align-items: center;
          justify-content: center;
          background-color: var(--echo-bg);
          box-sizing: border-box;
          padding: 8px;
        }}
        #echo-rv-lock-shield {{
          position: absolute;
          inset: 0;
          z-index: 50;
          background: transparent;
          cursor: default;
        }}
        .btn {{
          background: var(--echo-btn-bg); border: 1px solid var(--echo-btn-border); color: var(--echo-btn-text);
          padding: 4px 12px; border-radius: 6px; cursor: pointer; font-size: 11px; transition: all 0.2s; font-weight: 500;
        }}
        .btn:hover {{ filter: brightness(1.2); border-color: var(--echo-accent); }}

        @media (prefers-color-scheme: dark) {{
          html:not(.light) {{
            --echo-bg: #171717;
            --echo-text: #ececec;
          }}
        }}
      </style>
      <script>
      var lastHeight = 0;
      var reportTimeout = null;
      var disableAutoResize = false;

      function reportHeight() {{
        if (disableAutoResize) return;
        const container = document.querySelector('.echo-container');
        if (!container && !document.body) return;
        const rawH = container ? container.getBoundingClientRect().height : document.body.offsetHeight;
        const h = Math.max(Math.ceil(rawH), 100);
        if (Math.abs(h - lastHeight) > 2) {{
            lastHeight = h;
            parent.postMessage({{ type: 'iframe:height', height: h }}, '*');
        }}
      }}

      window.echoBindFrameFullscreen = function(opts) {{
        opts = opts || {{}};
        const btnEl = opts.btnEl || document.getElementById('echo-iv-btn-fs');
        const maxIcon = opts.maxIcon || {max_icon_j};
        const shrinkIcon = opts.shrinkIcon || {shrink_icon_j};
        const onChange = opts.onChange || null;
        let isFs = document.documentElement.classList.contains('echo-is-fullscreen');

        function applyFsState(nextFs) {{
          const changed = (isFs !== !!nextFs);
          isFs = !!nextFs;
          if (isFs && reportTimeout) {{
            clearTimeout(reportTimeout);
            reportTimeout = null;
          }}
          document.documentElement.classList.toggle('echo-is-fullscreen', isFs);
          disableAutoResize = isFs;
          if (btnEl) {{
            btnEl.classList.toggle('is-active', isFs);
            btnEl.innerHTML = (isFs ? shrinkIcon : maxIcon) + ' <span>' + (isFs ? {lbl_exit_j} : {lbl_fs_j}) + '</span>';
            btnEl.title = isFs ? {title_exit_j} : {title_fs_j};
          }}
          if (changed) {{
            if (typeof onChange === 'function') onChange(isFs);
            try {{ window.dispatchEvent(new Event('resize')); }} catch (e) {{}}
          }}
          if (!isFs && typeof reportHeight === 'function') {{
            lastHeight = 0;
            setTimeout(reportHeight, 50);
          }}
        }}

        function toggleFs() {{
          const targetFs = !isFs;
          applyFsState(targetFs);
          if (targetFs) {{
            const rootEl = document.documentElement;
            const reqFs = rootEl.requestFullscreen || rootEl.webkitRequestFullscreen;
            if (reqFs) {{
              try {{
                Promise.resolve(reqFs.call(rootEl)).catch(() => {{
                  try {{ parent.postMessage({{ type: 'echo:iframe:fullscreen', active: true }}, '*'); }} catch (e) {{}}
                }});
                return;
              }} catch (e) {{}}
            }}
            try {{ parent.postMessage({{ type: 'echo:iframe:fullscreen', active: true }}, '*'); }} catch (e) {{}}
          }} else {{
            if (document.fullscreenElement || document.webkitFullscreenElement) {{
              const exitFs = document.exitFullscreen || document.webkitExitFullscreen;
              if (exitFs) {{
                try {{ Promise.resolve(exitFs.call(document)).catch(() => {{}}); }} catch (e) {{}}
              }}
            }}
            try {{ parent.postMessage({{ type: 'echo:iframe:fullscreen', active: false }}, '*'); }} catch (e) {{}}
          }}
        }}

        if (btnEl && !btnEl.dataset.echoFsBound) {{
          btnEl.dataset.echoFsBound = '1';
          btnEl.onclick = function(e) {{
            e.stopPropagation();
            toggleFs();
          }};
          window.addEventListener('message', (ev) => {{
            if (ev.data && ev.data.type === 'echo:iframe:fullscreen-state') {{
              applyFsState(!!ev.data.active);
            }}
          }});
          document.addEventListener('fullscreenchange', () => {{
            const nativeFs = !!(document.fullscreenElement || document.webkitFullscreenElement);
            if (nativeFs && !isFs) {{
              applyFsState(true);
            }} else if (!nativeFs && isFs) {{
              try {{ parent.postMessage({{ type: 'echo:iframe:fullscreen', active: false }}, '*'); }} catch (e) {{}}
              applyFsState(false);
            }}
          }});
          window.addEventListener('keydown', (ke) => {{
            if (ke.key === 'Escape' && isFs) {{
              ke.stopPropagation();
              if (document.fullscreenElement && document.exitFullscreen) {{
                try {{ document.exitFullscreen().catch(() => {{}}); }} catch (e) {{}}
              }}
              try {{ parent.postMessage({{ type: 'echo:iframe:fullscreen', active: false }}, '*'); }} catch (e) {{}}
              applyFsState(false);
            }}
          }}, true);
        }}

        return {{
          isFullscreen: () => isFs,
          setFullscreen: applyFsState,
          toggle: toggleFs
        }};
      }};
      </script>
    </head>
    <body>
      <div class="echo-container">
        {content}
      </div>
    <script>
      if (window.echoBindFrameFullscreen && document.getElementById('echo-iv-btn-fs')) {{
        window.echoBindFrameFullscreen();
      }}

      function applyThemeClass(theme, customColors) {{
        const root = document.documentElement;
        root.classList.remove('light', 'dark', 'oled-dark');
        if (theme === 'oled-dark') {{
            root.classList.add('dark', 'oled-dark');
        }} else if (theme === 'light') {{
            root.classList.add('light');
        }} else {{
            root.classList.add('dark');
        }}
        if (customColors && typeof customColors === 'object') {{
            if (customColors.bgColor) {{
                root.style.setProperty('--echo-bg', customColors.bgColor);
                root.style.setProperty('--echo-hud-bg', customColors.bgColor);
            }}
            if (customColors.textColor) {{
                root.style.setProperty('--echo-text', customColors.textColor);
                root.style.setProperty('--echo-btn-text', customColors.textColor);
            }}
            if (customColors.borderColor) {{
                root.style.setProperty('--echo-hud-border', customColors.borderColor);
            }}
        }}
        if (typeof reportHeight === 'function') reportHeight();
      }}

      function syncWithParent() {{
        try {{
            if (parent && parent.document && parent.document.documentElement) {{
                const pDoc = parent.document;
                const isDark = pDoc.documentElement.classList.contains('dark');
                const isOled = pDoc.documentElement.classList.contains('oled-dark') || pDoc.documentElement.style.getPropertyValue('--color-gray-900') === '#000000';
                const refEl = pDoc.getElementById('chat-container') || pDoc.querySelector('main') || pDoc.body || pDoc.documentElement;
                let bgColor = '';
                let textColor = '';
                if (refEl && parent.getComputedStyle) {{
                    const cs = parent.getComputedStyle(refEl);
                    if (cs.backgroundColor && cs.backgroundColor !== 'rgba(0, 0, 0, 0)' && cs.backgroundColor !== 'transparent') {{
                        bgColor = cs.backgroundColor;
                    }}
                    if (cs.color) textColor = cs.color;
                }}
                applyThemeClass(isOled ? 'oled-dark' : (isDark ? 'dark' : 'light'), {{ bgColor: bgColor, textColor: textColor }});
                return true;
            }}
        }} catch(e) {{ }}
        try {{
            parent.postMessage({{ type: 'echo:iframe:init' }}, '*');
        }} catch(e) {{ }}
        return false;
      }}

      window.addEventListener('message', (event) => {{
        if (event.data && event.data.type === 'theme-update') {{
            applyThemeClass(event.data.theme, {{
                bgColor: event.data.bgColor || '',
                textColor: event.data.textColor || '',
                borderColor: event.data.borderColor || ''
            }});
        }}
      }});

      const darkMQ = window.matchMedia('(prefers-color-scheme: dark)');
      darkMQ.addEventListener('change', (e) => {{
        let hasOverride = false;
        try {{ hasOverride = !!localStorage.getItem('theme-override'); }} catch(err) {{ }}
        if (!hasOverride) {{
            applyThemeClass(e.matches ? 'dark' : 'light');
        }}
      }});

      function debouncedReport() {{
        clearTimeout(reportTimeout);
        reportTimeout = setTimeout(reportHeight, 150);
      }}

      syncWithParent();

      window.addEventListener('load', () => {{
        syncWithParent();
        reportHeight();
      }});

      if (window.ResizeObserver) {{
          const targetEl = document.querySelector('.echo-container') || document.body;
          const ro = new ResizeObserver(() => {{
            if (!disableAutoResize) debouncedReport();
          }});
          ro.observe(targetEl);
      }}

      setTimeout(reportHeight, 500);
    </script>
    </body>
    </html>
    """


_INFLIGHT_QUOTA_REFRESHES: set[tuple[str, str]] = set()


class EchoUI(EchoRichUI):
    """Moteur de pilotage HUD pour ECHO."""

    @staticmethod
    def get_media_export_js(lang: Optional[str] = None) -> str:
        """Génère les moteurs factorisés window.echoTriggerDownload, window.echoExportImage et window.echoSendToCodex."""
        norm_lang = normalize_lang(lang)
        check_svg = EchoRichUI.get_icon("Check", size=16, color="#4ade80")
        hint_save_j = orjson.dumps(
            t("echo.lib.ui.restricted_save_hint", norm_lang)
        ).decode("utf-8")
        hint_copy_j = orjson.dumps(
            t("echo.lib.ui.restricted_copy_hint", norm_lang)
        ).decode("utf-8")
        close_hint_html = (
            t("echo.lib.ui.click_anywhere_to_close", norm_lang)
            .replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
        )
        return f"""
        window.echoTriggerDownload = function(blob, filename) {{
            if (!blob) return false;
            if (document.hidden) return false;
            const safeName = String(filename || 'download').split('/').pop() || 'download';
            const url = URL.createObjectURL(blob);
            const a = document.createElement('a');
            a.style.display = 'none';
            a.href = url;
            a.download = safeName;
            document.body.appendChild(a);
            a.click();
            a.remove();
            setTimeout(() => URL.revokeObjectURL(url), 1000);
            return true;
        }};

        window.echoExportImage = async function(opts) {{
            if (!opts || !opts.imgEl) return false;
            const imgEl = opts.imgEl;
            const mode = opts.mode || 'copy';
            const btnEl = opts.btnEl || null;
            const natW = imgEl.naturalWidth || imgEl.width || 0;
            const natH = imgEl.naturalHeight || imgEl.height || 0;
            if (!natW || !natH) return false;

            const flashButton = (btn) => {{
                if (!btn) return;
                if (!btn.dataset.echoOrigHtml) btn.dataset.echoOrigHtml = btn.innerHTML;
                if (btn.dataset.echoOrigColor === undefined) btn.dataset.echoOrigColor = btn.style.color || '';
                if (btn._echoFlashTimer) clearTimeout(btn._echoFlashTimer);
                btn.innerHTML = "{check_svg}";
                btn.style.color = '#4ade80';
                btn._echoFlashTimer = setTimeout(() => {{
                    btn.innerHTML = btn.dataset.echoOrigHtml;
                    btn.style.color = btn.dataset.echoOrigColor;
                    btn._echoFlashTimer = null;
                }}, 1000);
            }};

            const showFallback = (url, fbMode) => {{
                const actionLabel = (fbMode === 'save')
                    ? {hint_save_j}
                    : {hint_copy_j};
                const over = document.createElement('div');
                over.style.cssText = 'position:fixed; inset:0; background:rgba(0,0,0,0.85); z-index:20000; display:flex; flex-direction:column; align-items:center; justify-content:center; color:white; backdrop-filter:blur(5px); padding:20px;';
                over.innerHTML = `
                    <p style="background:#4ade80; color:black; padding:8px 16px; border-radius:20px; font-weight:bold; margin-bottom:20px; text-align:center;">${{actionLabel}}</p>
                    <img src="${{url}}" style="max-width:90%; max-height:70%; border:2px solid #555; border-radius:8px; box-shadow:0 0 50px rgba(0,0,0,0.5);" />
                    <p style="margin-top:20px; color:#aaa; cursor:pointer; font-size:14px;">{close_hint_html}</p>
                `;
                over.onclick = () => over.remove();
                document.body.appendChild(over);
            }};

            const parseDataUri = (src) => {{
                if (!src || !src.startsWith('data:')) return null;
                const commaIdx = src.indexOf(',');
                if (commaIdx === -1) return null;
                const meta = src.substring(5, commaIdx);
                const isB64 = meta.endsWith(';base64');
                const mime = (isB64 ? meta.slice(0, -7) : meta) || 'image/png';
                if (!isB64) return null;
                const b64 = src.substring(commaIdx + 1);
                const binStr = atob(b64);
                const bytes = new Uint8Array(binStr.length);
                for (let i = 0; i < binStr.length; i++) bytes[i] = binStr.charCodeAt(i);
                return {{ blob: new Blob([bytes], {{ type: mime }}), mime: mime }};
            }};

            const triggerDownload = (blob, name) => {{
                window.echoTriggerDownload(blob, name);
            }};

            const extFromMime = (mime) => {{
                const m = (mime || '').toLowerCase();
                const map = {{
                    'image/png': '.png', 'image/jpeg': '.jpg', 'image/jpg': '.jpg',
                    'image/webp': '.webp', 'image/gif': '.gif', 'image/svg+xml': '.svg',
                    'image/bmp': '.bmp', 'image/x-icon': '.ico', 'image/avif': '.avif'
                }};
                return map[m] || '.png';
            }};

            let isCropped = false;
            let sx = 0, sy = 0, sw = natW, sh = natH;
            const cropBox = opts.cropBoxEl || null;
            const canvasContainer = opts.canvasContainerEl || null;
            if (opts.isCropping && cropBox && canvasContainer && cropBox.style.display !== 'none') {{
                const rect = cropBox.getBoundingClientRect();
                const cRect = canvasContainer.getBoundingClientRect();
                if (cRect.width > 0 && cRect.height > 0) {{
                    const scaleX = natW / cRect.width, scaleY = natH / cRect.height;
                    sx = Math.max(0, (rect.left - cRect.left) * scaleX);
                    sy = Math.max(0, (rect.top - cRect.top) * scaleY);
                    sw = Math.min(rect.width * scaleX, natW - sx);
                    sh = Math.min(rect.height * scaleY, natH - sy);
                    if (sw > 5 && sh > 5) isCropped = true;
                }}
            }}

            const buildCanvas = () => {{
                const canvas = document.createElement('canvas');
                const ctx = canvas.getContext('2d');
                if (isCropped) {{
                    canvas.width = Math.round(sw);
                    canvas.height = Math.round(sh);
                    ctx.imageSmoothingEnabled = true;
                    ctx.imageSmoothingQuality = 'high';
                    ctx.drawImage(imgEl, sx, sy, sw, sh, 0, 0, canvas.width, canvas.height);
                }} else {{
                    canvas.width = natW;
                    canvas.height = natH;
                    ctx.imageSmoothingEnabled = true;
                    ctx.imageSmoothingQuality = 'high';
                    ctx.drawImage(imgEl, 0, 0);
                }}
                return canvas;
            }};

            const src = imgEl.src || '';

            if (mode === 'save') {{
                if (!isCropped) {{
                    const parsed = parseDataUri(src);
                    if (parsed) {{
                        const ext = extFromMime(parsed.mime);
                        let dlName = opts.filename || ('ECHO_IMAGE_' + Date.now() + ext);
                        if (dlName.indexOf('.') === -1) dlName += ext;
                        triggerDownload(parsed.blob, dlName);
                        flashButton(btnEl);
                        return true;
                    }}
                    if (src.startsWith('blob:')) {{
                        try {{
                            const resp = await fetch(src);
                            const b = await resp.blob();
                            const ext = extFromMime(b.type);
                            let dlName = opts.filename || ('ECHO_IMAGE_' + Date.now() + ext);
                            if (dlName.indexOf('.') === -1) dlName += ext;
                            triggerDownload(b, dlName);
                            flashButton(btnEl);
                            return true;
                        }} catch (e) {{}}
                    }}
                    if (src.startsWith('http://') || src.startsWith('https://')) {{
                        try {{
                            const resp = await fetch(src, {{ mode: 'cors', credentials: 'omit' }});
                            if (resp.ok) {{
                                const b = await resp.blob();
                                const ext = extFromMime(b.type);
                                let dlName = opts.filename || ('ECHO_IMAGE_' + Date.now() + ext);
                                if (dlName.indexOf('.') === -1) dlName += ext;
                                triggerDownload(b, dlName);
                                flashButton(btnEl);
                                return true;
                            }}
                        }} catch (e) {{}}
                    }}
                }}
                let canvas;
                try {{
                    canvas = buildCanvas();
                }} catch (err) {{
                    showFallback(src, 'save');
                    return false;
                }}
                let dlName = opts.filename || ('ECHO_REPLAY_' + (isCropped ? 'Crop' : 'Full') + '_' + Date.now() + '.png');
                if (dlName.indexOf('.') === -1) dlName += '.png';
                return new Promise((resolve) => {{
                    try {{
                        canvas.toBlob((blob) => {{
                            if (!blob) {{ showFallback(src, 'save'); resolve(false); return; }}
                            triggerDownload(blob, dlName);
                            flashButton(btnEl);
                            resolve(true);
                        }}, 'image/png');
                    }} catch (err) {{
                        showFallback(src, 'save');
                        resolve(false);
                    }}
                }});
            }}

            // Mode 'copy' (Presse-papier W3C ClipboardItem image/png)
            if (!navigator.clipboard || !window.ClipboardItem) {{
                try {{
                    const c = buildCanvas();
                    showFallback(c.toDataURL('image/png'), 'copy');
                }} catch (err) {{
                    showFallback(src, 'copy');
                }}
                return false;
            }}

            if (!isCropped && src.startsWith('blob:')) {{
                try {{
                    const resp = await fetch(src);
                    const b = await resp.blob();
                    if (b && b.type === 'image/png') {{
                        await navigator.clipboard.write([new ClipboardItem({{ 'image/png': b }})]);
                        flashButton(btnEl);
                        return true;
                    }}
                }} catch (e) {{}}
            }}

            if (!isCropped && src.startsWith('data:image/png;base64,')) {{
                const parsed = parseDataUri(src);
                if (parsed) {{
                    try {{
                        await navigator.clipboard.write([new ClipboardItem({{ 'image/png': parsed.blob }})]);
                        flashButton(btnEl);
                        return true;
                    }} catch (err) {{
                        showFallback(src, 'copy');
                        return false;
                    }}
                }}
            }}

            let canvas;
            try {{
                canvas = buildCanvas();
            }} catch (err) {{
                showFallback(src, 'copy');
                return false;
            }}
            return new Promise((resolve) => {{
                try {{
                    canvas.toBlob(async (blob) => {{
                        if (!blob) {{ showFallback(src, 'copy'); resolve(false); return; }}
                        try {{
                            await navigator.clipboard.write([new ClipboardItem({{ 'image/png': blob }})]);
                            flashButton(btnEl);
                            resolve(true);
                        }} catch (err) {{
                            try {{
                                showFallback(canvas.toDataURL('image/png'), 'copy');
                            }} catch (e2) {{
                                showFallback(src, 'copy');
                            }}
                            resolve(false);
                        }}
                    }}, 'image/png');
                }} catch (err) {{
                    showFallback(src, 'copy');
                    resolve(false);
                }}
            }});
        }};

        window.echoSendToCodex = function(opts) {{
            if (!opts) return false;
            const btnEl = opts.btnEl || null;
            const reqId = 'cdx_' + Date.now() + '_' + Math.random().toString(36).slice(2, 7);
            if (!(window.parent && window.parent !== window)) {{
                if (btnEl) btnEl.disabled = false;
                return false;
            }}
            if (opts.error) {{
                window.parent.postMessage({{ type: 'echo:save-to-codex', reqId: reqId, error: String(opts.error) }}, '*');
                if (btnEl) btnEl.disabled = false;
                return false;
            }}
            if (btnEl) btnEl.disabled = true;
            let timer = null;
            const cleanup = function() {{
                window.removeEventListener('message', onResp);
                if (timer) {{
                    clearTimeout(timer);
                    timer = null;
                }}
                if (btnEl) btnEl.disabled = false;
            }};
            function onResp(e) {{
                if (e.source !== window.parent) return;
                const d = e.data;
                if (!d || d.reqId !== reqId) return;
                if (d.type !== 'echo:codex-saved' && d.type !== 'echo:codex-error') return;
                cleanup();
                if (d.type === 'echo:codex-saved' && btnEl) {{
                    if (opts.onSuccessHtml && opts.origHtml) {{
                        btnEl.innerHTML = opts.onSuccessHtml;
                        setTimeout(function() {{
                            btnEl.innerHTML = opts.origHtml;
                        }}, 1500);
                    }}
                }}
            }}
            timer = setTimeout(cleanup, 15000);
            window.addEventListener('message', onResp);
            window.parent.postMessage({{
                type: 'echo:save-to-codex',
                reqId: reqId,
                filename: opts.filename || 'schema.png',
                mimeType: opts.mimeType || 'image/png',
                dataUrl: opts.dataUrl || ''
            }}, '*');
            return true;
        }};
        """

    @staticmethod
    def calculate_context_delta(
        current: Optional[Dict[str, Any]],
        previous: Optional[Dict[str, Any]],
        max_context_size: int = ECHO_MAX_CONTEXT_SIZE
    ) -> Dict[str, Any]:
        """Calcule le différentiel unitaire de tokens et l'impact capacitaire entre deux tours."""
        cur = current or {}
        prev = previous or {}

        c_prompt = int(cur.get("promptTokenCount", 0))
        c_candidates = int(cur.get("candidatesTokenCount", 0))
        c_cache = int(cur.get("cachedContentTokenCount", 0))
        c_total = int(cur.get("totalTokenCount", 0))

        p_prompt = int(prev.get("promptTokenCount", 0))
        p_candidates = int(prev.get("candidatesTokenCount", 0))
        p_cache = int(prev.get("cachedContentTokenCount", 0))
        p_total = int(prev.get("totalTokenCount", 0))

        is_first_turn = bool(prev.get("is_first_turn")) or (p_total == 0 and c_total > 0 and bool(prev))
        has_prev = p_total > 0 or is_first_turn

        delta_total = (c_total - p_total) if has_prev else 0
        delta_prompt = (c_prompt - p_prompt) if has_prev else 0
        delta_candidates = (c_candidates - p_candidates) if has_prev else 0
        delta_cache = (c_cache - p_cache) if has_prev else 0

        max_size = max(1, int(max_context_size or ECHO_MAX_CONTEXT_SIZE))
        capacity_lost_pct = (delta_total / max_size) * 100.0 if has_prev else 0.0

        if not is_first_turn and has_prev and p_prompt > 0:
            growth_pct = (delta_prompt / p_prompt) * 100.0
        elif not is_first_turn and has_prev and p_total > 0:
            growth_pct = (delta_total / p_total) * 100.0
        else:
            growth_pct = 0.0

        p_q5 = prev.get("quota_5h_fraction")
        c_q5 = cur.get("quota_5h_fraction")
        delta_q5 = round((float(c_q5) - float(p_q5)) * 100.0, 1) if (p_q5 is not None and c_q5 is not None) else None

        p_qw = prev.get("quota_weekly_fraction")
        c_qw = cur.get("quota_weekly_fraction")
        delta_qw = round((float(c_qw) - float(p_qw)) * 100.0, 1) if (p_qw is not None and c_qw is not None) else None

        return {
            "has_delta": has_prev,
            "delta_total": delta_total,
            "delta_prompt": delta_prompt,
            "delta_candidates": delta_candidates,
            "delta_cache": delta_cache,
            "capacity_lost_pct": round(capacity_lost_pct, 3),
            "growth_pct": round(growth_pct, 1),
            "delta_quota_5h": delta_q5,
            "delta_quota_weekly": delta_qw,
            "is_first_turn": is_first_turn,
        }

    _ENGINE_GAUGE_TRANSIENT_KEYS = frozenset({
        "quota_5h_fraction",
        "quota_5h_reset",
        "quota_5h_disabled",
        "quota_weekly_fraction",
        "quota_weekly_reset",
        "quota_rpd_rem",
        "quota_rpd_lim",
        "quota_rpm_rem",
        "quota_rpm_lim",
        "quota_fraction",
        "quota_reset",
        "quota_type",
        "quota_str",
        "credits_val",
        "plan_name",
        "user_email",
        "google_email",
        "user_tier",
        "project_id",
        "tenant_id",
        "auth_sources",
        "quota_payload",
    })

    @staticmethod
    def _resolve_effective_model_key(
        user_id: str,
        chat_id: Optional[str],
        logical_model_key: Optional[str] = None,
        default: str = "MODEL_ZEPHYR",
    ) -> str:
        """Résout la clé modèle effective (argument explicite > dernier modèle du chat > défaut)."""
        if logical_model_key:
            return logical_model_key
        if chat_id:
            try:
                from echo_state_manager import EchoStateManager

                last_model = EchoStateManager(user_id, chat_id).get_last_active_model()
                if last_model:
                    return last_model
            except Exception:
                pass
        return default

    @staticmethod
    def strip_forced_admin_identity(payload: Any, *, nullify: bool = False) -> Any:
        """Retire ou annule les champs d'identité du compte admin forcé dans un payload."""
        if not isinstance(payload, dict):
            return payload
        if nullify:
            payload["user_email"] = None
            payload["project_id"] = None
            payload["tenant_id"] = None
            payload.pop("google_email", None)
        else:
            for _secret_key in ("user_email", "google_email", "project_id", "tenant_id"):
                payload.pop(_secret_key, None)
        return payload

    @staticmethod
    def merge_gauge_snapshot_into_context_stats(
        context_stats: Dict[str, Any],
        gauge_snap: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Fusionne un instantané moteur dans context_stats en purgeant les clés transitoires si moteur/quota change."""
        prev_quota_mode = context_stats.get("quota_mode")
        new_quota_mode = gauge_snap.get("quota_mode")
        prev_engine_id = context_stats.get("engine_id")
        new_engine_id = gauge_snap.get("engine_id")
        if prev_quota_mode != new_quota_mode or prev_engine_id != new_engine_id:
            for key in EchoUI._ENGINE_GAUGE_TRANSIENT_KEYS:
                if key not in gauge_snap:
                    context_stats.pop(key, None)

        for k, v in gauge_snap.items():
            if k == "max_tokens":
                if isinstance(v, int) and not isinstance(v, bool) and v > 0:
                    context_stats["max_tokens"] = v
            elif k not in ("used_tokens", "input_tokens", "output_tokens", "cached_tokens", "thinking_tokens"):
                context_stats[k] = v
        return context_stats

    @staticmethod
    def _call_engine_quota_snapshot_kwargs(
        engine: Any,
        cred_user_id: Optional[str] = None,
        cred_users_root: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Construit les kwargs optionnels (cred_user_id/cred_users_root) acceptés par engine.get_quota_snapshot."""
        kwargs: Dict[str, Any] = {}
        if cred_user_id is None and cred_users_root is None:
            return kwargs
        try:
            sig = inspect.signature(engine.get_quota_snapshot)
            params = sig.parameters
            accepts_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
        except (TypeError, ValueError):
            return kwargs
        if cred_user_id is not None and (accepts_var_kw or "cred_user_id" in params):
            kwargs["cred_user_id"] = cred_user_id
        if cred_users_root is not None and (accepts_var_kw or "cred_users_root" in params):
            kwargs["cred_users_root"] = cred_users_root
        return kwargs

    @staticmethod
    async def deploy_context_gauge(
            events: Any,
            plan_name: str = "",
            credits_val: str = "N/A",
            quota_str: str = "",
            c_t: int = 0,
            active_p_t: int = 0,
            g_t: int = 0,
            max_t: int = ECHO_MAX_CONTEXT_SIZE,
            cache_pct: float = 0.0,
            prompt_pct: float = 0.0,
            gen_pct: float = 0.0,
            user_email: Optional[str] = None,
            user_tier: Optional[str] = None,
            project_id: Optional[str] = None,
            tenant_id: Optional[str] = None,
            auth_sources: Optional[list] = None,
            quota_fraction: float = 1.0,
            quota_reset: str = "N/A",
            quota_type: str = "UNKNOWN",
            quota_model: str = "",
            quota_rpd_rem: str = "N/A",
            quota_rpd_lim: str = "N/A",
            quota_rpm_rem: str = "N/A",
            quota_rpm_lim: str = "N/A",
            quota_5h_fraction: Optional[float] = None,
            quota_5h_reset: str = "N/A",
            quota_5h_disabled: bool = False,
            quota_weekly_fraction: Optional[float] = None,
            quota_weekly_reset: str = "N/A",
            delta: Optional[Dict[str, Any]] = None,
            compaction_count: int = 0,
            compacted_turns: int = 0,
            is_pending: bool = False,
            chat_id: Optional[str] = None,
            engine_id: str = "",
            engine_label: str = "",
            quota_mode: str = "",
            quota_payload: Optional[Dict[str, Any]] = None,
            binding_mode: str = ""):
        """Déploie ou met à jour le HUD contextuel ECHO de façon unifiée et non-bloquante."""
        payload = {
            "chat_id": chat_id or (getattr(events, "chat_id", None) if events else None),
            "tenant_id": tenant_id,
            "plan_name": plan_name,
            "credits_val": credits_val,
            "quota_str": quota_str,
            "cachedContentTokenCount": c_t,
            "promptTokenCount": (c_t + active_p_t),
            "candidatesTokenCount": g_t,
            "totalTokenCount": (c_t + active_p_t + g_t),
            "max_tokens": max_t,
            "user_email": user_email,
            "user_tier": user_tier,
            "project_id": project_id,
            "auth_sources": auth_sources or [],
            "quota_fraction": quota_fraction,
            "quota_reset": quota_reset,
            "quota_type": quota_type,
            "quota_model": quota_model,
            "quota_rpd_rem": quota_rpd_rem,
            "quota_rpd_lim": quota_rpd_lim,
            "quota_rpm_rem": quota_rpm_rem,
            "quota_rpm_lim": quota_rpm_lim,
            "quota_5h_fraction": quota_5h_fraction,
            "quota_5h_reset": quota_5h_reset,
            "quota_5h_disabled": quota_5h_disabled,
            "quota_weekly_fraction": quota_weekly_fraction,
            "quota_weekly_reset": quota_weekly_reset,
            "delta": delta or {},
            "compaction_count": compaction_count,
            "compacted_turns": compacted_turns,
            "is_pending": is_pending,
            "engine_id": engine_id,
            "engine_label": engine_label,
            "quota_mode": quota_mode,
            "quota_payload": quota_payload or {},
            "binding_mode": binding_mode,
        }

        # Diffusion SSE immédiate via EchoWindowManager (privée au propriétaire)
        try:
            from echo_window_manager import get_window_manager
            uid = getattr(events, "user_id", None) or "system"
            await get_window_manager().send_to_user(uid, {
                "type": "echo_context_gauge",
                "chat_id": payload.get("chat_id"),
                "payload": payload,
            })
        except Exception:
            pass

    @staticmethod
    def resolve_engine_gauge_snapshot_sync(
        user_id: str,
        chat_id: Optional[str],
        logical_model_key: Optional[str] = None,
        raw_quota_override: Optional[Dict[str, Any]] = None,
        engine_override: Any = None,
        model_spec_override: Any = None,
        resolved_options_override: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Résout de façon synchrone les métadonnées moteur et l'instantané de quota normalisé pour le HUD."""
        from engines import EchoEngineRouter
        from engines.engine_db import EngineDbStore

        resolved_options: Dict[str, Any] = {}
        if engine_override is not None and model_spec_override is not None:
            engine = engine_override
            model_spec = model_spec_override
            if isinstance(resolved_options_override, dict):
                resolved_options = resolved_options_override
        else:
            eff_model_key = EchoUI._resolve_effective_model_key(
                user_id, chat_id, logical_model_key, default="MODEL_ZEPHYR"
            )
            resolved_engine, resolved_model_spec, resolved_opts = EchoEngineRouter().resolve_binding(
                user_id, eff_model_key, chat_id=chat_id
            )
            engine = engine_override if engine_override is not None else resolved_engine
            model_spec = model_spec_override if model_spec_override is not None else resolved_model_spec
            if isinstance(resolved_opts, dict):
                resolved_options = resolved_opts

        binding_mode = str(resolved_options.get("_binding_mode") or "per_user")
        cred_uid = str(resolved_options.get("_cred_user_id") or user_id)
        cred_root = resolved_options.get("_cred_users_root")
        is_forced = binding_mode == "forced"

        max_tokens = model_spec.max_input_tokens or ECHO_MAX_CONTEXT_SIZE
        engine_id = engine.spec.engine_id
        engine_label = str(resolved_options.get("_engine_display_name") or engine.spec.label)
        quota_mode = engine.spec.quota_mode

        result: Dict[str, Any] = {
            "engine_id": engine_id,
            "engine_label": engine_label,
            "quota_mode": quota_mode,
            "binding_mode": binding_mode,
            "max_tokens": max_tokens,
            "quota_model": model_spec.id,
            "quota_payload": {},
        }

        if quota_mode == "usage_ledger":
            by_model: Dict[str, Any] = {}
            try:
                db = EngineDbStore(engine.spec)
                # Toujours agréger sur l'utilisateur réel (pas cred_uid) pour sa propre facture.
                by_model = db.get_usage_summary(user_id) or {}
            except Exception:
                by_model = {}
            totals = {
                "input_tokens": sum(int((v or {}).get("input_tokens") or 0) for v in by_model.values()),
                "cached_tokens": sum(int((v or {}).get("cached_tokens") or 0) for v in by_model.values()),
                "output_tokens": sum(int((v or {}).get("output_tokens") or 0) for v in by_model.values()),
                "estimated_cost_usd": sum(float((v or {}).get("estimated_cost_usd") or 0.0) for v in by_model.values()),
                "requests_count": sum(int((v or {}).get("requests_count") or 0) for v in by_model.values()),
            }
            result.update({
                "quota_type": "USAGE_LEDGER",
                "quota_payload": {"mode": "usage_ledger", "totals": totals, "by_model": by_model},
                "plan_name": engine_label,
                "credits_val": None,
            })
            return result

        if quota_mode == "unmetered":
            result.update({
                "quota_type": "UNMETERED",
                "quota_payload": {"mode": "unmetered"},
                "plan_name": engine_label,
            })
            return result

        # windows_5h_weekly
        cached_snap: Optional[Dict[str, Any]] = None
        creds: Dict[str, Any] = {}
        has_oauth = False
        try:
            cached_snap = engine.get_cached_quota_snapshot(cred_uid, users_root=cred_root)
        except Exception:
            cached_snap = None
        if quota_mode == "windows_5h_weekly":
            try:
                auth_status = engine.get_auth_status(cred_uid, users_root=cred_root)
                has_oauth = bool(auth_status.get("oauth_connected") or auth_status.get("configured"))
                if has_oauth:
                    creds = {
                        "user_email": auth_status.get("user_email") or "",
                        "user_tier": auth_status.get("user_tier") or "",
                        "project_id": auth_status.get("project_id") or "",
                    }
            except Exception:
                creds = {}
                has_oauth = False

        def _is_normalized(d: Any) -> bool:
            return isinstance(d, dict) and (
                d.get("quota_type") == "CODE_ASSIST"
                or any(d.get(k) is not None for k in ("quota_5h_fraction", "quota_weekly_fraction", "credits_val"))
            )

        snap: Optional[Dict[str, Any]] = (
            raw_quota_override if _is_normalized(raw_quota_override)
            else (cached_snap if isinstance(cached_snap, dict) else None)
        )
        has_normalized = _is_normalized(snap)

        if has_normalized and snap is not None:
            raw_qfrac = snap.get("quota_fraction")
            try:
                q_frac = float(raw_qfrac) if raw_qfrac is not None and not isinstance(raw_qfrac, bool) else 1.0
            except (TypeError, ValueError):
                q_frac = 1.0

            def _fmt_ui_reset(iso_val: Any, frac_val: Any, fallback_val: Any) -> str:
                iso_str = str(iso_val or "").strip()
                fb_str = str(fallback_val or "").strip() or "N/A"
                if iso_str and iso_str != "N/A":
                    try:
                        from engines.helpers import format_quota_reset_time
                        frac_f = float(frac_val) if isinstance(frac_val, (int, float)) and not isinstance(frac_val, bool) else None
                        return format_quota_reset_time(iso_str, remaining_fraction=frac_f)
                    except Exception:
                        return fb_str if fb_str != "N/A" else iso_str
                return fb_str

            q5_frac = snap.get("quota_5h_fraction")
            qw_frac = snap.get("quota_weekly_fraction")
            result.update({
                "auth_sources": list(snap.get("auth_sources") or (["OAUTH2"] if has_oauth else [])),
                "quota_type": str(snap.get("quota_type") or "CODE_ASSIST"),
                "user_email": None if is_forced else (snap.get("user_email") or creds.get("user_email") or result.get("user_email")),
                "user_tier": snap.get("user_tier") or creds.get("user_tier") or "",
                "project_id": None if is_forced else (snap.get("project_id") or creds.get("project_id") or ""),
                "tenant_id": None if is_forced else (snap.get("tenant_id") or ""),
                "credits_val": str(snap.get("credits_val")) if snap.get("credits_val") is not None else "0",
                "quota_fraction": q_frac,
                "quota_5h_fraction": q5_frac,
                "quota_5h_disabled": bool(snap.get("quota_5h_disabled", False)),
                "quota_weekly_fraction": qw_frac,
                "quota_rpd_rem": str(snap.get("quota_rpd_rem") or "N/A"),
                "quota_rpd_lim": str(snap.get("quota_rpd_lim") or "N/A"),
                "quota_rpm_rem": str(snap.get("quota_rpm_rem") or "N/A"),
                "quota_rpm_lim": str(snap.get("quota_rpm_lim") or "N/A"),
                "quota_5h_reset": _fmt_ui_reset(snap.get("quota_5h_reset_iso"), q5_frac, snap.get("quota_5h_reset")),
                "quota_weekly_reset": _fmt_ui_reset(snap.get("quota_weekly_reset_iso"), qw_frac, snap.get("quota_weekly_reset")),
                "quota_reset": _fmt_ui_reset(snap.get("quota_reset_iso"), q_frac, snap.get("quota_reset")),
            })
        elif has_oauth:
            result.update({
                "auth_sources": ["OAUTH2"],
                "quota_type": "CODE_ASSIST",
                "user_email": None if is_forced else (creds.get("user_email") or None),
                "user_tier": creds.get("user_tier") or None,
                "project_id": None if is_forced else (creds.get("project_id") or None),
                "tenant_id": None if is_forced else result.get("tenant_id"),
                "credits_val": "0",
                "quota_fraction": 1.0,
            })

        result.update({
            "engine_id": engine_id,
            "engine_label": engine_label,
            "quota_mode": quota_mode,
            "binding_mode": binding_mode,
            "max_tokens": max_tokens,
        })
        payload = dict(result.get("quota_payload") or {})
        if isinstance(cached_snap, dict):
            payload.update(cached_snap)
        if isinstance(raw_quota_override, dict):
            payload.update(raw_quota_override)
        if is_forced:
            # Masquage strict : ne jamais exposer l'identité/projet du compte admin forcé.
            EchoUI.strip_forced_admin_identity(result, nullify=True)
            EchoUI.strip_forced_admin_identity(payload, nullify=False)
        if payload:
            result["quota_payload"] = payload
        if not is_forced:
            user_email = result.get("user_email") or (creds.get("user_email") if isinstance(creds, dict) else None)
            if user_email and not result.get("google_email"):
                result["google_email"] = user_email
        return result

    _PRIVATE_OWNER_GAUGE_KEYS = frozenset({
        "user_email",
        "google_email",
        "project_id",
        "tenant_id",
        "user_tier",
        "quota_payload",
        "quota_type",
        "plan_name",
        "credits_val",
        "quota_fraction",
        "quota_reset",
        "quota_model",
        "quota_5h_fraction",
        "quota_5h_reset",
        "quota_5h_disabled",
        "quota_weekly_fraction",
        "quota_weekly_reset",
        "quota_rpd_rem",
        "quota_rpd_lim",
        "quota_rpm_rem",
        "quota_rpm_lim",
        "auth_sources",
        "quota_str",
    })

    @staticmethod
    def redact_snapshot_for_viewer(snapshot: Any, *, is_owner: bool) -> Any:
        """Masque l'identité moteur, les quotas et les coûts PAYG du propriétaire pour un lecteur tiers."""
        if is_owner or not isinstance(snapshot, dict):
            return snapshot
        for key in EchoUI._PRIVATE_OWNER_GAUGE_KEYS:
            snapshot.pop(key, None)
        ctx_stats = snapshot.get("context_stats")
        if isinstance(ctx_stats, dict):
            for key in EchoUI._PRIVATE_OWNER_GAUGE_KEYS:
                ctx_stats.pop(key, None)
        return snapshot

    @staticmethod
    async def resolve_engine_gauge_snapshot(
        user_id: str,
        chat_id: Optional[str],
        logical_model_key: Optional[str] = None,
        force_refresh: bool = False,
    ) -> Dict[str, Any]:
        """Résout les métadonnées moteur et l'instantané de quota normalisé pour le HUD."""
        from engines import EchoEngineRouter

        raw_snap: Optional[Dict[str, Any]] = None
        eff_model = EchoUI._resolve_effective_model_key(
            user_id, chat_id, logical_model_key, default="MODEL_ZEPHYR"
        )
        engine, model_spec, resolved_opts = EchoEngineRouter().resolve_binding(
            user_id, eff_model, chat_id=chat_id
        )
        opts = resolved_opts if isinstance(resolved_opts, dict) else {}
        if engine.spec.quota_mode == "windows_5h_weekly":
            try:
                snap_kwargs = EchoUI._call_engine_quota_snapshot_kwargs(
                    engine,
                    cred_user_id=opts.get("_cred_user_id"),
                    cred_users_root=opts.get("_cred_users_root"),
                )
                snap = await engine.get_quota_snapshot(
                    user_id, force_refresh=force_refresh, **snap_kwargs
                )
                if isinstance(snap, dict):
                    raw_snap = snap
            except Exception:
                raw_snap = None
        return EchoUI.resolve_engine_gauge_snapshot_sync(
            user_id,
            chat_id,
            logical_model_key=eff_model,
            raw_quota_override=raw_snap,
            engine_override=engine,
            model_spec_override=model_spec,
            resolved_options_override=opts,
        )

    @staticmethod
    def schedule_engine_quota_refresh_background(
        user_id: str,
        chat_id: Optional[str],
        logical_model_key: Optional[str] = None,
        engine_override: Any = None,
        cred_user_id: Optional[str] = None,
        cred_users_root: Optional[str] = None,
    ) -> bool:
        """Planifie un rafraîchissement quota non bloquant dédupliqué par (cred_user_id, engine_id)."""
        from engines import EchoEngineRouter

        eff_model: Optional[str] = logical_model_key
        model_spec_override: Any = None
        resolved_opts_override: Optional[Dict[str, Any]] = None
        if engine_override is None:
            eff_model = EchoUI._resolve_effective_model_key(
                user_id, chat_id, logical_model_key, default="MODEL_ZEPHYR"
            )
            try:
                engine, model_spec_override, raw_opts = EchoEngineRouter().resolve_binding(
                    user_id, eff_model, chat_id=chat_id
                )
            except Exception:
                return False
            resolved_opts_override = raw_opts if isinstance(raw_opts, dict) else {}
            eff_cred_uid = cred_user_id or resolved_opts_override.get("_cred_user_id") or user_id
            eff_cred_root = (
                cred_users_root
                if cred_users_root is not None
                else resolved_opts_override.get("_cred_users_root")
            )
        else:
            engine = engine_override
            eff_cred_uid = cred_user_id or user_id
            eff_cred_root = cred_users_root

        if engine.spec.quota_mode != "windows_5h_weekly":
            return False
        key = (str(eff_cred_uid), engine.spec.engine_id)
        if key in _INFLIGHT_QUOTA_REFRESHES:
            return False
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return False
        _INFLIGHT_QUOTA_REFRESHES.add(key)

        async def _bg_refresh() -> None:
            try:
                snap_kwargs = EchoUI._call_engine_quota_snapshot_kwargs(
                    engine,
                    cred_user_id=eff_cred_uid,
                    cred_users_root=eff_cred_root,
                )
                snap = await engine.get_quota_snapshot(
                    user_id, force_refresh=False, **snap_kwargs
                )
                if chat_id:
                    from echo_window_manager import get_window_manager

                    wm = get_window_manager()
                    clean_uid = str(user_id or "").strip()
                    if clean_uid and wm._subscribers.get(clean_uid):
                        from echo_state_manager import EchoStateManager

                        sm = EchoStateManager(user_id, chat_id)
                        if os.path.isfile(sm.db_path):
                            context_stats = sm.get_last_context_stats() or {}
                            prev_stats = sm.get_previous_context_stats()
                            last_model = eff_model or sm.get_last_active_model() or "MODEL_ZEPHYR"
                            gauge_snap = EchoUI.resolve_engine_gauge_snapshot_sync(
                                user_id,
                                chat_id,
                                logical_model_key=last_model,
                                raw_quota_override=snap if isinstance(snap, dict) else None,
                                engine_override=engine,
                                model_spec_override=model_spec_override,
                                resolved_options_override=resolved_opts_override,
                            )
                            payload = dict(context_stats)
                            if isinstance(gauge_snap, dict):
                                EchoUI.merge_gauge_snapshot_into_context_stats(payload, gauge_snap)
                            if prev_stats is not None or payload:
                                max_ctx = payload.get("max_tokens") or ECHO_MAX_CONTEXT_SIZE
                                payload["delta"] = EchoUI.calculate_context_delta(
                                    payload, prev_stats, max_context_size=max_ctx
                                )
                            payload.setdefault("chat_id", chat_id)
                            await wm.send_to_user(
                                user_id,
                                {
                                    "type": "echo_context_gauge",
                                    "chat_id": chat_id,
                                    "payload": payload,
                                },
                            )
            except Exception:
                pass
            finally:
                _INFLIGHT_QUOTA_REFRESHES.discard(key)

        loop.create_task(_bg_refresh())
        return True

    @classmethod
    def image_viewer(
            cls,
            img_url: str,
            title: Optional[str] = None,
            filename: str = "",
            is_remote_fallback: bool = False,
            gallery: Optional[List[Dict[str, Any]]] = None,
            lang: Optional[str] = None) -> HTMLResponse:
        """Génère une Iframe inline responsive et auto-adaptative pour l'affichage d'images (locales B64 ou distantes) avec outils de copie, d'export et galerie multi-essais."""
        norm_lang = normalize_lang(lang)
        img_url_j = orjson.dumps(img_url or "").decode("utf-8")
        fname_j = orjson.dumps(filename or "").decode("utf-8")
        gallery_j = orjson.dumps(gallery or []).decode("utf-8")
        resolved_title = title or t("echo.lib.ui.image_preview_title", norm_lang)
        safe_title = (
            resolved_title
            .replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
            .replace('"', "&quot;")
        )
        copy_icon = cls.get_icon("Copy", size=15)
        export_icon = cls.get_icon("Export", size=15)
        max_icon = cls.get_icon("Maximize", size=14)
        media_export_js = cls.get_media_export_js(lang=norm_lang)

        def _esc(val: str) -> str:
            return (
                val.replace("&", "&amp;")
                .replace("<", "&lt;")
                .replace(">", "&gt;")
                .replace('"', "&quot;")
            )

        lbl_direct_link = _esc(t("echo.lib.ui.direct_link", norm_lang))
        title_fit = _esc(t("echo.lib.ui.toggle_fit_title", norm_lang))
        title_fs = _esc(t("echo.lib.ui.fullscreen_title", norm_lang))
        lbl_fs = _esc(t("echo.lib.ui.fullscreen", norm_lang))
        title_copy = _esc(t("echo.lib.ui.copy_image_title", norm_lang))
        lbl_copy = _esc(t("echo.lib.ui.copy", norm_lang))
        title_export = _esc(t("echo.lib.ui.export_image_title", norm_lang))
        lbl_export = _esc(t("echo.lib.ui.export", norm_lang))
        lbl_remote_err = _esc(t("echo.lib.ui.remote_image_error", norm_lang))
        lbl_open_tab = _esc(t("echo.lib.ui.open_in_new_tab", norm_lang))
        err_blob_j = orjson.dumps(
            t("echo.lib.ui.asset_blob_missing", norm_lang)
        ).decode("utf-8")
        err_load_j = orjson.dumps(
            t("echo.lib.ui.asset_load_error", norm_lang)
        ).decode("utf-8")
        err_timeout_j = orjson.dumps(
            t("echo.lib.ui.asset_timeout", norm_lang)
        ).decode("utf-8")
        lbl_fit_j = orjson.dumps(
            t("echo.lib.ui.fit_label", norm_lang)
        ).decode("utf-8")
        lbl_attempt_j = orjson.dumps(
            t("echo.lib.ui.attempt_prefix", norm_lang) + " "
        ).decode("utf-8")

        fallback_badge = (
            '<span id="echo-iv-badge-mode" style="font-size:10px; padding:2px 7px; border-radius:999px; '
            'background:rgba(245,158,11,0.15); color:#f59e0b; border:1px solid rgba(245,158,11,0.3); '
            f'white-space:nowrap;">{lbl_direct_link}</span>'
            if is_remote_fallback
            else ""
        )
        has_gallery = bool(gallery and len(gallery) > 1)
        gallery_bar_html = (
            '<div id="echo-iv-gallery-bar" style="display:flex; align-items:center; gap:6px; padding:6px 12px; '
            'border-bottom:1px solid var(--echo-hud-border); background:var(--echo-bg); flex-wrap:wrap;"></div>'
            if has_gallery
            else ""
        )

        content = f"""
    <style>
      #echo-iv-img {{
        display: block;
        width: 100%;
        max-width: 100%;
        height: auto;
        object-fit: contain;
        border-radius: 4px;
        box-shadow: 0 4px 20px rgba(0, 0, 0, 0.18);
        transform-origin: center center;
        user-select: none;
        -webkit-user-drag: none;
      }}
    </style>
    <div id="echo-iv-root">
      <div id="hud-bar">
        <div class="echo-iv-title-group">
          <span style="font-size:15px;">🖼️</span>
          <span class="echo-iv-title" title="{safe_title}">{safe_title}</span>
          <span id="echo-iv-dims" class="echo-iv-dims" style="display:none;"></span>
          {fallback_badge}
        </div>
        <div class="echo-iv-actions">
          <button id="echo-iv-btn-fit" class="echo-iv-btn" title="{title_fit}">
            {max_icon} <span id="echo-iv-fit-label">1:1</span>
          </button>
          <button id="echo-iv-btn-fs" class="echo-iv-btn" title="{title_fs}">
            {max_icon} <span>{lbl_fs}</span>
          </button>
          <button id="echo-iv-btn-copy" class="echo-iv-btn" title="{title_copy}">
            {copy_icon} <span>{lbl_copy}</span>
          </button>
          <button id="echo-iv-btn-export" class="echo-iv-btn" title="{title_export}">
            {export_icon} <span>{lbl_export}</span>
          </button>
        </div>
      </div>
      {gallery_bar_html}
      <div id="canvas-area">
        <img id="echo-iv-img" alt="{safe_title}" />
        <div id="echo-iv-error" style="display:none; flex-direction:column; align-items:center; gap:8px; padding:24px; text-align:center; color:var(--echo-hud-text);">
          <span style="font-size:24px;">⚠️</span>
          <span style="font-size:13px; font-weight:600; color:var(--echo-text);">{lbl_remote_err}</span>
          <a id="echo-iv-ext-link" target="_blank" rel="noopener noreferrer" style="font-size:12px; color:var(--echo-accent); text-decoration:underline;">{lbl_open_tab}</a>
        </div>
      </div>
    </div>
    <script>
      (function() {{
        {media_export_js}
        let IMG_SRC = {img_url_j};
        let FILENAME = {fname_j};
        const GALLERY = {gallery_j};
        const img = document.getElementById('echo-iv-img');
        const area = document.getElementById('canvas-area');
        const dimsEl = document.getElementById('echo-iv-dims');
        const errEl = document.getElementById('echo-iv-error');
        const extLink = document.getElementById('echo-iv-ext-link');
        const btnFit = document.getElementById('echo-iv-btn-fit');
        const fitLabel = document.getElementById('echo-iv-fit-label');
        const btnCopy = document.getElementById('echo-iv-btn-copy');
        const btnExport = document.getElementById('echo-iv-btn-export');
        const galleryBar = document.getElementById('echo-iv-gallery-bar');

        const _echoAssetUrlCache = new Map();
        const _echoAssetPending = new Map();
        let _echoAssetSeq = 0;
        let _loadSeq = 0;

        window.addEventListener('message', function(ev) {{
          const data = ev && ev.data;
          if (!data || typeof data !== 'object' || !data.reqId) return;
          const entry = _echoAssetPending.get(data.reqId);
          if (!entry) return;
          if (data.type === 'echo:asset-blob') {{
            clearTimeout(entry.timer);
            _echoAssetPending.delete(data.reqId);
            if (data.blob) {{
              try {{
                const blobUrl = URL.createObjectURL(data.blob);
                _echoAssetUrlCache.set(entry.rawSrc, blobUrl);
                entry.resolve(blobUrl);
              }} catch (err) {{
                entry.reject(err);
              }}
            }} else {{
              entry.reject(new Error({err_blob_j}));
            }}
          }} else if (data.type === 'echo:asset-error') {{
            clearTimeout(entry.timer);
            _echoAssetPending.delete(data.reqId);
            entry.reject(new Error(data.error || {err_load_j}));
          }}
        }});

        window.addEventListener('pagehide', function() {{
          _echoAssetUrlCache.forEach(function(url) {{
            try {{ URL.revokeObjectURL(url); }} catch (e) {{}}
          }});
          _echoAssetUrlCache.clear();
        }});

        function resolveEchoAssetUrl(rawSrc) {{
          if (!rawSrc || !rawSrc.startsWith('echo-asset://')) {{
            return Promise.resolve(rawSrc);
          }}
          if (_echoAssetUrlCache.has(rawSrc)) {{
            return Promise.resolve(_echoAssetUrlCache.get(rawSrc));
          }}
          return new Promise(function(resolve, reject) {{
            const reqId = 'ea_' + (++_echoAssetSeq) + '_' + Date.now();
            const timer = setTimeout(function() {{
              _echoAssetPending.delete(reqId);
              reject(new Error({err_timeout_j}));
            }}, 15000);
            _echoAssetPending.set(reqId, {{ resolve: resolve, reject: reject, timer: timer, rawSrc: rawSrc }});
            try {{
              window.parent.postMessage({{ type: 'echo:fetch-asset', reqId: reqId, asset: rawSrc.slice(13) }}, '*');
            }} catch (err) {{
              clearTimeout(timer);
              _echoAssetPending.delete(reqId);
              reject(err);
            }}
          }});
        }}

        function applyImageSource(rawSrc) {{
          const seq = ++_loadSeq;
          img.style.display = 'block';
          errEl.style.display = 'none';
          resolveEchoAssetUrl(rawSrc).then(function(resolved) {{
            if (seq !== _loadSeq) return;
            img.src = resolved;
          }}).catch(function() {{
            if (seq !== _loadSeq) return;
            if (typeof img.onerror === 'function') img.onerror();
          }});
        }}

        let fitMode = true;
        let zoom = 1.0;
        let panX = 0, panY = 0;
        let isDragging = false, startX = 0, startY = 0;
        let isTouchDragging = false, touchStartX = 0, touchStartY = 0;
        let isPinching = false, pinchStartDist = 0, pinchStartZoom = 1.0;
        let pinchCenterStart = {{ x: 0, y: 0 }}, pinchPanStart = {{ x: 0, y: 0 }};
        let lastTapTime = 0, tapStartPos = {{ x: 0, y: 0 }};

        function updateLayout() {{
          const isFullscreen = document.documentElement.classList.contains('echo-is-fullscreen');
          const natW = img.naturalWidth || 0;
          const natH = img.naturalHeight || 0;
          if (!natW || !natH) return;

          const areaW = Math.max(100, (area.clientWidth || document.body.clientWidth || 640) - 16);

          if (fitMode) {{
            area.style.touchAction = '';
            img.style.touchAction = '';
            zoom = 1.0;
            panX = 0;
            panY = 0;
            area.style.cursor = 'zoom-in';

            if (isFullscreen) {{
              disableAutoResize = true;
              const hudH = (document.getElementById('hud-bar') ? document.getElementById('hud-bar').offsetHeight : 46) + (galleryBar ? galleryBar.offsetHeight : 0);
              const availH = Math.max(120, (window.innerHeight || 800) - hudH);
              area.style.height = availH + 'px';
              img.style.width = '100%';
              img.style.height = '100%';
              img.style.maxWidth = '100%';
              img.style.maxHeight = '100%';
              img.style.objectFit = 'contain';
              img.style.transform = 'none';
              fitLabel.textContent = '1:1';
            }} else {{
              disableAutoResize = false;
              img.style.width = '100%';
              img.style.maxWidth = '100%';
              img.style.height = 'auto';
              img.style.maxHeight = 'none';
              img.style.objectFit = 'contain';
              img.style.transform = 'none';
              fitLabel.textContent = '1:1';

              const scaledH = Math.round(areaW * (natH / natW));
              const targetH = Math.max(60, scaledH + 16);
              const prevH = area.style.height;
              area.style.height = targetH + 'px';

              if (prevH !== area.style.height && typeof reportHeight === 'function') {{
                setTimeout(reportHeight, 30);
              }}
            }}
          }} else {{
            area.style.touchAction = 'none';
            img.style.touchAction = 'none';
            disableAutoResize = true;
            area.style.cursor = isDragging ? 'grabbing' : 'grab';
            if (isFullscreen) {{
              const hudH = (document.getElementById('hud-bar') ? document.getElementById('hud-bar').offsetHeight : 46) + (galleryBar ? galleryBar.offsetHeight : 0);
              area.style.height = Math.max(120, (window.innerHeight || 800) - hudH) + 'px';
            }}
            img.style.width = natW + 'px';
            img.style.maxWidth = 'none';
            img.style.height = natH + 'px';
            img.style.maxHeight = 'none';
            img.style.transform = `translate(${{panX}}px, ${{panY}}px) scale(${{zoom}})`;
            fitLabel.textContent = {lbl_fit_j};
          }}
        }}

        img.onload = function() {{
          const natW = img.naturalWidth || 0;
          const natH = img.naturalHeight || 0;
          if (natW && natH) {{
            dimsEl.textContent = natW + ' × ' + natH + ' px';
            dimsEl.style.display = 'inline-block';
          }}
          updateLayout();
        }};

        img.onerror = function() {{
          img.style.display = 'none';
          errEl.style.display = 'flex';
          if (extLink && (IMG_SRC.startsWith('http://') || IMG_SRC.startsWith('https://'))) {{
            extLink.href = IMG_SRC;
          }} else if (extLink) {{
            extLink.style.display = 'none';
          }}
          area.style.height = '180px';
          if (typeof reportHeight === 'function') setTimeout(reportHeight, 30);
        }};

        function toggleFitMode() {{
          fitMode = !fitMode;
          if (!fitMode) {{
            zoom = 1.0;
            panX = 0;
            panY = 0;
          }}
          updateLayout();
        }}

        btnFit.onclick = toggleFitMode;
        img.ondblclick = toggleFitMode;

        area.addEventListener('wheel', function(e) {{
          if (!e.ctrlKey && fitMode) return;
          e.preventDefault();
          const natW = img.naturalWidth || 0;
          const natH = img.naturalHeight || 0;
          if (fitMode && natW && natH) {{
            const areaW = Math.max(100, (area.clientWidth || document.body.clientWidth || 640) - 16);
            zoom = areaW / natW;
            panX = 0;
            panY = 0;
            fitMode = false;
          }}
          const factor = e.deltaY < 0 ? 1.12 : 0.89;
          zoom = Math.max(0.1, Math.min(10.0, zoom * factor));
          updateLayout();
        }}, {{ passive: false }});

        area.addEventListener('mousedown', function(e) {{
          if (fitMode || e.button !== 0) return;
          e.preventDefault();
          isDragging = true;
          startX = e.clientX - panX;
          startY = e.clientY - panY;
          area.style.cursor = 'grabbing';
        }});

        window.addEventListener('mousemove', function(e) {{
          if (!isDragging) return;
          panX = e.clientX - startX;
          panY = e.clientY - startY;
          img.style.transform = `translate(${{panX}}px, ${{panY}}px) scale(${{zoom}})`;
        }});

        window.addEventListener('mouseup', function() {{
          if (isDragging) {{
            isDragging = false;
            if (!fitMode) area.style.cursor = 'grab';
          }}
        }});

        function getTouchDist(t1, t2) {{
          return Math.hypot(t1.clientX - t2.clientX, t1.clientY - t2.clientY);
        }}

        function getTouchCenter(t1, t2) {{
          return {{
            x: (t1.clientX + t2.clientX) / 2,
            y: (t1.clientY + t2.clientY) / 2
          }};
        }}

        area.addEventListener('touchstart', function(e) {{
          if (fitMode) {{
            if (e.touches.length === 1) {{
              const now = Date.now();
              const t = e.touches[0];
              const dist = Math.hypot(t.clientX - tapStartPos.x, t.clientY - tapStartPos.y);
              if (now - lastTapTime < 300 && dist < 12) {{
                e.preventDefault();
                toggleFitMode();
                lastTapTime = 0;
                return;
              }}
              lastTapTime = now;
              tapStartPos = {{ x: t.clientX, y: t.clientY }};
            }}
            return;
          }}
          e.preventDefault();
          if (e.touches.length === 1) {{
            isTouchDragging = true;
            isPinching = false;
            touchStartX = e.touches[0].clientX - panX;
            touchStartY = e.touches[0].clientY - panY;
            const now = Date.now();
            const t = e.touches[0];
            const dist = Math.hypot(t.clientX - tapStartPos.x, t.clientY - tapStartPos.y);
            if (now - lastTapTime < 300 && dist < 12) {{
              toggleFitMode();
              lastTapTime = 0;
              return;
            }}
            lastTapTime = now;
            tapStartPos = {{ x: t.clientX, y: t.clientY }};
          }} else if (e.touches.length >= 2) {{
            isTouchDragging = false;
            isPinching = true;
            pinchStartDist = getTouchDist(e.touches[0], e.touches[1]);
            pinchStartZoom = zoom;
            pinchPanStart = {{ x: panX, y: panY }};
            pinchCenterStart = getTouchCenter(e.touches[0], e.touches[1]);
          }}
        }}, {{ passive: false }});

        window.addEventListener('touchmove', function(e) {{
          if (fitMode || (!isTouchDragging && !isPinching)) return;
          e.preventDefault();
          if (e.touches.length === 1 && isTouchDragging) {{
            panX = e.touches[0].clientX - touchStartX;
            panY = e.touches[0].clientY - touchStartY;
            img.style.transform = `translate(${{panX}}px, ${{panY}}px) scale(${{zoom}})`;
          }} else if (e.touches.length >= 2 && isPinching && pinchStartDist > 0) {{
            const curDist = getTouchDist(e.touches[0], e.touches[1]);
            const factor = curDist / pinchStartDist;
            const newZoom = Math.max(0.1, Math.min(10.0, pinchStartZoom * factor));
            const curCenter = getTouchCenter(e.touches[0], e.touches[1]);
            const rect = area.getBoundingClientRect();
            const ax = rect.left + rect.width / 2;
            const ay = rect.top + rect.height / 2;
            panX = curCenter.x - ax - (newZoom / pinchStartZoom) * (pinchCenterStart.x - ax - pinchPanStart.x);
            panY = curCenter.y - ay - (newZoom / pinchStartZoom) * (pinchCenterStart.y - ay - pinchPanStart.y);
            zoom = newZoom;
            img.style.transform = `translate(${{panX}}px, ${{panY}}px) scale(${{zoom}})`;
          }}
        }}, {{ passive: false }});

        function onTouchEnd(e) {{
          if (fitMode) return;
          if (e.touches.length === 1) {{
            isPinching = false;
            isTouchDragging = true;
            touchStartX = e.touches[0].clientX - panX;
            touchStartY = e.touches[0].clientY - panY;
          }} else if (e.touches.length === 0) {{
            isPinching = false;
            isTouchDragging = false;
            pinchStartDist = 0;
          }}
        }}
        window.addEventListener('touchend', onTouchEnd, {{ passive: false }});
        window.addEventListener('touchcancel', onTouchEnd, {{ passive: false }});

        btnCopy.onclick = function(e) {{
          e.stopPropagation();
          if (window.echoExportImage) {{
            window.echoExportImage({{ imgEl: img, mode: 'copy', btnEl: btnCopy, filename: FILENAME }});
          }}
        }};

        btnExport.onclick = function(e) {{
          e.stopPropagation();
          if (window.echoExportImage) {{
            window.echoExportImage({{ imgEl: img, mode: 'save', btnEl: btnExport, filename: FILENAME }});
          }}
        }};

        let lastW = area.clientWidth || 0;
        if (window.ResizeObserver) {{
          new ResizeObserver(function(entries) {{
            const w = entries[0] && entries[0].contentRect ? Math.round(entries[0].contentRect.width) : 0;
            if (w > 0 && Math.abs(w - lastW) > 4) {{
              lastW = w;
              if (fitMode) updateLayout();
            }}
          }}).observe(area);
        }}

        if (galleryBar && Array.isArray(GALLERY) && GALLERY.length > 1) {{
          let activeIdx = GALLERY.findIndex(function(g) {{ return g && g.best; }});
          if (activeIdx < 0) activeIdx = GALLERY.length - 1;
          function selectGalleryItem(idx) {{
            const item = GALLERY[idx];
            if (!item) return;
            activeIdx = idx;
            IMG_SRC = item.img_url || item.data_uri || IMG_SRC;
            FILENAME = item.filename || FILENAME;
            applyImageSource(IMG_SRC);
            const tabs = galleryBar.querySelectorAll('.echo-iv-tab-btn');
            for (let i = 0; i < tabs.length; i++) {{
              tabs[i].classList.toggle('is-active', i === idx);
            }}
          }}
          for (let i = 0; i < GALLERY.length; i++) {{
            const gItem = GALLERY[i];
            const tabBtn = document.createElement('button');
            tabBtn.className = 'echo-iv-btn echo-iv-tab-btn' + (i === activeIdx ? ' is-active' : '');
            const badge = gItem.best ? ' ★' : '';
            tabBtn.textContent = (gItem.label || ({lbl_attempt_j} + (i + 1))) + badge;
            if (gItem.analysis) tabBtn.title = gItem.analysis;
            tabBtn.onclick = (function(index) {{
              return function(e) {{
                e.stopPropagation();
                selectGalleryItem(index);
              }};
            }})(i);
            galleryBar.appendChild(tabBtn);
          }}
          selectGalleryItem(activeIdx);
        }} else {{
          applyImageSource(IMG_SRC);
        }}

        window.addEventListener('resize', updateLayout);
      }})();
    </script>
    """
        html = cls._get_boilerplate(content, resolved_title, lang=norm_lang)
        return HTMLResponse(
            content=html, headers={"Content-Disposition": "inline"}
        )

    @classmethod
    def map_viewer(
            cls,
            query: str,
            title: Optional[str] = None,
            lang: Optional[str] = None,
            external_url: Optional[str] = None,
            places: Optional[List[Dict[str, str]]] = None,
            latitude: Optional[float] = None,
            longitude: Optional[float] = None,
            origin: Optional[str] = None,
            destination: Optional[str] = None,
            travel_mode: Optional[str] = None,
            waypoints: Optional[List[str]] = None) -> HTMLResponse:
        """Affiche une carte Google Maps interactive (lieu ou itinéraire) via l'embed natif."""
        norm_lang = normalize_lang(lang)
        resolved_title = title or t("echo.lib.ui.map_title", norm_lang)

        def _esc(val: str) -> str:
            return (
                val.replace("&", "&amp;")
                .replace("<", "&lt;")
                .replace(">", "&gt;")
                .replace('"', "&quot;")
            )

        safe_title = _esc(resolved_title)
        explorer_label = _esc(t("echo.lib.ui.maps_explorer", norm_lang))
        title_open_ext = _esc(t("echo.lib.ui.open_in_new_tab", norm_lang))
        ext_icon = cls.get_icon("ExternalLink", size=14)
        clean_origin = (origin or "").strip()
        clean_dest = (destination or "").strip()
        if clean_origin and clean_dest:
            mode_key = (travel_mode or "driving").strip().lower()
            dirflg_map = {
                "driving": "d",
                "walking": "w",
                "bicycling": "b",
                "transit": "r",
            }
            dirflg = dirflg_map.get(mode_key, "d")
            safe_origin = quote(clean_origin)
            safe_dest = quote(clean_dest)
            # Google Maps Embed ignore/rejette les étapes intermédiaires en mode transit (dirflg=r)
            clean_wps = (
                [str(w).strip() for w in (waypoints or []) if str(w).strip()][:10]
                if mode_key != "transit"
                else []
            )
            if clean_wps:
                daddr_expr = "+to:".join(quote(p) for p in [*clean_wps, clean_dest])
                # Limite officielle Google Maps URLs api=1 desktop : 9 étapes max
                wp_param = "|".join(quote(p) for p in clean_wps[:9])
                embed_url = (
                    f"https://maps.google.com/maps?saddr={safe_origin}"
                    f"&daddr={daddr_expr}&dirflg={dirflg}&hl={norm_lang}&output=embed"
                )
                resolved_ext_url = (
                    (external_url or "").strip()
                    or f"https://www.google.com/maps/dir/?api=1&origin={safe_origin}&destination={safe_dest}&waypoints={wp_param}&travelmode={mode_key}"
                )
            else:
                embed_url = (
                    f"https://maps.google.com/maps?saddr={safe_origin}"
                    f"&daddr={safe_dest}&dirflg={dirflg}&hl={norm_lang}&output=embed"
                )
                resolved_ext_url = (
                    (external_url or "").strip()
                    or f"https://www.google.com/maps/dir/?api=1&origin={safe_origin}&destination={safe_dest}&travelmode={mode_key}"
                )
        else:
            raw_query = (query or "").strip()
            if not raw_query and latitude is not None and longitude is not None:
                raw_query = f"{float(latitude):.6f},{float(longitude):.6f}"
            safe_query = quote(raw_query)
            embed_url = f"https://www.google.com/maps?q={safe_query}&hl={norm_lang}&output=embed"
            resolved_ext_url = (
                (external_url or "").strip()
                or f"https://www.google.com/maps/search/?api=1&query={safe_query}"
            )
        resolved_ext_url_j = orjson.dumps(resolved_ext_url).decode("utf-8")

        places_html = ""
        if places and isinstance(places, list):
            chips = []
            for p in places[:8]:
                if not isinstance(p, dict):
                    continue
                p_title = _esc(str(p.get("title") or "").strip())
                p_uri = _esc(str(p.get("uri") or "").strip())
                if p_title and p_uri:
                    chips.append(
                        f'<button type="button" class="echo-iv-btn echo-map-place-chip" '
                        f'data-ext-url="{p_uri}" title="{title_open_ext}">'
                        f'<span>📍 {p_title} ↗</span></button>'
                    )
            if chips:
                places_html = (
                    '<div class="echo-map-places" style="display:flex; flex-wrap:wrap; gap:6px; '
                    'padding:8px 12px; background:#f8fafc; border-bottom:1px solid #e2e8f0;">'
                    + "".join(chips)
                    + "</div>"
                )

        content = f"""
    <div id="echo-iv-root">
      <div id="hud-bar">
        <div class="echo-iv-title-group">
          <span style="font-size:15px;">🗺️</span>
          <span style="font-weight:bold;">{explorer_label}</span>
          <span class="echo-iv-title" title="{safe_title}">{safe_title}</span>
        </div>
        <div class="echo-iv-actions">
          <button type="button" id="echo-map-btn-ext" class="echo-iv-btn" data-ext-url="{_esc(resolved_ext_url)}" title="{title_open_ext}">
            {ext_icon} <span>Google Maps</span>
          </button>
        </div>
      </div>
      {places_html}
      <div style="width: 100%; height: 540px; background: white;">
        <iframe width="100%" height="100%" frameborder="0" style="border:0;"
          src="{embed_url}" allowfullscreen>
        </iframe>
      </div>
    </div>
    <script>
      (function() {{
        const openExternal = (url) => {{
          if (!url) return;
          if (window.parent && window.parent !== window) {{
            window.parent.postMessage({{ type: 'echo:open-external-url', url: url }}, '*');
          }} else {{
            window.open(url, '_blank', 'noopener,noreferrer');
          }}
        }};
        const btnExt = document.getElementById('echo-map-btn-ext');
        if (btnExt) {{
          btnExt.onclick = function(e) {{
            e.stopPropagation();
            openExternal(btnExt.getAttribute('data-ext-url') || {resolved_ext_url_j});
          }};
        }}
        document.querySelectorAll('[data-ext-url]').forEach((el) => {{
          if (el === btnExt) return;
          el.addEventListener('click', function(e) {{
            e.stopPropagation();
            openExternal(el.getAttribute('data-ext-url'));
          }});
        }});
      }})();
    </script>
    """
        html = cls._get_boilerplate(content, resolved_title, lang=norm_lang)
        return HTMLResponse(
            content=html, headers={
                "Content-Disposition": "inline"})

    @classmethod
    def build_rich_view_html(
            cls,
            moteur: str,
            payload: str,
            title: Optional[str] = None,
            cdn_timeout_ms: int = 30000,
            lang: Optional[str] = None,
            external_url: Optional[str] = None,
            external_label: Optional[str] = None) -> str:
        """Construit le document HTML autonome pour un moteur de visualisation riche."""
        norm_lang = normalize_lang(lang)
        cfg = VisualEngine.get_config(
            moteur, payload, cdn_timeout_ms=cdn_timeout_ms)

        resolved_title = title or t("echo.lib.ui.rich_view_title", norm_lang)
        safe_title = (
            resolved_title
            .replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
            .replace('"', "&quot;")
        )
        safe_moteur = (moteur or "mermaid").upper()
        copy_icon = cls.get_icon("Copy", size=15)
        export_icon = cls.get_icon("Export", size=15)
        codex_icon = cls.get_icon("Codex", size=15)
        check_icon = cls.get_icon("Check", size=15)
        max_icon = cls.get_icon("Maximize", size=14)
        lock_icon = cls.get_icon("Lock", size=14)
        unlock_icon = cls.get_icon("Unlock", size=14)
        media_export_js = cls.get_media_export_js(lang=norm_lang)
        moteur_j = orjson.dumps(moteur or "visual").decode("utf-8")
        lock_icon_j = orjson.dumps(lock_icon).decode("utf-8")
        unlock_icon_j = orjson.dumps(unlock_icon).decode("utf-8")
        codex_icon_j = orjson.dumps(codex_icon).decode("utf-8")
        check_icon_j = orjson.dumps(check_icon).decode("utf-8")

        def _esc(val: str) -> str:
            return (
                val.replace("&", "&amp;")
                .replace("<", "&lt;")
                .replace(">", "&gt;")
                .replace('"', "&quot;")
            )

        title_toggle_lock = _esc(t("echo.lib.ui.toggle_interaction_title", norm_lang))
        lbl_locked = _esc(t("echo.lib.ui.locked", norm_lang))
        title_fit = _esc(t("echo.lib.ui.toggle_fit_title", norm_lang))
        title_fs = _esc(t("echo.lib.ui.fullscreen_title", norm_lang))
        lbl_fs = _esc(t("echo.lib.ui.fullscreen", norm_lang))
        title_copy_view = _esc(t("echo.lib.ui.copy_view_title", norm_lang))
        lbl_copy = _esc(t("echo.lib.ui.copy", norm_lang))
        title_export_view = _esc(t("echo.lib.ui.export_view_title", norm_lang))
        lbl_export = _esc(t("echo.lib.ui.export", norm_lang))
        lbl_codex = _esc(t("echo.lib.ui.send_to_codex", norm_lang))
        title_codex = _esc(t("echo.lib.ui.send_to_codex_title", norm_lang))
        lbl_codex_j = orjson.dumps(t("echo.lib.ui.send_to_codex", norm_lang)).decode("utf-8")
        lbl_codex_sent_j = orjson.dumps(t("echo.lib.ui.sent_to_codex", norm_lang)).decode("utf-8")
        title_locked_shield = _esc(t("echo.lib.ui.interaction_locked_title", norm_lang))
        lbl_interactive_j = orjson.dumps(
            t("echo.lib.ui.interactive", norm_lang)
        ).decode("utf-8")
        lbl_locked_j = orjson.dumps(
            t("echo.lib.ui.locked", norm_lang)
        ).decode("utf-8")
        title_active_j = orjson.dumps(
            t("echo.lib.ui.interaction_active_title", norm_lang)
        ).decode("utf-8")
        title_locked_j = orjson.dumps(
            t("echo.lib.ui.interaction_locked_title", norm_lang)
        ).decode("utf-8")
        lbl_fit_j = orjson.dumps(
            t("echo.lib.ui.fit_label", norm_lang)
        ).decode("utf-8")

        clean_ext_url = (external_url or "").strip()
        if clean_ext_url:
            ext_icon = cls.get_icon("ExternalLink", size=14)
            title_open_ext = _esc(t("echo.lib.ui.open_in_new_tab", norm_lang))
            lbl_ext = _esc((external_label or "").strip() or "Google Maps")
            ext_btn_html = (
                f'<button id="echo-iv-btn-ext" class="echo-iv-btn" title="{title_open_ext}">'
                f'{ext_icon} <span>{lbl_ext}</span></button>'
            )
            ext_url_j = orjson.dumps(clean_ext_url).decode("utf-8")
        else:
            ext_btn_html = ""
            ext_url_j = '""'

        if "asset_keys" in cfg and cfg.get("asset_keys") is not None:
            asset_keys = list(cfg.get("asset_keys") or [])
            if "html_to_image" not in asset_keys:
                asset_keys.append("html_to_image")
            styles_html, scripts_html = render_asset_tags(asset_keys)
        else:
            styles_list = [s for s in cfg.get("scripts", []) if s.endswith('.css')]
            scripts_list = [s for s in cfg.get("scripts", []) if not s.endswith('.css')]
            _, html_to_image_tag = render_asset_tags(["html_to_image"])
            styles_html = "\n".join(
                [f'<link rel="stylesheet" href="{s}">' for s in styles_list]
            )
            scripts_html = "\n".join(
                [f'<script src="{s}"></script>' for s in scripts_list]
                + ([html_to_image_tag] if html_to_image_tag else [])
            )

        content = f"""
    <style>
      #visual-target {{ display: block; width: 100%; min-height: 400px; }}
      {cfg.get('style', '')}
    </style>
    {styles_html}
    <script>
      (function() {{
        try {{
          const origGetContext = HTMLCanvasElement.prototype.getContext;
          HTMLCanvasElement.prototype.getContext = function(type, attribs) {{
            if (type === 'webgl' || type === 'webgl2' || type === 'experimental-webgl') {{
              attribs = Object.assign({{}}, attribs, {{ preserveDrawingBuffer: true }});
            }}
            return origGetContext.call(this, type, attribs);
          }};
        }} catch(e) {{}}
      }})();
    </script>
    {scripts_html}

    <div id="echo-iv-root">
      <div id="hud-bar">
        <div class="echo-iv-title-group">
          <span style="font-size:15px;">📊</span>
          <span class="echo-iv-title" title="{safe_title}">{safe_title}</span>
          <span class="echo-iv-dims">{safe_moteur}</span>
        </div>
        <div class="echo-iv-actions">
          <button id="echo-rv-btn-lock" class="echo-iv-btn" title="{title_toggle_lock}">
            {lock_icon} <span id="echo-rv-lock-label">{lbl_locked}</span>
          </button>
          <button id="echo-iv-btn-fit" class="echo-iv-btn" title="{title_fit}">
            {max_icon} <span id="echo-iv-fit-label">1:1</span>
          </button>
          <button id="echo-iv-btn-fs" class="echo-iv-btn" title="{title_fs}">
            {max_icon} <span>{lbl_fs}</span>
          </button>
          <button id="echo-iv-btn-copy" class="echo-iv-btn" title="{title_copy_view}">
            {copy_icon} <span>{lbl_copy}</span>
          </button>
          <button id="echo-iv-btn-export" class="echo-iv-btn" title="{title_export_view}">
            {export_icon} <span>{lbl_export}</span>
          </button>
          <button id="echo-iv-btn-codex" class="echo-iv-btn" title="{title_codex}">
            {codex_icon} <span id="echo-iv-codex-label">{lbl_codex}</span>
          </button>
          {ext_btn_html}
        </div>
      </div>
      <div id="canvas-area" style="padding:0; display:block; position:relative;">
        <div id="echo-rv-lock-shield" title="{title_locked_shield}"></div>
        <div id="visual-stage" style="width:100%; height:100%; pointer-events:none; transform-origin:0 0;">
          {cfg.get('container', '<div id="visual-target"></div>')}
        </div>
      </div>
    </div>

    <script>
      (function() {{
        const recordErr = (msg) => {{
          if (!document.body) return;
          const prev = document.body.getAttribute('data-echo-visual-error') || '';
          const clean = String(msg || '').trim();
          if (clean && !prev.includes(clean)) {{
            document.body.setAttribute('data-echo-visual-error', (prev ? prev + ' | ' : '') + clean);
          }}
        }};
        const origErr = console.error;
        console.error = function(...args) {{
          recordErr(args.map(a => (a && a.message) ? a.message : String(a)).join(' '));
          origErr.apply(console, args);
        }};
        window.addEventListener('error', (e) => recordErr(e.message || e.error));
        window.addEventListener('unhandledrejection', (e) => recordErr(e.reason));
        window.addEventListener('securitypolicyviolation', (e) => recordErr('CSP blocked: ' + (e.violatedDirective || '') + ' ' + (e.blockedURI || '')));
      }})();

      {media_export_js}

      (function() {{
        const area = document.getElementById('canvas-area');
        const shield = document.getElementById('echo-rv-lock-shield');
        const stage = document.getElementById('visual-stage');
        const btnLock = document.getElementById('echo-rv-btn-lock');
        const btnFit = document.getElementById('echo-iv-btn-fit');
        const fitLabel = document.getElementById('echo-iv-fit-label');
        const btnCopy = document.getElementById('echo-iv-btn-copy');
        const btnExport = document.getElementById('echo-iv-btn-export');
        const btnCodex = document.getElementById('echo-iv-btn-codex');
        const btnExt = document.getElementById('echo-iv-btn-ext');
        const EXT_URL = {ext_url_j};
        const MOTEUR = {moteur_j};
        const lockIcon = {lock_icon_j};
        const unlockIcon = {unlock_icon_j};
        const codexIcon = {codex_icon_j};
        const checkIcon = {check_icon_j};
        const lblCodex = {lbl_codex_j};
        const lblCodexSent = {lbl_codex_sent_j};

        let interactiveMode = false;
        function setInteractiveMode(enabled) {{
          interactiveMode = !!enabled;
          if (!interactiveMode && stage && document.activeElement && stage.contains(document.activeElement)) {{
            try {{
              document.activeElement.blur();
            }} catch(err) {{}}
          }}
          if (shield) shield.style.display = interactiveMode ? 'none' : 'block';
          if (stage) stage.style.pointerEvents = interactiveMode ? 'auto' : 'none';
          if (btnLock) {{
            btnLock.classList.toggle('is-active', interactiveMode);
            btnLock.innerHTML = (interactiveMode ? unlockIcon : lockIcon) +
              ' <span id="echo-rv-lock-label">' + (interactiveMode ? {lbl_interactive_j} : {lbl_locked_j}) + '</span>';
            btnLock.title = interactiveMode
              ? {title_active_j}
              : {title_locked_j};
          }}
        }}

        if (btnLock) {{
          btnLock.onclick = function(e) {{
            e.stopPropagation();
            setInteractiveMode(!interactiveMode);
          }};
        }}

        const blockKeyEvent = function(e) {{
          if (!interactiveMode && e.key !== 'Escape') {{
            e.stopPropagation();
            e.preventDefault();
          }}
        }};
        window.addEventListener('keydown', blockKeyEvent, true);
        window.addEventListener('keyup', blockKeyEvent, true);
        window.addEventListener('keypress', blockKeyEvent, true);

        let isFit11 = false;
        if (btnFit) {{
          btnFit.onclick = function(e) {{
            e.stopPropagation();
            isFit11 = !isFit11;
            btnFit.classList.toggle('is-active', isFit11);
            if (fitLabel) fitLabel.textContent = isFit11 ? {lbl_fit_j} : '1:1';
            if (stage) {{
              if (isFit11) {{
                stage.style.transform = 'scale(1.25)';
                stage.style.transformOrigin = 'top left';
              }} else {{
                stage.style.transform = 'none';
                stage.style.transformOrigin = '0 0';
              }}
            }}
            try {{
              window.dispatchEvent(new Event('resize'));
            }} catch(err) {{}}
          }};
        }}

        function getFallbackCodexPayload() {{
          const payloadEl = document.getElementById('visual-payload');
          const b64 = payloadEl ? (payloadEl.textContent || '').trim() : '';
          if (MOTEUR === 'svg' && b64) {{
            return {{
              dataUrl: 'data:image/svg+xml;base64,' + b64,
              filename: 'schema_svg.svg',
              mimeType: 'image/svg+xml'
            }};
          }}
          if (MOTEUR === 'html' && b64) {{
            return {{
              dataUrl: 'data:text/html;base64,' + b64,
              filename: 'widget_html.html',
              mimeType: 'text/html'
            }};
          }}
          return null;
        }}

        async function captureAreaPngDataUrl() {{
          let bg = '#171717';
          try {{
            const cs = window.getComputedStyle(area);
            if (cs && cs.backgroundColor && cs.backgroundColor !== 'rgba(0, 0, 0, 0)' && cs.backgroundColor !== 'transparent') {{
              bg = cs.backgroundColor;
            }} else if (document.body) {{
              const bcs = window.getComputedStyle(document.body);
              if (bcs && bcs.backgroundColor && bcs.backgroundColor !== 'rgba(0, 0, 0, 0)' && bcs.backgroundColor !== 'transparent') {{
                bg = bcs.backgroundColor;
              }}
            }}
          }} catch(e) {{}}

          return await window.htmlToImage.toPng(area, {{
            pixelRatio: Math.min(window.devicePixelRatio || 1, 2),
            skipFonts: true,
            backgroundColor: bg
          }});
        }}

        async function exportCurrentView(mode, btnEl) {{
          if (mode === 'codex') {{
            const codexSuccessHtml = checkIcon + ' <span id="echo-iv-codex-label">' + lblCodexSent + '</span>';
            const codexOrigHtml = codexIcon + ' <span id="echo-iv-codex-label">' + lblCodex + '</span>';
            if (btnEl) btnEl.disabled = true;
            try {{
              if (!window.htmlToImage || !window.htmlToImage.toPng || !area) {{
                throw new Error('html-to-image unavailable');
              }}
              const dataUrl = await captureAreaPngDataUrl();
              if (!dataUrl) {{
                throw new Error('Empty PNG dataUrl');
              }}
              if (window.echoSendToCodex) {{
                window.echoSendToCodex({{
                  dataUrl: dataUrl,
                  filename: 'schema_' + String(MOTEUR || 'visual').toLowerCase() + '.png',
                  mimeType: 'image/png',
                  btnEl: btnEl,
                  onSuccessHtml: codexSuccessHtml,
                  origHtml: codexOrigHtml
                }});
              }} else if (btnEl) {{
                btnEl.disabled = false;
              }}
            }} catch(err) {{
              console.error('Erreur exportCurrentView:', err);
              const fb = getFallbackCodexPayload();
              if (fb && window.echoSendToCodex) {{
                window.echoSendToCodex({{
                  dataUrl: fb.dataUrl,
                  filename: fb.filename,
                  mimeType: fb.mimeType,
                  btnEl: btnEl,
                  onSuccessHtml: codexSuccessHtml,
                  origHtml: codexOrigHtml
                }});
              }} else if (window.echoSendToCodex) {{
                window.echoSendToCodex({{
                  error: (err && err.message) ? err.message : 'html-to-image unavailable',
                  btnEl: btnEl
                }});
              }} else if (btnEl) {{
                btnEl.disabled = false;
              }}
            }}
            return;
          }}

          if (!window.htmlToImage || !window.htmlToImage.toPng || !area) return;
          try {{
            const dataUrl = await captureAreaPngDataUrl();
            const tmpImg = new Image();
            tmpImg.onload = function() {{
              if (window.echoExportImage) {{
                window.echoExportImage({{
                  imgEl: tmpImg,
                  mode: mode,
                  btnEl: btnEl,
                  filename: 'ECHO_' + (MOTEUR || 'VISUAL').toUpperCase() + '_' + Date.now() + '.png'
                }});
              }}
            }};
            tmpImg.src = dataUrl;
          }} catch(err) {{
            console.error('Erreur exportCurrentView:', err);
          }}
        }}

        if (btnCopy) {{
          btnCopy.onclick = function(e) {{
            e.stopPropagation();
            exportCurrentView('copy', btnCopy);
          }};
        }}
        if (btnExport) {{
          btnExport.onclick = function(e) {{
            e.stopPropagation();
            exportCurrentView('save', btnExport);
          }};
        }}
        if (btnCodex) {{
          btnCodex.onclick = function(e) {{
            e.stopPropagation();
            exportCurrentView('codex', btnCodex);
          }};
        }}
        if (btnExt && EXT_URL) {{
          btnExt.onclick = function(e) {{
            e.stopPropagation();
            if (window.parent && window.parent !== window) {{
              window.parent.postMessage({{ type: 'echo:open-external-url', url: EXT_URL }}, '*');
            }} else {{
              window.open(EXT_URL, '_blank', 'noopener,noreferrer');
            }}
          }};
        }}
      }})();

      {cfg.get('init', '')}
    </script>
    """
        return cls._get_boilerplate(content, resolved_title, lang=norm_lang, csp=cfg.get("csp"))
