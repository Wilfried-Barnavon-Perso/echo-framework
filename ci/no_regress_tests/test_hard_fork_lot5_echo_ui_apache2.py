# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Hard-Fork Lot 5 — Frontière UI Apache 2.0 & Primitives
author: Wilfried BARNAVON
version: 6.68.22.3
description: Tests anti-régression Lot 5 (passe #9, 14 primitives echo/ui, DIP hostComponents, invariants légaux v6, fermeture transitive package-lock.json).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.68.22.3: Ajout de test_package_lock_transitive_closure_npm10_ci (fermeture transitive et cohérence majeure npm@10).
# 6.68.22.2: Création de la suite Lot 5 (passe #9 SPDX/imports, contrats clean-room echo/ui, DIP +layout.svelte, garde licence v6, regex EchoTooltip durcie).

from __future__ import annotations

import json
import re
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = next(p for p in Path(__file__).resolve().parents if (p / "VERSION").is_file())
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from _test_isolation import ModuleIsolationGuard  # noqa: E402
from ci.audit_kiss_ssot import audit_echo_frontend_apache2_boundary  # noqa: E402

_ISOLATION_GUARD = ModuleIsolationGuard()


def setUpModule() -> None:
    _ISOLATION_GUARD.snapshot()


def tearDownModule() -> None:
    _ISOLATION_GUARD.restore()


WEBUI_ROOT = ROOT / "16-docker-echo-webui"
WEBUI_SRC = WEBUI_ROOT / "src"
ECHO_UI_DIR = WEBUI_SRC / "lib" / "components" / "echo" / "ui"

EXPECTED_PRIMITIVES = (
    "EchoSpinner.svelte",
    "EchoModal.svelte",
    "EchoConfirmDialog.svelte",
    "EchoTooltip.svelte",
    "EchoSwitch.svelte",
    "EchoDropdown.svelte",
    "EchoDropdownMenu.svelte",
    "EchoDropdownSub.svelte",
    "EchoHotkeyHint.svelte",
    "EchoAvatar.svelte",
    "EchoSettingSection.svelte",
    "EchoSettingField.svelte",
    "EchoSettingRow.svelte",
    "EchoIcon.svelte",
)

EXPECTED_ICONS = (
    "copy",
    "speaker",
    "refresh",
    "terminal",
    "chevron-right",
    "settings",
    "x-mark",
    "download",
    "clipboard",
    "edit-pencil",
    "map",
    "trash",
    "hashtag",
)

APACHE_HEADER_TS = "// Copyright (c) 2025-2026 Wilfried BARNAVON\n// SPDX-License-Identifier: Apache-2.0\n"
APACHE_HEADER_SVELTE = (
    "<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 -->\n"
)


class TestHardForkLot5EchoUiApache2(unittest.TestCase):
    def test_pass9_passes_on_real_webui_src(self) -> None:
        errors: list[str] = []
        audited = audit_echo_frontend_apache2_boundary(WEBUI_SRC, errors, base_root=ROOT)
        self.assertEqual(errors, [], f"Violations passe #9 : {errors}")
        self.assertGreaterEqual(audited, 76)

    def test_pass9_negative_cases(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_root = Path(tmp)
            src = tmp_root / "src"
            echo_dir = src / "lib" / "components" / "echo"
            echo_dir.mkdir(parents=True)

            (echo_dir / "NoSpdx.svelte").write_text("<div>missing</div>\n", encoding="utf-8")
            (echo_dir / "BadModal.svelte").write_text(
                APACHE_HEADER_SVELTE
                + "<script lang=\"ts\">\nimport Modal from '$lib/components/common/Modal.svelte';\n</script>\n",
                encoding="utf-8",
            )
            (echo_dir / "BadIcon.svelte").write_text(
                APACHE_HEADER_SVELTE
                + "<script lang=\"ts\">\nimport XMark from '$lib/components/icons/XMark.svelte';\n</script>\n",
                encoding="utf-8",
            )
            (echo_dir / "BadRel.svelte").write_text(
                APACHE_HEADER_SVELTE
                + "<script lang=\"ts\">\nimport DropdownSub from '../common/DropdownSub.svelte';\n</script>\n",
                encoding="utf-8",
            )
            (echo_dir / "BadDyn.svelte").write_text(
                APACHE_HEADER_SVELTE
                + "<script lang=\"ts\">\nconst load = () => import('$lib/components/chat/Messages.svelte');\n</script>\n",
                encoding="utf-8",
            )

            errors: list[str] = []
            audit_echo_frontend_apache2_boundary(src, errors, base_root=tmp_root)

            self.assertTrue(
                any("ECHO_FRONTEND_MISSING_APACHE_SPDX" in e and "NoSpdx.svelte" in e for e in errors),
                errors,
            )
            self.assertTrue(
                any(
                    "ECHO_FRONTEND_OWUI_COMPONENT_IMPORT_FORBIDDEN" in e
                    and "BadModal.svelte" in e
                    and "$lib/components/common/Modal.svelte" in e
                    for e in errors
                ),
                errors,
            )
            self.assertTrue(
                any(
                    "ECHO_FRONTEND_OWUI_COMPONENT_IMPORT_FORBIDDEN" in e
                    and "BadIcon.svelte" in e
                    and "$lib/components/icons/XMark.svelte" in e
                    for e in errors
                ),
                errors,
            )
            self.assertTrue(
                any(
                    "ECHO_FRONTEND_OWUI_COMPONENT_IMPORT_FORBIDDEN" in e
                    and "BadRel.svelte" in e
                    and "../common/DropdownSub.svelte" in e
                    for e in errors
                ),
                errors,
            )
            self.assertTrue(
                any(
                    "ECHO_FRONTEND_OWUI_COMPONENT_IMPORT_FORBIDDEN" in e
                    and "BadDyn.svelte" in e
                    and "$lib/components/chat/Messages.svelte" in e
                    for e in errors
                ),
                errors,
            )

    def test_pass9_allows_internal_echo_and_llm_auth_imports(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_root = Path(tmp)
            src = tmp_root / "src"
            echo_ui = src / "lib" / "components" / "echo" / "ui"
            admin_settings = src / "lib" / "components" / "admin" / "Settings"
            chat_settings = src / "lib" / "components" / "chat" / "Settings"
            llm_auth_dir = chat_settings / "llm_auth"
            for directory in (echo_ui, admin_settings, llm_auth_dir):
                directory.mkdir(parents=True)

            (echo_ui / "EchoSpinner.svelte").write_text(
                APACHE_HEADER_SVELTE + "<svg />\n", encoding="utf-8"
            )
            (llm_auth_dir / "EngineCard.svelte").write_text(
                APACHE_HEADER_SVELTE
                + "<script lang=\"ts\">\nimport EchoSpinner from '$lib/components/echo/ui/EchoSpinner.svelte';\n</script>\n",
                encoding="utf-8",
            )
            (chat_settings / "LlmAuth.svelte").write_text(
                APACHE_HEADER_SVELTE
                + "<script lang=\"ts\">\n"
                + "import EchoSpinner from '$lib/components/echo/ui/EchoSpinner.svelte';\n"
                + "import EngineCard from './llm_auth/EngineCard.svelte';\n"
                + "</script>\n",
                encoding="utf-8",
            )
            (admin_settings / "EchoAdminModels.svelte").write_text(
                APACHE_HEADER_SVELTE
                + "<script lang=\"ts\">\n"
                + "import EchoSpinner from '$lib/components/echo/ui/EchoSpinner.svelte';\n"
                + "import EngineCard from '$lib/components/chat/Settings/llm_auth/EngineCard.svelte';\n"
                + "</script>\n",
                encoding="utf-8",
            )
            (src / "lib" / "apis" / "echo").mkdir(parents=True)
            (src / "lib" / "apis" / "echo" / "ok.ts").write_text(
                APACHE_HEADER_TS + "// $lib/components/common/Modal.svelte\nexport const ok = true;\n",
                encoding="utf-8",
            )

            errors: list[str] = []
            audited = audit_echo_frontend_apache2_boundary(src, errors, base_root=tmp_root)
            self.assertEqual(audited, 5)
            self.assertEqual(errors, [], f"Faux positif passe #9 : {errors}")

    def test_echo_ui_14_primitives_contracts(self) -> None:
        actual = sorted(p.name for p in ECHO_UI_DIR.glob("*.svelte"))
        self.assertEqual(actual, sorted(EXPECTED_PRIMITIVES))

        for name in EXPECTED_PRIMITIVES:
            content = (ECHO_UI_DIR / name).read_text(encoding="utf-8")
            self.assertIn("SPDX-License-Identifier: Apache-2.0", "\n".join(content.splitlines()[:5]))
            self.assertIsNone(re.search(r"\$props\(|\$state\(|\{@render", content), f"Rune Svelte 5 dans {name}")

        confirm_src = (ECHO_UI_DIR / "EchoConfirmDialog.svelte").read_text(encoding="utf-8")
        self.assertRegex(confirm_src, r"<slot>\s*<p\b")

        tooltip_src = (ECHO_UI_DIR / "EchoTooltip.svelte").read_text(encoding="utf-8")
        match = re.search(r'class="relative \{className\}"([\s\S]*?)\n\s*<slot />', tooltip_src)
        self.assertIsNotNone(
            match,
            'EchoTooltip doit rendre <slot /> comme enfant direct de class="relative {className}"',
        )
        self.assertNotIn("<div", match.group(1))

        dropdown_sub_src = (ECHO_UI_DIR / "EchoDropdownSub.svelte").read_text(encoding="utf-8")
        self.assertIn("data-echo-submenu-trigger", dropdown_sub_src)
        self.assertIn("onDestroy", dropdown_sub_src)

        icon_src = (ECHO_UI_DIR / "EchoIcon.svelte").read_text(encoding="utf-8")
        for icon_name in EXPECTED_ICONS:
            self.assertIn(f"'{icon_name}'", icon_src, f"Icône manquante : {icon_name}")

        portal_path = WEBUI_SRC / "lib" / "utils" / "echo" / "portal.ts"
        self.assertTrue(portal_path.is_file(), "portal.ts manquant")
        portal_src = portal_path.read_text(encoding="utf-8")
        self.assertIn("SPDX-License-Identifier: Apache-2.0", "\n".join(portal_src.splitlines()[:5]))

        side_chat_src = (WEBUI_SRC / "lib" / "components" / "echo" / "EchoSideChatTab.svelte").read_text(encoding="utf-8")
        self.assertIn("bind:autoScroll", side_chat_src)

        file_item_modal_src = (
            WEBUI_SRC / "lib" / "components" / "common" / "FileItemModal.svelte"
        ).read_text(encoding="utf-8")
        self.assertIn("echo.codex.office_preview_truncated", file_item_modal_src)

        knowledge_src = (
            WEBUI_SRC / "lib" / "components" / "workspace" / "Models" / "Knowledge.svelte"
        ).read_text(encoding="utf-8")
        self.assertNotIn('href="/workspace/knowledge"', knowledge_src)

    def test_layout_registers_host_components_dip(self) -> None:
        layout_src = (WEBUI_SRC / "routes" / "(app)" / "+layout.svelte").read_text(encoding="utf-8")
        self.assertIn("registerEchoHostComponents({", layout_src)
        for key in ("Markdown", "Messages", "NativeDesktop", "AutomationModal"):
            self.assertRegex(layout_src, rf"\b{key}:\s*EchoHost{key}\b")

    def test_v6_legal_invariants_and_zone_b_untouched(self) -> None:
        self.assertTrue((WEBUI_ROOT / "LICENSE").is_file())
        self.assertTrue((WEBUI_ROOT / "LICENSE_HISTORY").is_file())
        self.assertTrue((ROOT / "NOTICE").is_file())

        auths_src = (WEBUI_ROOT / "backend" / "open_webui" / "routers" / "auths.py").read_text(encoding="utf-8")
        self.assertRegex(auths_src, r"\bECHO_MAX_USERS\s*=\s*50\b")

        zone_b_files = (
            WEBUI_SRC / "lib" / "components" / "chat" / "ChatTabs" / "NativeDesktop.svelte",
            WEBUI_SRC / "lib" / "components" / "chat" / "ChatTabs" / "FrameCanvas.svelte",
            WEBUI_SRC / "lib" / "components" / "chat" / "ChatTabs" / "DesktopAudio.svelte",
            WEBUI_SRC / "routes" / "(app)" / "workspace" / "skills" / "+page.svelte",
            WEBUI_SRC / "routes" / "(app)" / "admin" / "settings" / "+page.svelte",
            WEBUI_SRC / "lib" / "utils" / "windowedHistory.test.ts",
        )
        for zbf in zone_b_files:
            self.assertTrue(zbf.is_file(), f"Fichier Zone B manquant : {zbf}")
            content = zbf.read_text(encoding="utf-8")
            self.assertNotIn(
                "SPDX-License-Identifier: Apache-2.0",
                content,
                f"SPDX Apache 2.0 interdit sur Zone B : {zbf.relative_to(ROOT)}",
            )

    def test_package_lock_transitive_closure_npm10_ci(self) -> None:
        pkg = json.loads((WEBUI_ROOT / "package.json").read_text(encoding="utf-8"))
        lock = json.loads((WEBUI_ROOT / "package-lock.json").read_text(encoding="utf-8"))
        packages: dict[str, dict] = lock.get("packages", {})

        root_entry = packages.get("", {})
        self.assertEqual(
            root_entry.get("dependencies", {}),
            pkg.get("dependencies", {}),
            "Divergence dependencies entre package.json et package-lock.json",
        )
        self.assertEqual(
            root_entry.get("devDependencies", {}),
            pkg.get("devDependencies", {}),
            "Divergence devDependencies entre package.json et package-lock.json",
        )

        # Vérifie que chaque dépendance déclarée se résout via la chaîne Node.js
        # et respecte la version majeure pour les plages ^M.m.p / ~M.m.p (M >= 1).
        range_re = re.compile(r"^[\^~](\d+)\.\d+\.\d+")
        missing: list[str] = []
        mismatches: list[str] = []

        for pkg_path, meta in packages.items():
            if pkg_path == "":
                dep_kinds = ("dependencies", "devDependencies", "optionalDependencies")
            elif pkg_path.startswith("node_modules/"):
                dep_kinds = ("dependencies", "optionalDependencies")
            else:
                continue

            for kind in dep_kinds:
                deps = meta.get(kind)
                if not isinstance(deps, dict):
                    continue
                for dep_name, dep_range in deps.items():
                    if pkg_path == "":
                        candidates = [f"node_modules/{dep_name}"]
                    else:
                        parts = pkg_path.split("node_modules/")
                        candidates = []
                        for depth in range(len(parts), 0, -1):
                            prefix = "node_modules/".join(parts[:depth]).rstrip("/")
                            candidates.append(
                                f"{prefix}/node_modules/{dep_name}"
                                if prefix
                                else f"node_modules/{dep_name}"
                            )

                    resolved_key = next((c for c in candidates if c in packages), None)
                    if resolved_key is None:
                        missing.append(
                            f"MISSING: {pkg_path or '<root>'} ({kind}) -> {dep_name}@{dep_range}"
                        )
                        continue

                    if (
                        isinstance(dep_range, str)
                        and "||" not in dep_range
                        and "-" not in dep_range
                        and "npm:" not in dep_range
                        and "*" not in dep_range
                    ):
                        m_range = range_re.match(dep_range.strip())
                        if m_range:
                            expected_major = int(m_range.group(1))
                            if expected_major >= 1:
                                resolved_version = str(packages[resolved_key].get("version", ""))
                                m_ver = re.match(r"^(\d+)\.", resolved_version)
                                if not m_ver or int(m_ver.group(1)) != expected_major:
                                    mismatches.append(
                                        f"MAJOR_MISMATCH: {pkg_path or '<root>'} ({kind}) -> "
                                        f"{dep_name}@{dep_range} resolved={resolved_key}@{resolved_version}"
                                    )

        self.assertEqual(missing, [], "Dépendances manquantes dans package-lock.json :\n" + "\n".join(missing))
        self.assertEqual(
            mismatches,
            [],
            "Incohérences de version majeure dans package-lock.json :\n" + "\n".join(mismatches),
        )


if __name__ == "__main__":
    unittest.main()
