# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
================================================================================
MODULE : ECHO USER MANAGER - HTML TEMPLATES (DARK MODE)
VERSION : 6.62.2.1
================================================================================
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.62.2.1: Correction échappement Jinja2 dans i18nFmt() ('{' + '{' + k + '}' + '}') empêchant l'évaluation en ' + k + '.
# 6.48.1.2: Ajout du helper onBootstrapReady() et encapsulation de bootstrap.Tab contre le chargement asynchrone cdn_fallback.
# 6.48.1.1: Remplacement des liens Bootstrap et Bootstrap Icons CDN par {{ vendor_asset_tags(...) | safe }} dans HTML_USER_DASHBOARD.
# 6.37.0.1: Internationalisation complète de HTML_USER_DASHBOARD (sélecteur de langue, 3 onglets, modale suppression, JS et window.ECHO_I18N).
# 6.6.3.1: Formulaire de modification du genre grammatical (M/F/X) dans le profil utilisateur.

__all__ = ["HTML_USER_DASHBOARD"]

HTML_USER_DASHBOARD = r"""
<!DOCTYPE html>
<html lang="{{ lang }}" data-bs-theme="dark">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>{{ t('echo.portal.user.title') }} {{ version }}</title>
    <link rel="icon" type="image/png" href="/static/favicon.png">
    {{ vendor_asset_tags('bootstrap_css', 'bootstrap_icons_css') | safe }}
    <style>
        body { background-color: #0d1117; color: #c9d1d9; font-family: 'Segoe UI', sans-serif; font-size: 0.9rem; overflow-x: hidden; }
        .card { background-color: #161b22; border: 1px solid #30363d; margin-bottom: 20px; border-radius: 8px; }
        .card-header { background-color: #21262d; border-bottom: 1px solid #30363d; font-weight: 600; padding: 10px 15px; display: flex; justify-content: space-between; align-items: center; }
        .stat-val { font-size: 1.35rem; font-weight: bold; color: #f0f6fc; }
        .stat-label { font-size: 0.75rem; text-transform: uppercase; color: #8b949e; letter-spacing: 0.5px; }
        .nav-pills .nav-link { color: #c9d1d9; border-radius: 6px; padding: 10px 15px; margin-bottom: 6px; text-align: left; font-weight: 500; transition: all 0.2s; }
        .nav-pills .nav-link:hover { background-color: #21262d; color: #fff; }
        .nav-pills .nav-link.active { background-color: #238636; color: #fff; font-weight: 600; box-shadow: 0 2px 6px rgba(35, 134, 54, 0.35); }
        .pwd-rule { font-size: 0.82rem; color: #8b949e; margin-bottom: 3px; }
        .pwd-rule.valid { color: #3fb950; }
        .pwd-rule.invalid { color: #f85149; }
        .table-dark { --bs-table-bg: #161b22; }
    </style>
</head>
<body>
    <nav class="navbar navbar-dark bg-dark border-bottom border-secondary mb-4 px-3 py-2">
        <div class="container-fluid">
            <span class="navbar-brand fw-bold d-flex align-items-center">
                <img src="/static/favicon.png" width="24" height="24" class="me-2" onerror="this.style.display='none'">
                {{ t('echo.portal.user.nav.brand') }}
                <span class="badge bg-success ms-2">{{ version }}</span>
                <span id="liveClock" class="badge bg-dark border border-secondary text-info ms-2 font-monospace">--:--:--</span>
            </span>
            <div class="d-flex align-items-center gap-2 flex-wrap">
                <select id="echo-lang-select" class="form-select form-select-sm bg-dark text-light border-secondary w-auto" aria-label="{{ t('echo.portal.user.lang_selector') }}" onchange="setEchoLocale(this.value)">
                    {% for code in supported_langs %}
                    <option value="{{ code }}" {% if code == lang %}selected{% endif %}>{{ lang_labels.get(code, code) }}</option>
                    {% endfor %}
                </select>
                <span class="badge bg-secondary bg-opacity-25 border border-secondary text-light px-2 py-1">
                    <i class="bi bi-person-check-fill text-success me-1"></i>
                    <strong id="navDisplayName">{{ display_name }}</strong>
                    <span class="text-muted ms-1">({{ user_email }})</span>
                </span>
                <a href="https://ui.{{ domain }}" class="btn btn-sm btn-primary fw-bold">
                    <i class="bi bi-chat-dots-fill me-1"></i> {{ t('echo.portal.user.nav.open_ui', domain=domain) }}
                </a>
                {% if user_role == 'admin' %}
                <a href="https://am.{{ domain }}" class="btn btn-sm btn-outline-warning">
                    <i class="bi bi-sliders me-1"></i> {{ t('echo.portal.user.nav.admin_console') }}
                </a>
                {% endif %}
                <a href="/logout" class="btn btn-sm btn-outline-danger">
                    <i class="bi bi-box-arrow-right me-1"></i> {{ t('echo.portal.user.nav.logout') }}
                </a>
            </div>
        </div>
    </nav>

    <div class="container-fluid px-4">
        {% with messages = get_flashed_messages(with_categories=true) %}
          {% if messages %}
            {% for category, message in messages %}
              <div class="alert alert-{{ category }} alert-dismissible fade show py-2">{{ message | safe }}<button type="button" class="btn-close" data-bs-dismiss="alert" style="padding: 0.75rem;"></button></div>
            {% endfor %}
          {% endif %}
        {% endwith %}

        <!-- BANDEAU KPI UTILISATEUR -->
        <div class="row g-3 mb-4">
            <div class="col-md-3">
                <div class="card p-3 h-100 mb-0">
                    <div class="d-flex justify-content-between">
                        <div>
                            <div class="stat-label">{{ t('echo.portal.user.kpi.profile_size') }}</div>
                            <div class="stat-val text-info" id="kpiProfileSize">{{ stats.profile_size_fmt }}</div>
                        </div>
                        <i class="bi bi-hdd-network fs-2 text-secondary"></i>
                    </div>
                    <div class="text-muted small mt-2" id="kpiProfileBreakdown">
                        {{ t('echo.portal.user.kpi.profile_breakdown', chats=stats.chats_size_fmt, files=stats.files_size_fmt, skills=stats.skills_size_fmt, codex=stats.codex_size_fmt) }}
                    </div>
                </div>
            </div>

            <div class="col-md-3">
                <div class="card p-3 h-100 mb-0">
                    <div class="d-flex justify-content-between">
                        <div>
                            <div class="stat-label">{{ t('echo.portal.user.kpi.chats_title') }}</div>
                            <div class="stat-val text-success" id="kpiChatCount">{{ stats.chat_count }}</div>
                        </div>
                        <i class="bi bi-chat-left-text fs-2 text-secondary"></i>
                    </div>
                    <div class="text-muted small mt-2" id="kpiSessionDbCount">
                        {{ t('echo.portal.user.kpi.session_dbs', count=stats.session_db_count) }}
                    </div>
                </div>
            </div>

            <div class="col-md-3">
                <div class="card p-3 h-100 mb-0">
                    <div class="d-flex justify-content-between">
                        <div>
                            <div class="stat-label">{{ t('echo.portal.user.kpi.qdrant_title') }}</div>
                            <div class="stat-val text-warning" id="kpiQdrantTotal">{{ stats.qdrant_total_count }} <small class="fs-6 text-muted">pts</small></div>
                        </div>
                        <i class="bi bi-diagram-3 fs-2 text-secondary"></i>
                    </div>
                    <div class="text-muted small mt-2" id="kpiQdrantDetail">
                        {{ t('echo.portal.user.kpi.qdrant_detail', meta=stats.qdrant_meta_count, rag=stats.qdrant_rag_count) }}
                    </div>
                </div>
            </div>

            <div class="col-md-3">
                <div class="card p-3 h-100 mb-0">
                    <div class="d-flex justify-content-between">
                        <div>
                            <div class="stat-label">{{ t('echo.portal.user.kpi.sso_remaining') }}</div>
                            <div class="stat-val font-monospace" id="kpiAuthCountdown">--</div>
                        </div>
                        <i class="bi bi-shield-lock fs-2 text-secondary"></i>
                    </div>
                    <div class="text-muted small mt-2" id="kpiAuthMeta">
                        {% if stats.current_session %}
                            {% if stats.current_session.is_trusted %}
                                <span class="badge bg-success bg-opacity-25 text-success border border-success">🛡️ {{ t('echo.portal.user.kpi.trusted_device') }}</span>
                            {% else %}
                                <span class="badge bg-warning bg-opacity-25 text-warning border border-warning">⏳ {{ t('echo.portal.user.kpi.standard_session') }}</span>
                            {% endif %}
                            <span class="ms-1">{{ t('echo.portal.user.js.expires_prefix') }} {{ stats.current_session.expires_dt }}</span>
                        {% else %}
                            <span>{{ t('echo.portal.user.kpi.sso_active') }}</span>
                        {% endif %}
                    </div>
                </div>
            </div>
        </div>

        <div class="row">
            <!-- NAVIGATION LATÉRALE -->
            <div class="col-md-3 col-lg-2 mb-4">
                <div class="card p-2 sticky-top" style="top: 20px;">
                    <div class="nav flex-column nav-pills" id="userTabs" role="tablist" aria-orientation="vertical">
                        <button class="nav-link active" id="pill-profile" data-bs-toggle="pill" data-bs-target="#tab-profile" type="button" role="tab">
                            <i class="bi bi-person-gear me-2"></i> {{ t('echo.portal.user.tab.profile') }}
                        </button>
                        <button class="nav-link" id="pill-sessions" data-bs-toggle="pill" data-bs-target="#tab-sessions" type="button" role="tab">
                            <i class="bi bi-laptop me-2"></i> {{ t('echo.portal.user.tab.sessions') }}
                            <span class="badge bg-secondary float-end" id="navSessionsBadge">{{ stats.active_sessions_count }}</span>
                        </button>
                        <button class="nav-link" id="pill-data" data-bs-toggle="pill" data-bs-target="#tab-data" type="button" role="tab">
                            <i class="bi bi-file-earmark-zip me-2"></i> {{ t('echo.portal.user.tab.data') }}
                        </button>
                    </div>
                    <hr class="border-secondary my-2">
                    <div class="px-2 py-1 small text-muted">
                        <div><i class="bi bi-fingerprint me-1"></i> {{ t('echo.portal.user.sidebar.owui_id') }}</div>
                        <div class="font-monospace text-truncate text-info" title="{{ user_id }}">{{ user_id }}</div>
                    </div>
                </div>
            </div>

            <!-- CONTENU DES ONGLETS -->
            <div class="col-md-9 col-lg-10">
                <div class="tab-content" id="userTabsContent">

                    <!-- ONGLET 1 : PROFIL & SÉCURITÉ -->
                    <div class="tab-pane fade show active" id="tab-profile" role="tabpanel">
                        <div class="row">
                            <div class="col-lg-5">
                                <div class="card">
                                    <div class="card-header text-info">
                                        <span><i class="bi bi-person-badge me-2"></i>{{ t('echo.portal.user.profile.identity_title') }}</span>
                                    </div>
                                    <div class="card-body">
                                        <form action="/action/profile/rename" method="POST">
                                            <div class="mb-3">
                                                <label class="form-label text-muted small">{{ t('echo.portal.user.profile.email_label') }}</label>
                                                <input type="email" class="form-control bg-dark text-secondary border-secondary" value="{{ user_email }}" disabled readonly>
                                            </div>
                                            <div class="mb-3">
                                                <label class="form-label text-light small fw-bold">{{ t('echo.portal.user.profile.name_label') }}</label>
                                                <input type="text" name="name" class="form-control bg-dark text-light border-secondary" value="{{ display_name }}" maxlength="120" required>
                                                <div class="form-text text-muted small">
                                                    {{ t('echo.portal.user.profile.name_help') }}
                                                </div>
                                            </div>
                                            <button type="submit" class="btn btn-info w-100 fw-bold">
                                                <i class="bi bi-check2-circle me-1"></i> {{ t('echo.portal.user.profile.save_name_btn') }}
                                            </button>
                                        </form>
                                        <hr class="border-secondary my-3">
                                        <form action="/action/profile/gender" method="POST">
                                            <div class="mb-3">
                                                <label class="form-label text-light small fw-bold">{{ t('echo.portal.user.profile.gender_label') }}</label>
                                                <select name="gender" class="form-select bg-dark text-light border-secondary">
                                                    <option value="X" {% if user_gender == 'X' or not user_gender %}selected{% endif %}>{{ t('echo.portal.user.profile.gender_neutral') }}</option>
                                                    <option value="M" {% if user_gender == 'M' %}selected{% endif %}>{{ t('echo.portal.user.profile.gender_male') }}</option>
                                                    <option value="F" {% if user_gender == 'F' %}selected{% endif %}>{{ t('echo.portal.user.profile.gender_female') }}</option>
                                                </select>
                                                <div class="form-text text-muted small">
                                                    {{ t('echo.portal.user.profile.gender_help') }}
                                                </div>
                                            </div>
                                            <button type="submit" class="btn btn-outline-info w-100 fw-bold">
                                                <i class="bi bi-check2-circle me-1"></i> {{ t('echo.portal.user.profile.save_gender_btn') }}
                                            </button>
                                        </form>
                                    </div>
                                </div>
                            </div>

                            <div class="col-lg-7">
                                <div class="card border-warning border-opacity-50">
                                    <div class="card-header text-warning">
                                        <span><i class="bi bi-key-fill me-2"></i>{{ t('echo.portal.user.pwd.card_title') }}</span>
                                        <span class="badge bg-dark border border-warning text-warning">Argon2id + MFA</span>
                                    </div>
                                    <div class="card-body">
                                        <form action="/action/profile/password" method="POST" id="pwdForm">
                                            <div class="mb-3">
                                                <label class="form-label small fw-bold">{{ t('echo.portal.user.pwd.current_label') }}</label>
                                                <input type="password" name="current_password" class="form-control bg-dark text-light border-secondary" required autocomplete="current-password">
                                            </div>
                                            <div class="row g-2 mb-2">
                                                <div class="col-md-6">
                                                    <label class="form-label small fw-bold">{{ t('echo.portal.user.pwd.new_label') }}</label>
                                                    <input type="password" name="new_password" id="newPasswordInput" class="form-control bg-dark text-light border-secondary" required autocomplete="new-password">
                                                </div>
                                                <div class="col-md-6">
                                                    <label class="form-label small fw-bold">{{ t('echo.portal.user.pwd.confirm_label') }}</label>
                                                    <input type="password" name="confirm_password" id="confirmPasswordInput" class="form-control bg-dark text-light border-secondary" required autocomplete="new-password">
                                                </div>
                                            </div>

                                            <div class="p-2 mb-3 rounded bg-dark border border-secondary">
                                                <div class="small fw-bold text-light mb-1">{{ t('echo.portal.user.pwd.rules_title') }}</div>
                                                <div class="pwd-rule" id="rule-len">❌ {{ t('echo.portal.user.pwd.rule_len', min=auth_settings.pwd_min_length) }}</div>
                                                {% if auth_settings.pwd_require_upper %}
                                                <div class="pwd-rule" id="rule-upper">❌ {{ t('echo.portal.user.js.pwd_rule_upper') }}</div>
                                                {% endif %}
                                                {% if auth_settings.pwd_require_lower %}
                                                <div class="pwd-rule" id="rule-lower">❌ {{ t('echo.portal.user.js.pwd_rule_lower') }}</div>
                                                {% endif %}
                                                {% if auth_settings.pwd_require_digit %}
                                                <div class="pwd-rule" id="rule-digit">❌ {{ t('echo.portal.user.js.pwd_rule_digit') }}</div>
                                                {% endif %}
                                                {% if auth_settings.pwd_require_special %}
                                                <div class="pwd-rule" id="rule-spec">❌ {{ t('echo.portal.user.js.pwd_rule_special') }}</div>
                                                {% endif %}
                                                <div class="pwd-rule" id="rule-match">❌ {{ t('echo.portal.user.js.pwd_rule_match') }}</div>
                                            </div>

                                            {% if has_totp %}
                                            <div class="mb-3">
                                                <label class="form-label small fw-bold text-info">
                                                    <i class="bi bi-shield-check me-1"></i>{{ t('echo.portal.user.pwd.totp_label') }}
                                                </label>
                                                <input type="text" name="totp_code" class="form-control bg-dark text-light border-info font-monospace" placeholder="123456" pattern="[0-9]{6}" maxlength="6" inputmode="numeric" required autocomplete="one-time-code">
                                            </div>
                                            {% endif %}

                                            <div class="form-check mb-3">
                                                <input class="form-check-input" type="checkbox" name="revoke_others" id="revokeOthersCheck" checked>
                                                <label class="form-check-label small text-muted" for="revokeOthersCheck">
                                                    {{ t('echo.portal.user.pwd.revoke_others') }}
                                                </label>
                                            </div>

                                            <button type="submit" class="btn btn-warning w-100 fw-bold text-dark" id="submitPwdBtn">
                                                <i class="bi bi-shield-lock-fill me-1"></i> {{ t('echo.portal.user.pwd.submit') }}
                                            </button>
                                        </form>
                                    </div>
                                </div>
                            </div>
                        </div>
                    </div>

                    <!-- ONGLET 2 : CONNEXIONS ACTIVES -->
                    <div class="tab-pane fade" id="tab-sessions" role="tabpanel">
                        <div class="card">
                            <div class="card-header">
                                <span><i class="bi bi-broadcast-pin me-2 text-success"></i>{{ t('echo.portal.user.sessions.card_title') }}</span>
                                <div class="d-flex gap-2">
                                    <button type="button" class="btn btn-sm btn-outline-light" onclick="fetchUserSessions()">
                                        <i class="bi bi-arrow-clockwise me-1"></i>{{ t('echo.portal.user.sessions.refresh_btn') }}
                                    </button>
                                    <button type="button" class="btn btn-sm btn-outline-danger" onclick="revokeOtherSessions()">
                                        <i class="bi bi-slash-circle me-1"></i>{{ t('echo.portal.user.sessions.revoke_others_btn') }}
                                    </button>
                                </div>
                            </div>
                            <div class="card-body p-0">
                                <div class="table-responsive">
                                    <table class="table table-dark table-hover align-middle mb-0">
                                        <thead class="table-secondary text-dark">
                                            <tr>
                                                <th class="ps-3">{{ t('echo.portal.user.sessions.th_session_state') }}</th>
                                                <th>{{ t('echo.portal.user.sessions.th_device_browser') }}</th>
                                                <th>{{ t('echo.portal.user.sessions.th_ip') }}</th>
                                                <th>{{ t('echo.portal.user.sessions.th_dates') }}</th>
                                                <th class="text-end pe-3">{{ t('echo.portal.user.sessions.th_action') }}</th>
                                            </tr>
                                        </thead>
                                        <tbody id="userSessionsTableBody">
                                            <tr>
                                                <td colspan="5" class="text-center text-muted py-4">{{ t('echo.portal.user.sessions.loading') }}</td>
                                            </tr>
                                        </tbody>
                                    </table>
                                </div>
                            </div>
                        </div>
                    </div>

                    <!-- ONGLET 3 : DONNÉES & COMPTE -->
                    <div class="tab-pane fade" id="tab-data" role="tabpanel">
                        <div class="row">
                            <div class="col-lg-6">
                                <div class="card border-info border-opacity-50">
                                    <div class="card-header text-info">
                                        <span><i class="bi bi-cloud-arrow-down-fill me-2"></i>{{ t('echo.portal.user.data.export_title') }}</span>
                                        <span class="badge bg-info text-dark">{{ t('echo.portal.user.data.export_badge') }}</span>
                                    </div>
                                    <div class="card-body">
                                        <p class="text-muted small">
                                            {{ t('echo.portal.user.data.export_intro') }}
                                        </p>
                                        <ul class="small text-light mb-4">
                                            <li><code>manifest.json</code> : {{ t('echo.portal.user.data.item_manifest') }}</li>
                                            <li><code>webui/user_profile_and_chats.json</code> : {{ t('echo.portal.user.data.item_webui') }}</li>
                                            <li><code>user_domain/</code> : {{ t('echo.portal.user.data.item_domain', user_id=user_id) }}</li>
                                            <li><code>qdrant/echo_meta_artifacts.json</code> &amp; <code>qdrant/echo_session_rag.json</code> : {{ t('echo.portal.user.data.item_qdrant') }}</li>
                                        </ul>
                                        <div id="exportActionContainer">
                                            <button type="button" class="btn btn-info w-100 fw-bold" id="btnStartExport" onclick="startExport()">
                                                <i class="bi bi-file-earmark-zip-fill me-1"></i> {{ t('echo.portal.user.data.prepare_btn') }}
                                            </button>
                                        </div>

                                        <!-- CARTE DE PROGRESSION TEMPS RÉEL -->
                                        <div id="exportProgressCard" class="card mt-3 border-info border-opacity-50 d-none" style="background-color: #0d1117;">
                                            <div class="card-body p-3">
                                                <div class="d-flex justify-content-between align-items-center mb-2">
                                                    <span class="small fw-bold text-info" id="exportProgressStep">{{ t('echo.portal.user.export.step_init') }}</span>
                                                    <span class="badge bg-dark border border-info text-info font-monospace" id="exportProgressPercent">0%</span>
                                                </div>
                                                <div class="progress mb-2" style="height: 12px; background-color: #161b22;">
                                                    <div id="exportProgressBar" class="progress-bar progress-bar-striped progress-bar-animated bg-info" role="progressbar" style="width: 0%;"></div>
                                                </div>
                                                <div class="d-flex justify-content-between align-items-center mt-2">
                                                    <small class="text-muted" id="exportProgressSubtext">{{ t('echo.portal.user.data.progress_subtext') }}</small>
                                                    <button type="button" class="btn btn-sm btn-outline-danger" id="btnCancelExport" onclick="cancelExport()">
                                                        <i class="bi bi-x-circle me-1"></i>{{ t('echo.portal.user.common.cancel') }}
                                                    </button>
                                                </div>
                                            </div>
                                        </div>

                                        <!-- CARTE D'ARCHIVE PRÊTE -->
                                        <div id="exportReadyCard" class="card mt-3 border-success border-opacity-50 d-none" style="background-color: #0d1117;">
                                            <div class="card-body p-3 text-center">
                                                <div class="text-success mb-2">
                                                    <i class="bi bi-check-circle-fill fs-3 me-2"></i>
                                                    <span class="fw-bold fs-6">{{ t('echo.portal.user.data.ready_title') }}</span>
                                                </div>
                                                <p class="small text-muted mb-3" id="exportReadyInfo">{{ t('echo.portal.user.data.ready_info') }}</p>
                                                <div class="d-flex gap-2">
                                                    <a href="/action/account/export/download" class="btn btn-success fw-bold flex-grow-1" id="btnDownloadExport" download onclick="onDownloadStarted()">
                                                        <i class="bi bi-download me-1"></i> {{ t('echo.portal.user.data.download_btn') }} (<span id="exportReadySize">--</span>)
                                                    </a>
                                                    <button type="button" class="btn btn-outline-secondary" onclick="cancelExport()" title="{{ t('echo.portal.user.data.delete_archive_tooltip') }}">
                                                        <i class="bi bi-trash3"></i>
                                                    </button>
                                                </div>
                                                <div class="mt-2 text-warning small font-monospace" id="exportCountdownText">
                                                    <i class="bi bi-hourglass-split me-1"></i>{{ t('echo.portal.user.data.expires_in') }} <span id="exportCountdownVal">--:--</span>
                                                </div>
                                            </div>
                                        </div>
                                    </div>
                                </div>
                            </div>

                            <div class="col-lg-6">
                                <div class="card border-danger">
                                    <div class="card-header bg-danger bg-opacity-25 text-danger">
                                        <span><i class="bi bi-exclamation-octagon-fill me-2"></i>{{ t('echo.portal.user.danger.card_title') }}</span>
                                    </div>
                                    <div class="card-body">
                                        <p class="small text-light">
                                            {{ t('echo.portal.user.danger.description') }}
                                        </p>
                                        <div class="alert alert-warning py-2 small">
                                            <i class="bi bi-info-circle-fill me-1"></i>
                                            <strong>{{ t('echo.portal.user.danger.auto_purge_label') }}</strong> {{ t('echo.portal.user.danger.auto_purge_body') }}
                                        </div>
                                        {% if user_email.endswith('@echo.local') %}
                                        <button class="btn btn-secondary w-100" disabled>
                                            <i class="bi bi-lock-fill me-1"></i> {{ t('echo.portal.user.danger.system_protected_btn') }}
                                        </button>
                                        {% else %}
                                        <button type="button" class="btn btn-outline-danger w-100 fw-bold" data-bs-toggle="modal" data-bs-target="#deleteAccountModal">
                                            <i class="bi bi-person-x-fill me-1"></i> {{ t('echo.portal.user.danger.delete_btn') }}
                                        </button>
                                        {% endif %}
                                    </div>
                                </div>
                            </div>
                        </div>
                    </div>

                </div>
            </div>
        </div>
    </div>

    <!-- MODALE DE SUPPRESSION DE COMPTE -->
    <div class="modal fade" id="deleteAccountModal" tabindex="-1" aria-hidden="true">
        <div class="modal-dialog modal-dialog-centered">
            <div class="modal-content bg-dark border-danger">
                <div class="modal-header border-secondary bg-danger bg-opacity-25">
                    <h5 class="modal-title text-danger fw-bold">
                        <i class="bi bi-exclamation-triangle-fill me-2"></i>{{ t('echo.portal.user.delete_modal.title') }}
                    </h5>
                    <button type="button" class="btn-close btn-close-white" data-bs-dismiss="modal"></button>
                </div>
                <form action="/action/account/delete" method="POST">
                    <div class="modal-body">
                        <p class="small text-light">
                            {{ t('echo.portal.user.delete_modal.warning', email=user_email) }}
                        </p>
                        <div class="mb-3">
                            <label class="form-label small fw-bold">{{ t('echo.portal.user.delete_modal.confirm_prompt', word=t('echo.portal.user.delete_confirm_word')) }}</label>
                            <input type="text" name="confirm_text" class="form-control bg-dark text-danger border-danger font-monospace" placeholder="{{ t('echo.portal.user.delete_confirm_word') }}" required pattern="{{ t('echo.portal.user.delete_confirm_word') }}">
                        </div>
                        <div class="mb-3">
                            <label class="form-label small fw-bold">{{ t('echo.portal.user.delete_modal.current_pwd') }}</label>
                            <input type="password" name="current_password" class="form-control bg-dark text-light border-secondary" required autocomplete="current-password">
                        </div>
                        {% if has_totp %}
                        <div class="mb-2">
                            <label class="form-label small fw-bold text-info">{{ t('echo.portal.user.pwd.totp_label') }} :</label>
                            <input type="text" name="totp_code" class="form-control bg-dark text-light border-info font-monospace" placeholder="123456" pattern="[0-9]{6}" maxlength="6" inputmode="numeric" required autocomplete="one-time-code">
                        </div>
                        {% endif %}
                    </div>
                    <div class="modal-footer border-secondary">
                        <button type="button" class="btn btn-sm btn-secondary" data-bs-dismiss="modal">{{ t('echo.portal.user.common.cancel') }}</button>
                        <button type="submit" class="btn btn-sm btn-danger fw-bold">
                            <i class="bi bi-trash3-fill me-1"></i> {{ t('echo.portal.user.delete_modal.submit') }}
                        </button>
                    </div>
                </form>
            </div>
        </div>
    </div>

    {{ vendor_asset_tags('bootstrap_js') | safe }}
    <script>
        window.ECHO_I18N = {{ js_i18n | tojson }};
        window.ECHO_BCP47 = {{ bcp47 | tojson }};
        window.ECHO_COOKIE_DOMAIN = {{ echo_cookie_domain | tojson }};
        const I18N = window.ECHO_I18N || {};
        const ECHO_BCP47 = window.ECHO_BCP47 || 'en-US';
        function setEchoLocale(lang) {
            const domainPart = window.ECHO_COOKIE_DOMAIN ? '; domain=' + window.ECHO_COOKIE_DOMAIN : '';
            const securePart = (window.location && window.location.protocol === 'https:') ? '; Secure' : '';
            document.cookie = {{ echo_locale_cookie | tojson }} + '=' + encodeURIComponent(lang) + '; path=/; max-age=31536000; SameSite=Lax' + domainPart + securePart;
            window.location.reload();
        }
        function i18nFmt(key, vars) {
            let txt = String(I18N[key] || key);
            if (vars) {
                Object.keys(vars).forEach(k => {
                    txt = txt.split('{' + '{' + k + '}' + '}').join(String(vars[k]));
                });
            }
            return txt;
        }

        // Horloge serveur temps réel
        const serverStart = new Date("{{ server_time_iso }}").getTime();
        const clientStart = Date.now();
        function updateClock() {
            const now = new Date(serverStart + (Date.now() - clientStart));
            const el = document.getElementById('liveClock');
            if (el) el.textContent = now.toLocaleTimeString(ECHO_BCP47);
        }
        setInterval(updateClock, 1000);
        updateClock();

        function onBootstrapReady(fn) {
            if (typeof bootstrap !== 'undefined') {
                fn();
            } else if (typeof window.__echoOnVendorReady === 'function') {
                window.__echoOnVendorReady(fn);
            }
        }

        // Persistance de l'onglet actif
        document.addEventListener("DOMContentLoaded", function() {
            const savedTab = localStorage.getItem("echo_user_active_tab");
            if (savedTab) {
                const tabTrigger = document.querySelector(`button[data-bs-target="${savedTab}"]`);
                if (tabTrigger) onBootstrapReady(function() { new bootstrap.Tab(tabTrigger).show(); });
            }
            document.querySelectorAll('#userTabs button[data-bs-toggle="pill"]').forEach(btn => {
                btn.addEventListener('shown.bs.tab', e => {
                    const target = e.target.getAttribute('data-bs-target');
                    localStorage.setItem("echo_user_active_tab", target);
                    if (target === '#tab-sessions') fetchUserSessions();
                });
            });
        });

        // Formatage compte à rebours
        function formatCountdown(sec) {
            if (sec === null || sec === undefined) return I18N.session_eternal || "♾️ Eternal";
            if (sec <= 0) return I18N.session_expired || "⛔ Expired";
            const d = Math.floor(sec / 86400);
            const h = Math.floor((sec % 86400) / 3600);
            const m = Math.floor((sec % 3600) / 60);
            const s = Math.floor(sec % 60);
            const pad = n => String(n).padStart(2, '0');
            const dU = I18N.day_short || 'd';
            const hU = I18N.hour_short || 'h';
            const mU = I18N.min_short || 'm';
            const sU = I18N.sec_short || 's';
            return d > 0 ? `${d}${dU} ${pad(h)}${hU} ${pad(m)}${mU} ${pad(s)}${sU}` : `${pad(h)}${hU} ${pad(m)}${mU} ${pad(s)}${sU}`;
        }

        let currentSessionExpiresAt = {{ stats.current_session.expires_at if stats.current_session and stats.current_session.expires_at is not none else 'null' }};
        let currentSessionRemaining = {{ stats.current_session.time_remaining_sec if stats.current_session and stats.current_session.time_remaining_sec is not none else 'null' }};

        function renderKpiCountdown() {
            const el = document.getElementById('kpiAuthCountdown');
            if (!el) return;
            if (currentSessionExpiresAt !== null && currentSessionExpiresAt < 32503680000) {
                currentSessionRemaining = Math.max(0, currentSessionExpiresAt - Math.floor(Date.now() / 1000));
            }
            el.textContent = formatCountdown(currentSessionRemaining);
            if (currentSessionRemaining === null) {
                el.className = "stat-val font-monospace text-success";
            } else if (currentSessionRemaining <= 300) {
                el.className = "stat-val font-monospace text-danger";
            } else if (currentSessionRemaining <= 3600) {
                el.className = "stat-val font-monospace text-warning";
            } else {
                el.className = "stat-val font-monospace text-light";
            }
        }
        renderKpiCountdown();

        // Mise à jour chaque seconde du compte à rebours KPI + Table des sessions
        setInterval(() => {
            renderKpiCountdown();
            updateExportCountdown();
            const nowSec = Math.floor(Date.now() / 1000);
            document.querySelectorAll('.session-countdown').forEach(span => {
                const expRaw = span.getAttribute('data-expires-at');
                if (!expRaw || expRaw === 'null') return;
                const exp = parseInt(expRaw, 10);
                if (!isNaN(exp)) {
                    const diff = Math.max(0, exp - nowSec);
                    span.textContent = formatCountdown(diff);
                }
            });
        }, 1000);

        // Validation temps réel de la politique de mot de passe
        const pwdMinLen = {{ auth_settings.pwd_min_length }};
        const reqUpper = {{ 'true' if auth_settings.pwd_require_upper else 'false' }};
        const reqLower = {{ 'true' if auth_settings.pwd_require_lower else 'false' }};
        const reqDigit = {{ 'true' if auth_settings.pwd_require_digit else 'false' }};
        const reqSpec  = {{ 'true' if auth_settings.pwd_require_special else 'false' }};

        function setRuleState(id, ok, text) {
            const el = document.getElementById(id);
            if (!el) return;
            el.className = 'pwd-rule ' + (ok ? 'valid' : 'invalid');
            el.textContent = (ok ? '✅ ' : '❌ ') + text;
        }

        function checkPasswordRules() {
            const pwd = (document.getElementById('newPasswordInput')?.value) || '';
            const conf = (document.getElementById('confirmPasswordInput')?.value) || '';
            setRuleState('rule-len', pwd.length >= pwdMinLen, i18nFmt('pwd_rule_len', { min: pwdMinLen }));
            if (reqUpper) setRuleState('rule-upper', /[A-Z]/.test(pwd), I18N.pwd_rule_upper || 'Uppercase letter');
            if (reqLower) setRuleState('rule-lower', /[a-z]/.test(pwd), I18N.pwd_rule_lower || 'Lowercase letter');
            if (reqDigit) setRuleState('rule-digit', /[0-9]/.test(pwd), I18N.pwd_rule_digit || 'Digit');
            if (reqSpec)  setRuleState('rule-spec', /[^A-Za-z0-9]/.test(pwd), I18N.pwd_rule_special || 'Special char');
            setRuleState('rule-match', pwd.length > 0 && pwd === conf, I18N.pwd_rule_match || 'Passwords match');
        }
        document.getElementById('newPasswordInput')?.addEventListener('input', checkPasswordRules);
        document.getElementById('confirmPasswordInput')?.addEventListener('input', checkPasswordRules);

        // Chargement et affichage des sessions SSO de l'utilisateur
        function escapeHtml(s) {
            return String(s || '').replace(/[&<>"']/g, m => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[m]));
        }

        const geoCache = {};
        async function fetchGeoIp(ip) {
            if (!ip || ip === '127.0.0.1' || ip.startsWith('192.168.') || ip.startsWith('10.') || ip.startsWith('172.')) return I18N.geo_local_network || "Local Network";
            if (geoCache[ip]) return geoCache[ip];
            try {
                const res = await fetch(`http://ip-api.com/json/${ip}?fields=status,country,city`);
                const data = await res.json();
                if (data.status === 'success') {
                    geoCache[ip] = `${data.city || ''}, ${data.country || ''}`.replace(/^, /, '');
                    return geoCache[ip];
                }
            } catch (e) {}
            return I18N.geo_unknown || "Unknown";
        }

        function fetchUserSessions() {
            fetch('/api/me/sessions')
                .then(r => {
                    if (!r.ok) throw new Error('HTTP ' + r.status);
                    return r.json();
                })
                .then(data => {
                    const tbody = document.getElementById('userSessionsTableBody');
                    const badge = document.getElementById('navSessionsBadge');
                    if (!tbody) return;
                    const list = data.sessions || [];
                    if (badge) badge.textContent = list.length;
                    if (list.length === 0) {
                        tbody.innerHTML = `<tr><td colspan="5" class="text-center text-muted py-4">${escapeHtml(I18N.no_active_sessions)}</td></tr>`;
                        return;
                    }
                    tbody.innerHTML = list.map((s, idx) => {
                        const isCur = !!s.is_current;
                        const trustBadge = s.is_trusted
                            ? `<span class="badge bg-success bg-opacity-25 text-success border border-success">🛡️ ${escapeHtml(I18N.trust_badge)}</span>`
                            : `<span class="badge bg-warning bg-opacity-25 text-warning border border-warning">⏳ ${escapeHtml(I18N.standard_badge)}</span>`;
                        const curBadge = isCur
                            ? `<span class="badge bg-primary ms-1">🟢 ${escapeHtml(I18N.this_device)}</span>`
                            : '';
                        const expAttr = (s.expires_at !== null && s.expires_at !== undefined && s.expires_at < 32503680000) ? s.expires_at : 'null';
                        const remText = formatCountdown(s.time_remaining_sec);
                        const sidShort = escapeHtml((s.session_id || '').substring(0, 10)) + '…';
                        return `
                            <tr class="${isCur ? 'table-active' : ''}">
                                <td class="ps-3">
                                    <div class="font-monospace small text-info">${sidShort}</div>
                                    <div class="mt-1">${trustBadge}${curBadge}</div>
                                </td>
                                <td>
                                    <div class="fw-semibold">${escapeHtml(s.device || I18N.device_fallback || 'Device')} &bull; ${escapeHtml(s.os || 'OS')}</div>
                                    <div class="small text-muted">${escapeHtml(s.browser || I18N.browser_fallback || 'Browser')}</div>
                                </td>
                                <td>
                                    <div class="font-monospace small text-warning">${escapeHtml(s.ip_address || 'N/A')}</div>
                                    <div class="small text-muted" id="geo-u-${idx}">${escapeHtml(I18N.locating)}</div>
                                </td>
                                <td>
                                    <div class="small text-muted">${escapeHtml(I18N.created_prefix)} ${escapeHtml(s.created_dt)}</div>
                                    <div class="small">${escapeHtml(I18N.expires_prefix)} <span class="text-light">${escapeHtml(s.expires_dt)}</span></div>
                                    <div class="small font-monospace text-info session-countdown" data-expires-at="${expAttr}">${remText}</div>
                                </td>
                                <td class="text-end pe-3">
                                    <button class="btn btn-sm ${isCur ? 'btn-danger' : 'btn-outline-danger'}" onclick="revokeSession('${escapeHtml(s.session_id)}', ${isCur})">
                                        <i class="bi bi-power me-1"></i>${isCur ? escapeHtml(I18N.disconnect_me) : escapeHtml(I18N.revoke_btn)}
                                    </button>
                                </td>
                            </tr>
                        `;
                    }).join('');
                    list.forEach(async (s, idx) => {
                        const loc = await fetchGeoIp(s.ip_address);
                        const el = document.getElementById(`geo-u-${idx}`);
                        if (el) el.innerHTML = `<i class="bi bi-geo-alt-fill text-danger me-1"></i>${escapeHtml(loc)}`;
                    });
                })
                .catch(err => {
                    const tbody = document.getElementById('userSessionsTableBody');
                    if (tbody) {
                        tbody.innerHTML = `<tr><td colspan="5" class="text-center text-danger py-4">${escapeHtml(i18nFmt('sessions_load_error', { err: err.message }))}</td></tr>`;
                    }
                });
        }

        function revokeSession(sessionId, isCurrent) {
            const msg = isCurrent
                ? (I18N.confirm_revoke_current || "Revoke current session?")
                : (I18N.confirm_revoke_remote || "Revoke remote session?");
            if (!confirm(msg)) return;
            fetch('/action/session/revoke', {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({session_id: sessionId})
            })
            .then(r => r.json())
            .then(res => {
                if (res.revoked_current) {
                    window.location.href = '/logout';
                } else {
                    fetchUserSessions();
                    refreshStats();
                }
            });
        }

        function revokeOtherSessions() {
            if (!confirm(I18N.confirm_revoke_others || "Disconnect all other devices?")) return;
            fetch('/action/session/revoke_others', {method: 'POST'})
                .then(r => r.json())
                .then(() => {
                    fetchUserSessions();
                    refreshStats();
                });
        }

        function refreshStats() {
            fetch('/api/me/stats')
                .then(r => r.json())
                .then(st => {
                    const pSize = document.getElementById('kpiProfileSize');
                    if (pSize) pSize.textContent = st.profile_size_fmt;
                    const pBrk = document.getElementById('kpiProfileBreakdown');
                    if (pBrk) pBrk.innerHTML = escapeHtml(i18nFmt('kpi_profile_breakdown', { chats: st.chats_size_fmt, files: st.files_size_fmt, skills: st.skills_size_fmt, codex: st.codex_size_fmt }));
                    const cCnt = document.getElementById('kpiChatCount');
                    if (cCnt) cCnt.textContent = st.chat_count;
                    const sCnt = document.getElementById('kpiSessionDbCount');
                    if (sCnt) sCnt.textContent = i18nFmt('kpi_session_db_count', { count: st.session_db_count });
                    const qTot = document.getElementById('kpiQdrantTotal');
                    if (qTot) qTot.innerHTML = `${st.qdrant_total_count} <small class="fs-6 text-muted">pts</small>`;
                    const qDet = document.getElementById('kpiQdrantDetail');
                    if (qDet) qDet.innerHTML = escapeHtml(i18nFmt('kpi_qdrant_detail', { meta: st.qdrant_meta_count, rag: st.qdrant_rag_count }));
                    const navB = document.getElementById('navSessionsBadge');
                    if (navB) navB.textContent = st.active_sessions_count;
                    if (st.current_session) {
                        currentSessionExpiresAt = st.current_session.expires_at;
                        currentSessionRemaining = st.current_session.time_remaining_sec;
                        renderKpiCountdown();
                    }
                })
                .catch(() => {});
        }

        // Pilotage Asynchrone de l'Export (.tar.xz) avec Barre de Progression
        let exportPollTimer = null;
        let exportExpiresAt = null;
        let exportIsReady = false;

        function updateExportCountdown() {
            if (!exportIsReady || !exportExpiresAt) return;
            const nowSec = Math.floor(Date.now() / 1000);
            const diff = Math.max(0, exportExpiresAt - nowSec);
            const valEl = document.getElementById('exportCountdownVal');
            if (valEl) valEl.textContent = formatCountdown(diff);
            if (diff <= 0) {
                exportIsReady = false;
                exportExpiresAt = null;
                const readyCard = document.getElementById('exportReadyCard');
                const btnContainer = document.getElementById('exportActionContainer');
                if (readyCard) readyCard.classList.add('d-none');
                if (btnContainer) btnContainer.classList.remove('d-none');
                alert(I18N.export_expired_alert || "Download window expired.");
                pollExportStatus();
            }
        }

        function renderExportState(st) {
            const btnContainer = document.getElementById('exportActionContainer');
            const progressCard = document.getElementById('exportProgressCard');
            const readyCard = document.getElementById('exportReadyCard');
            const pBar = document.getElementById('exportProgressBar');
            const pPct = document.getElementById('exportProgressPercent');
            const pStep = document.getElementById('exportProgressStep');
            const readySize = document.getElementById('exportReadySize');
            const readyInfo = document.getElementById('exportReadyInfo');

            if (!btnContainer || !progressCard || !readyCard) return;

            if (st.is_running) {
                exportIsReady = false;
                exportExpiresAt = null;
                btnContainer.classList.add('d-none');
                readyCard.classList.add('d-none');
                progressCard.classList.remove('d-none');

                const pct = Math.max(2, Math.min(99, Math.round(st.percent || 0)));
                if (pBar) pBar.style.width = pct + '%';
                if (pPct) pPct.textContent = pct + '%';
                if (pStep) pStep.textContent = st.step || (I18N.export_in_progress || 'Exporting...');
            } else if (st.ready) {
                exportIsReady = true;
                if (st.expires_at) {
                    exportExpiresAt = parseInt(st.expires_at, 10);
                } else if (st.expires_in_sec) {
                    exportExpiresAt = Math.floor(Date.now() / 1000) + parseInt(st.expires_in_sec, 10);
                }
                btnContainer.classList.add('d-none');
                progressCard.classList.add('d-none');
                readyCard.classList.remove('d-none');

                if (readySize) readySize.textContent = st.size_fmt || (I18N.archive_fallback || 'archive');
                if (readyInfo) {
                    readyInfo.textContent = `${st.filename || (I18N.archive_fallback || 'Archive')} (${st.size_fmt || ''})`;
                }
                updateExportCountdown();
            } else {
                exportIsReady = false;
                exportExpiresAt = null;
                progressCard.classList.add('d-none');
                readyCard.classList.add('d-none');
                btnContainer.classList.remove('d-none');
                if (st.error) {
                    alert(i18nFmt('export_error_alert', { err: st.error }));
                }
            }
        }

        function pollExportStatus() {
            clearTimeout(exportPollTimer);
            fetch('/api/me/export/status')
                .then(r => r.json())
                .then(st => {
                    renderExportState(st);
                    if (st.is_running) {
                        exportPollTimer = setTimeout(pollExportStatus, 1500);
                    } else if (st.ready) {
                        exportPollTimer = setTimeout(pollExportStatus, 15000);
                    }
                })
                .catch(() => {});
        }

        function startExport() {
            clearTimeout(exportPollTimer);
            const btn = document.getElementById('btnStartExport');
            if (btn) btn.classList.add('disabled');

            fetch('/api/me/export/start', {method: 'POST'})
                .then(r => r.json())
                .then(st => {
                    renderExportState(st);
                    exportPollTimer = setTimeout(pollExportStatus, 1500);
                })
                .catch(err => {
                    alert(i18nFmt('export_start_error', { err: err.message }));
                })
                .finally(() => {
                    if (btn) btn.classList.remove('disabled');
                });
        }

        function cancelExport() {
            if (!confirm(I18N.confirm_cancel_export || "Cancel export?")) return;
            clearTimeout(exportPollTimer);
            fetch('/action/account/export/cancel', {method: 'POST'})
                .then(r => r.json())
                .then(() => {
                    pollExportStatus();
                });
        }

        function onDownloadStarted() {
            setTimeout(pollExportStatus, 5000);
        }

        fetchUserSessions();
        pollExportStatus();
        setInterval(refreshStats, 30000);
    </script>
</body>
</html>
"""
