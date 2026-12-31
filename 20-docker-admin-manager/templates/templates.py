# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
================================================================================
MODULE : ECHO ADMIN MANAGER - UI TEMPLATES
VERSION : 7.0.0.1
================================================================================
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 7.0.0.1: Masquage dynamique de #auth-user-quota-bar lorsque max_users <= 0 (défaut illimité V7).
# 6.62.2.1: Correction échappement Jinja2 dans i18nFmt() ('{' + '{' + k + '}' + '}') empêchant l'évaluation en ' + k + '.
# 6.54.1.1: Ajout des contrôles de rétention observabilité/audit dans le portail admin.
# 6.48.1.2: Ajout du helper onBootstrapReady() et encapsulation des initialisations bootstrap.Tab/Tooltip contre les chargements asynchrones cdn_fallback.
# 6.48.1.1: Remplacement des liens Bootstrap et Bootstrap Icons CDN par {{ vendor_asset_tags(...) | safe }} dans HTML_LOGIN et HTML_DASHBOARD.

__all__ = [
    'HTML_LOGIN',
    'HTML_DASHBOARD',
]

HTML_LOGIN = """
<!doctype html><html lang="{{ lang }}" data-bs-theme="dark"><head><meta charset="utf-8"><title>{{ t('echo.portal.admin.login.title') }}</title>{{ vendor_asset_tags('bootstrap_css') | safe }}</head>
<body class="bg-black d-flex align-items-center justify-content-center vh-100"><div class="card p-5 border-secondary shadow-lg" style="width:400px;"><div class="d-flex justify-content-end mb-2"><select id="echo-lang-select" class="form-select form-select-sm bg-dark text-light border-secondary w-auto" aria-label="{{ t('echo.portal.admin.lang_selector') }}" onchange="setEchoLocale(this.value)">{% for code in supported_langs %}<option value="{{ code }}" {% if code == lang %}selected{% endif %}>{{ lang_labels.get(code, code) }}</option>{% endfor %}</select></div><h2 class="text-center text-primary mb-4">{{ t('echo.portal.admin.login.heading') }}</h2><form method="POST"><input type="text" name="username" class="form-control mb-3" placeholder="{{ t('echo.portal.admin.login.username_placeholder') }}" required autofocus><input type="password" name="password" class="form-control mb-4" placeholder="{{ t('echo.portal.admin.login.password_placeholder') }}" required><button class="btn btn-primary w-100">{{ t('echo.portal.admin.login.submit') }}</button></form></div><script>window.ECHO_I18N = {{ js_i18n | tojson }};window.ECHO_BCP47 = {{ bcp47 | tojson }};window.ECHO_COOKIE_DOMAIN = {{ echo_cookie_domain | tojson }};function setEchoLocale(l){const d=window.ECHO_COOKIE_DOMAIN?'; domain='+window.ECHO_COOKIE_DOMAIN:'';const s=(window.location&&window.location.protocol==='https:')?'; Secure':'';document.cookie={{ echo_locale_cookie | tojson }}+'='+encodeURIComponent(l)+'; path=/; max-age=31536000; SameSite=Lax'+d+s;window.location.reload();}</script></body></html>"""

HTML_DASHBOARD = """
<!doctype html><html lang="{{ lang }}" data-bs-theme="dark"><head><meta charset="utf-8"><title>{{ t('echo.portal.admin.dashboard.title') }}</title>{{ vendor_asset_tags('bootstrap_css', 'bootstrap_icons_css') | safe }}<style>.card{background-color:#161b22;border-color:#30363d;overflow:hidden;display:flex;flex-direction:column}.card>.card-body{overflow-y:auto;flex:1 1 auto}.navbar{background-color:#161b22;border-bottom:1px solid #30363d}.table{--bs-table-bg:transparent;--bs-table-border-color:#30363d;color:#c9d1d9}.x-small{font-size:0.7rem;color:#888}#v-pills-tab .nav-link{color:#c9d1d9; border-radius: 0.375rem; transition: background-color 0.2s, color 0.2s;}#v-pills-tab .nav-link:hover{background-color:rgba(255,255,255,0.05);}#v-pills-tab .nav-link.active{background-color:#30363d;color:#fff;font-weight:bold;}</style></head>
<body style="background-color:#0d1117;">
    <div id="loader" style="position:fixed;top:0;left:0;width:100%;height:100%;background:rgba(0,0,0,0.8);z-index:9999;display:none;flex-direction:column;justify-content:center;align-items:center;"><div class="spinner-border text-primary mb-3"></div><h4 id="loader-msg">{{ t('echo.portal.admin.js.action_in_progress') }}</h4></div>
    <nav class="navbar px-4 py-2 mb-4"><span class="navbar-brand text-primary fw-bold" data-bs-toggle="tooltip" title="{{ t('echo.portal.admin.nav.brand_tooltip') }}"><i class="bi bi-tree-fill"></i> {{ t('echo.portal.admin.nav.brand') }} {{ version }}</span><div class="d-flex align-items-center gap-3"><select id="echo-lang-select" class="form-select form-select-sm bg-dark text-light border-secondary w-auto" aria-label="{{ t('echo.portal.admin.lang_selector') }}" onchange="setEchoLocale(this.value)">{% for code in supported_langs %}<option value="{{ code }}" {% if code == lang %}selected{% endif %}>{{ lang_labels.get(code, code) }}</option>{% endfor %}</select><span class="badge bg-dark border border-secondary" id="clock">--:--:--</span><span class="text-muted small">{{ user }}</span><a href="/logout" class="btn btn-sm btn-outline-danger">{{ t('echo.portal.admin.nav.logout') }}</a></div></nav>
    <div class="container-fluid px-4">
        {% with msgs = get_flashed_messages(with_categories=true) %}{% for c,m in msgs %}<div class="alert alert-{{c}} alert-dismissible fade show border-0 mb-4">{{m|safe}}<button type="button" class="btn-close" data-bs-dismiss="alert"></button></div>{% endfor %}{% endwith %}
        
        <div class="row g-3 mb-4">
            <div class="col-md-2 col-sm-4"><div class="card h-100 p-3"><div class="d-flex justify-content-between align-items-center"><span class="fw-bold small text-muted">{{ t('echo.portal.admin.kpi.cpu') }}</span><span class="fs-4 fw-bold text-primary"><span id="cpu">--</span>%</span></div><div class="d-flex justify-content-between align-items-center mt-1"><small class="x-small" id="cpu-details">...</small></div><div class="progress mt-2" style="height:4px;"><div id="cpu-bar" class="progress-bar bg-primary" style="width:0%;"></div></div></div></div>
            <div class="col-md-2 col-sm-4"><div class="card h-100 p-3"><div class="d-flex justify-content-between align-items-center"><span class="fw-bold small text-muted">{{ t('echo.portal.admin.kpi.ram') }}</span><span class="fs-4 fw-bold text-info"><span id="ram">--</span>%</span></div><div class="d-flex justify-content-between align-items-center mt-1"><small class="x-small" id="ram-text">--/--</small></div><div class="progress mt-2" style="height:4px;"><div id="ram-bar" class="progress-bar bg-info" style="width:0%;"></div></div></div></div>
            <div class="col-md-2 col-sm-4"><div class="card h-100 p-3"><div class="d-flex justify-content-between align-items-center"><span class="fw-bold small text-muted">{{ t('echo.portal.admin.kpi.disk') }}</span><span class="fs-4 fw-bold" id="disk-pct-wrap"><span id="disk-pct">--</span>%</span></div><div class="d-flex justify-content-between align-items-center mt-1"><small class="x-small" id="disk-text">--/--</small></div><div class="progress mt-2" style="height:4px;"><div id="disk-bar" class="progress-bar" style="width:0%;"></div></div></div></div>
            <div class="col-md-3 col-sm-6"><div class="card h-100 p-3 d-flex flex-column justify-content-center text-center"><span class="fw-bold small text-muted mb-1" data-bs-toggle="tooltip" title="{{ t('echo.portal.admin.kpi.sessions_tooltip') }}">{{ t('echo.portal.admin.kpi.sessions_label') }}</span><span class="text-primary fs-3 fw-bold">{{ storage_stats.owui_sessions }} / {{ storage_stats.real_sessions }}</span></div></div>
            <div class="col-md-3 col-sm-6"><div class="card h-100 p-3 d-flex flex-column justify-content-center text-center"><span class="fw-bold small text-muted mb-1">{{ t('echo.portal.admin.kpi.vault_volume') }}</span><span class="text-success fs-4 fw-bold">{{ storage_stats.vault.size_fmt }}</span></div></div>
        </div>

        <div id="task-progress-card" class="card border-info mb-4 shadow-sm" style="display:none;"><div class="card-body py-2 px-3"><div class="d-flex justify-content-between align-items-center mb-1"><div class="d-flex align-items-center gap-2"><span class="spinner-border spinner-border-sm text-info" role="status"></span><span id="task-progress-status" class="fw-bold small text-light">{{ t('echo.portal.admin.js.action_in_progress') }}</span></div><div class="d-flex align-items-center gap-2"><span id="task-progress-elapsed" class="badge bg-dark border border-secondary text-muted font-monospace">0s</span><span id="task-progress-pct" class="badge bg-info text-dark fw-bold font-monospace">0%</span></div></div><div class="progress" style="height:8px;background-color:#21262d;"><div id="task-progress-bar" class="progress-bar progress-bar-striped progress-bar-animated bg-info" role="progressbar" style="width:0%;"></div></div></div></div>

        <div class="row">
            <div class="col-lg-2 col-md-3 mb-4">
                <div class="nav flex-column nav-pills gap-1" id="v-pills-tab" role="tablist" aria-orientation="vertical">
                    <button class="nav-link active text-start py-2" data-bs-toggle="pill" data-bs-target="#v-pills-identity" type="button" role="tab" onclick="refreshAuthUsers(); refreshUsers(); refreshAuthSessions();"><i class="bi bi-person-badge"></i> {{ t('echo.portal.admin.tab.identity') }}</button>
                    <button class="nav-link text-start py-2 text-info" data-bs-toggle="pill" data-bs-target="#v-pills-maint" type="button" role="tab" onclick="refreshMaintHistory()"><i class="bi bi-scissors"></i> {{ t('echo.portal.admin.tab.maintenance') }}</button>
                    <button class="nav-link text-start py-2 text-success" data-bs-toggle="pill" data-bs-target="#v-pills-backup" type="button" role="tab" onclick="refreshBackups(); refreshMaintHistory();"><i class="bi bi-hdd-network"></i> {{ t('echo.portal.admin.tab.backups') }}</button>
                    <button class="nav-link text-start py-2 text-warning" data-bs-toggle="pill" data-bs-target="#v-pills-security" type="button" role="tab"><i class="bi bi-shield-lock"></i> {{ t('echo.portal.admin.tab.security') }}</button>
                    <button class="nav-link text-start py-2 text-secondary" data-bs-toggle="pill" data-bs-target="#v-pills-docker" type="button" role="tab" onclick="refreshContainers()"><i class="bi bi-box"></i> {{ t('echo.portal.admin.tab.docker') }}</button>
                </div>
            </div>
            
            <div class="col-lg-10 col-md-9">
                <div class="tab-content" id="v-pills-tabContent">
                    
                    <div class="tab-pane fade show active" id="v-pills-identity" role="tabpanel">
                        <div class="card border-primary mb-3"><div class="card-header text-primary d-flex justify-content-between align-items-center"><span><i class="bi bi-person-badge"></i> {{ t('echo.portal.admin.identity.card_title') }}</span><div class="btn-group"><button class="btn btn-sm btn-outline-primary" onclick="refreshAuthUsers(); refreshUsers(); refreshAuthSessions();"><i class="bi bi-arrow-repeat"></i></button><button class="btn btn-sm btn-outline-warning" data-bs-toggle="modal" data-bs-target="#authSettingsModal" title="{{ t('echo.portal.admin.identity.settings_tooltip') }}"><i class="bi bi-gear"></i></button></div></div><div class="card-body p-2 d-flex flex-column"><ul class="nav nav-pills nav-fill mb-2" id="identityPills" role="tablist"><li class="nav-item" role="presentation"><button class="nav-link active py-1 x-small text-info" data-bs-toggle="pill" data-bs-target="#webuiActivityPane" type="button" role="tab" onclick="refreshUsers()">💬 {{ t('echo.portal.admin.identity.subtab_activity') }}</button></li><li class="nav-item" role="presentation"><button class="nav-link py-1 x-small" data-bs-toggle="pill" data-bs-target="#ssoAccountsPane" type="button" role="tab">👤 {{ t('echo.portal.admin.identity.subtab_sso_accounts') }}</button></li><li class="nav-item" role="presentation"><button class="nav-link py-1 x-small text-warning" data-bs-toggle="pill" data-bs-target="#ssoSessionsPane" type="button" role="tab" onclick="refreshAuthSessions()">🛡️ {{ t('echo.portal.admin.identity.subtab_sso_sessions') }}</button></li></ul><div class="tab-content flex-grow-1"><div class="tab-pane fade show active" id="webuiActivityPane" role="tabpanel"><table class="table table-sm table-hover mb-0"><thead><tr><th class="ps-3">{{ t('echo.portal.admin.identity.th_name') }}</th><th>{{ t('echo.portal.admin.identity.th_email') }}</th><th class="text-center">{{ t('echo.portal.admin.identity.th_sessions') }}</th><th class="text-center">{{ t('echo.portal.admin.identity.th_profile_size') }}</th><th class="text-end pe-3">{{ t('echo.portal.admin.identity.th_actions') }}</th></tr></thead><tbody id="user-list"></tbody></table></div><div class="tab-pane fade" id="ssoAccountsPane" role="tabpanel"><div id="auth-user-quota-bar" style="display:none" class="d-flex flex-wrap justify-content-between align-items-center gap-2 mb-2"><span id="auth-user-quota-badge" class="badge bg-info text-dark">{{ t('echo.portal.admin.identity.quota_initial') }}</span><small class="text-muted x-small">{{ t('echo.portal.admin.identity.clause4_note') }}</small></div><div class="d-flex justify-content-between mb-2"><form action="/action/auth/create" method="post" class="d-flex gap-2" autocomplete="off" onsubmit="showLoader(window.ECHO_I18N.creating || '...')"><input type="text" name="name" class="form-control form-control-sm bg-dark text-light border-secondary" placeholder="{{ t('echo.portal.admin.identity.create_name_placeholder') }}" autocomplete="off" required><input type="email" name="email" class="form-control form-control-sm bg-dark text-light border-secondary" placeholder="{{ t('echo.portal.admin.identity.create_email_placeholder') }}" autocomplete="off" required><select name="gender" class="form-select form-select-sm bg-dark text-light border-secondary" style="max-width: 115px;" title="{{ t('echo.portal.admin.identity.gender_label') }}"><option value="X" selected>{{ t('echo.portal.admin.identity.gender_opt_x') }}</option><option value="M">{{ t('echo.portal.admin.identity.gender_opt_m') }}</option><option value="F">{{ t('echo.portal.admin.identity.gender_opt_f') }}</option></select><button type="submit" id="btn-auth-create-submit" class="btn btn-sm btn-primary">{{ t('echo.portal.admin.identity.create_btn') }}</button></form><div class="d-flex"><form action="/action/auth/import" method="post" onsubmit="showLoader(window.ECHO_I18N.importing || '...')"><button type="submit" class="btn btn-sm btn-outline-info" data-bs-toggle="tooltip" title="{{ t('echo.portal.admin.identity.import_db_tooltip') }}"><i class="bi bi-box-arrow-in-down"></i> {{ t('echo.portal.admin.identity.import_db_btn') }}</button></form><form action="/action/auth/import_admin" method="post" onsubmit="showLoader(window.ECHO_I18N.importing_admin || '...')"><button type="submit" class="btn btn-sm btn-warning ms-1" data-bs-toggle="tooltip" title="{{ t('echo.portal.admin.identity.import_admin_tooltip') }}"><i class="bi bi-person-badge-fill"></i> {{ t('echo.portal.admin.identity.import_admin_btn') }}</button></form></div></div><table class="table table-sm table-dark table-hover mb-0"><thead><tr><th>{{ t('echo.portal.admin.identity.th_email') }}</th><th>{{ t('echo.portal.admin.identity.th_status') }}</th><th class="text-end">{{ t('echo.portal.admin.identity.th_actions') }}</th></tr></thead><tbody id="auth-users-list"></tbody></table></div><div class="tab-pane fade" id="ssoSessionsPane" role="tabpanel"><div class="d-flex justify-content-between align-items-center mb-2 mt-1"><h6 class="mb-0 text-warning"><i class="bi bi-shield-check"></i> {{ t('echo.portal.admin.identity.active_sessions_title') }}</h6><button class="btn btn-sm btn-outline-danger" onclick="revokeAllAuthSessions()" title="{{ t('echo.portal.admin.identity.global_purge_tooltip') }}"><i class="bi bi-shield-x"></i> {{ t('echo.portal.admin.identity.global_purge_btn') }}</button></div><table class="table table-sm table-dark table-hover mb-0"><thead><tr><th>{{ t('echo.portal.admin.identity.th_account_id') }}</th><th>{{ t('echo.portal.admin.identity.th_device_browser') }}</th><th>{{ t('echo.portal.admin.identity.th_ip_location') }}</th><th>{{ t('echo.portal.admin.identity.th_dates') }}</th><th class="text-end">{{ t('echo.portal.admin.identity.th_actions') }}</th></tr></thead><tbody id="auth-sessions-list"><tr><td colspan="5" class="text-center text-muted">{{ t('echo.portal.admin.js.bw_loading') }}</td></tr></tbody></table></div></div></div></div>
                    </div>

                    <div class="tab-pane fade" id="v-pills-maint" role="tabpanel">
                        <div class="card border-info mb-3"><div class="card-header text-info"><i class="bi bi-scissors"></i> {{ t('echo.portal.admin.maint.card_title') }}</div><div class="card-body small">
                            <form action="/settings/maintenance" method="post" class="mb-3"><div class="row g-2 mb-2"><div class="col-12"><label class="x-small text-muted">{{ t('echo.portal.admin.maint.ttl_heading') }}</label></div><div class="col text-center"><label class="x-small text-secondary mb-1">{{ t('echo.portal.admin.maint.ttl_lvl1') }}</label><input type="number" name="ttl_lvl1" min="0" class="form-control form-control-sm text-center" value="{{maint.memory_ttl.lvl1}}" title="{{ t('echo.portal.admin.maint.ttl_lvl1_tooltip') }}"></div><div class="col text-center"><label class="x-small text-secondary mb-1">{{ t('echo.portal.admin.maint.ttl_lvl2') }}</label><input type="number" name="ttl_lvl2" min="0" class="form-control form-control-sm text-center" value="{{maint.memory_ttl.lvl2}}" title="Lv2"></div><div class="col text-center"><label class="x-small text-secondary mb-1">{{ t('echo.portal.admin.maint.ttl_lvl3') }}</label><input type="number" name="ttl_lvl3" min="0" class="form-control form-control-sm text-center" value="{{maint.memory_ttl.lvl3}}" title="Lv3"></div><div class="col text-center"><label class="x-small text-secondary mb-1">{{ t('echo.portal.admin.maint.ttl_lvl4') }}</label><input type="number" name="ttl_lvl4" min="0" class="form-control form-control-sm text-center" value="{{maint.memory_ttl.lvl4}}" title="Lv4"></div><div class="col text-center"><label class="x-small text-secondary mb-1">{{ t('echo.portal.admin.maint.ttl_lvl5') }}</label><input type="number" name="ttl_lvl5" min="0" class="form-control form-control-sm text-center" value="{{maint.memory_ttl.lvl5}}" title="{{ t('echo.portal.admin.maint.ttl_lvl5_tooltip') }}"></div></div><div class="form-check form-switch mb-2"><input class="form-check-input" type="checkbox" name="exempt_styles_ttl" id="sw_exempt_styles_ttl" {{ 'checked' if maint.get('exempt_styles_ttl', True) }}><label class="form-check-label x-small" for="sw_exempt_styles_ttl" data-bs-toggle="tooltip" title="{{ t('echo.portal.admin.maint.exempt_styles_ttl_tooltip') }}">{{ t('echo.portal.admin.maint.exempt_styles_ttl_label') }}</label></div><div class="d-flex justify-content-between align-items-end"><label class="x-small fw-bold text-light mt-2">{{ t('echo.portal.admin.maint.cycle_hour_label') }}</label></div><div id="maint-sync-warning" class="alert alert-dark x-small py-1 mb-2 mt-1 border border-secondary text-muted" style="display: none;"><i class="bi bi-info-circle text-info"></i> {{ t('echo.portal.admin.maint.hour_synced_warning') }}</div><input type="time" name="cleanup_hour" id="cleanup_hour_input" class="form-control form-control-sm mb-2" value="{{maint.cleanup_hour}}"><div class="row g-2 mb-2"><div class="col-12"><label class="x-small text-muted">{{ t('echo.portal.admin.maint.consol_heading') }}</label></div><div class="col-6"><label class="x-small text-secondary mb-1">{{ t('echo.portal.admin.maint.consol_threshold') }}</label><input type="number" name="consol_threshold" class="form-control form-control-sm text-center" value="{{maint.consolidation.trigger_threshold}}" title="{{ t('echo.portal.admin.maint.consol_threshold_tooltip') }}" min="3" max="50"></div><div class="col-6"><label class="x-small text-secondary mb-1">{{ t('echo.portal.admin.maint.consol_min_cluster') }}</label><input type="number" name="consol_min_cluster" class="form-control form-control-sm text-center" value="{{maint.consolidation.min_cluster_size}}" title="{{ t('echo.portal.admin.maint.consol_min_cluster_tooltip') }}" min="2" max="10"></div><div class="col-12 mt-1"><label class="x-small text-secondary mb-1">{{ t('echo.portal.admin.maint.consol_similarity') }}</label><input type="number" name="consol_similarity" class="form-control form-control-sm text-center" value="{{maint.consolidation.similarity_threshold}}" title="{{ t('echo.portal.admin.maint.consol_similarity_tooltip') }}" min="0.4" max="0.99" step="0.05"></div></div><div class="form-check form-switch mb-1"><input class="form-check-input" type="checkbox" name="purge_orphaned_chats" id="sw_purge_chats" {{ 'checked' if maint.purge_orphaned_chats }}><label class="form-check-label x-small" for="sw_purge_chats" data-bs-toggle="tooltip" title="{{ t('echo.portal.admin.maint.purge_chats_tooltip') }}">{{ t('echo.portal.admin.maint.purge_chats_label') }}</label></div><div class="form-check form-switch mb-1"><input class="form-check-input" type="checkbox" name="purge_dead_branches" id="sw_purge_branches" {{ 'checked' if maint.get('purge_dead_branches', True) }}><label class="form-check-label x-small" for="sw_purge_branches" data-bs-toggle="tooltip" title="{{ t('echo.portal.admin.maint.purge_branches_tooltip') }}">{{ t('echo.portal.admin.maint.purge_branches_label') }}</label></div><div class="form-check form-switch mb-2"><input class="form-check-input" type="checkbox" name="purge_orphaned_users" id="sw_purge_users" {{ 'checked' if maint.purge_orphaned_users }}><label class="form-check-label x-small" for="sw_purge_users" data-bs-toggle="tooltip" title="{{ t('echo.portal.admin.maint.purge_users_tooltip') }}">{{ t('echo.portal.admin.maint.purge_users_label') }}</label></div>{% set obs_profile = (maint.get('observability') or {}).get('profile', 'economic') %}<div class="mb-2"><label class="x-small text-muted mb-1" for="observability_profile_select">{{ t('echo.portal.admin.maint.obs_profile_label') }}</label><select name="observability_profile" id="observability_profile_select" class="form-select form-select-sm bg-dark text-light border-secondary"><option value="economic" {{ 'selected' if obs_profile == 'economic' }}>{{ t('echo.portal.admin.maint.obs_profile_economic') }}</option><option value="standard" {{ 'selected' if obs_profile == 'standard' }}>{{ t('echo.portal.admin.maint.obs_profile_standard') }}</option><option value="compliance" {{ 'selected' if obs_profile == 'compliance' }}>{{ t('echo.portal.admin.maint.obs_profile_compliance') }}</option></select></div><div class="d-flex gap-2"><button type="submit" name="submit_action" value="save" class="btn btn-sm btn-info w-100">{{ t('echo.portal.admin.maint.btn_schedule') }}</button><button type="submit" name="submit_action" value="run" id="btn-run-pruning" class="btn btn-sm btn-outline-info w-100">{{ t('echo.portal.admin.maint.btn_run_now') }}</button></div></form><hr><p class="m-0 mb-1">{{ t('echo.portal.admin.maint.transit_label') }} <b>{{ storage_stats.uploads.size_fmt }}</b></p><button class="btn btn-sm btn-outline-secondary w-100" data-bs-toggle="collapse" data-bs-target="#historyLog" onclick="refreshMaintHistory()"><i class="bi bi-journal-text"></i> {{ t('echo.portal.admin.maint.btn_show_logs') }}</button><form action="/action/consolidate" method="post" class="mt-2"><button id="btn-consolidate" class="btn btn-outline-warning btn-sm w-100" title="{{ t('echo.portal.admin.maint.btn_consolidate_tooltip') }}">🧬 {{ t('echo.portal.admin.maint.btn_consolidate') }}</button></form><form action="/action/docker_prune" method="post" onsubmit="return confirm({{ t('echo.portal.admin.maint.docker_prune_confirm') | tojson }}) && (showLoader(window.ECHO_I18N.purging_in_progress || 'Purging...'), true)"><button class="btn btn-outline-danger btn-sm w-100 mt-1" title="{{ t('echo.portal.admin.maint.btn_docker_prune_tooltip') }}">🔥 {{ t('echo.portal.admin.maint.btn_docker_prune') }}</button></form><div class="collapse mt-3" id="historyLog"><div class="bg-dark p-2 rounded border border-secondary" style="max-height: 440px; overflow-y: auto;"><h6 class="x-small text-uppercase text-muted border-bottom border-secondary pb-1">{{ t('echo.portal.admin.maint.history_1y') }}</h6><div id="historyLogList">{% for entry in history %}<div class="mb-2 pb-1 border-bottom border-secondary last-child-border-0"><span class="x-small text-info">{{ entry.timestamp }}</span><br><span style="font-size: 0.75rem;">{{ entry.report | safe }}</span></div>{% endfor %}{% if not history %}<span class="x-small text-muted">{{ t('echo.portal.admin.js.no_log') }}</span>{% endif %}</div></div></div>
                        </div></div>
                        <div class="card border-secondary mb-3" id="observabilityCard" data-label-otel-on="{{ t('echo.portal.admin.maint.obs_otel_on') }}" data-label-otel-off="{{ t('echo.portal.admin.maint.obs_otel_off') }}" data-label-verify-ok="{{ t('echo.portal.admin.maint.obs_verify_ok') }}" data-label-verify-fail="{{ t('echo.portal.admin.maint.obs_verify_fail') }}"><div class="card-header text-light d-flex justify-content-between align-items-center py-2"><span class="small"><i class="bi bi-activity text-info"></i> {{ t('echo.portal.admin.maint.obs_card_title') }}</span><button type="button" class="btn btn-sm btn-outline-info py-0 px-2" onclick="refreshObservabilityStatus()" title="{{ t('echo.portal.admin.maint.obs_refresh_title') }}"><i class="bi bi-arrow-repeat"></i></button></div><div class="card-body small py-2"><div class="d-flex flex-wrap justify-content-between align-items-center gap-2 mb-2"><span class="x-small text-muted">{{ t('echo.portal.admin.maint.obs_otel_label') }}: <span id="obsOtelStatus" class="badge bg-secondary">-</span></span><span id="obsAuditVerifyResult" class="badge bg-secondary"></span></div><div class="row g-2 text-center mb-2"><div class="col-4"><div class="p-1 rounded bg-dark border border-secondary"><div class="x-small text-muted">telemetry.db</div><div id="obsTelSize" class="fw-bold small">-</div></div></div><div class="col-4"><div class="p-1 rounded bg-dark border border-secondary"><div class="x-small text-muted">audit.db</div><div id="obsAudSize" class="fw-bold small">-</div></div></div><div class="col-4"><div class="p-1 rounded bg-dark border border-secondary"><div class="x-small text-muted">debug_logs/</div><div id="obsLogsSize" class="fw-bold small">-</div></div></div></div><div class="d-flex gap-2"><button type="button" class="btn btn-sm btn-outline-warning w-100" onclick="verifyAuditChain()"><i class="bi bi-shield-check"></i> {{ t('echo.portal.admin.maint.obs_btn_verify') }}</button><a href="/api/observability/export-audit" class="btn btn-sm btn-outline-secondary w-100"><i class="bi bi-download"></i> {{ t('echo.portal.admin.maint.obs_btn_export') }}</a></div></div></div>
                    </div>

                    <div class="tab-pane fade" id="v-pills-backup" role="tabpanel">
                        <div class="row">
                            <div class="col-md-6 mb-3">
                                <div class="card h-100"><div class="card-header d-flex justify-content-between align-items-center"><span><i class="bi bi-hdd-network"></i> {{ t('echo.portal.admin.backup.card_title') }} <span class="badge bg-secondary ms-1" data-bs-toggle="tooltip" title="{{ t('echo.portal.admin.backup.size_tooltip') }}">{{ storage_stats.backup_size }}</span></span><div class="btn-group"><button class="btn btn-sm btn-outline-secondary" onclick="refreshBackups(); refreshMaintHistory();" title="{{ t('echo.portal.admin.backup.refresh_tooltip') }}"><i class="bi bi-arrow-repeat"></i></button><button type="button" class="btn btn-sm btn-outline-info" data-bs-toggle="modal" data-bs-target="#uploadBackupModal" title="{{ t('echo.portal.admin.backup.upload_tooltip') }}"><i class="bi bi-upload"></i></button><form action="/action/backup" method="post"><button id="btn-manual-backup" class="btn btn-sm btn-success" title="{{ t('echo.portal.admin.backup.manual_tooltip') }}">+</button></form></div></div><div class="p-0"><table class="table table-sm mb-0"><thead><tr><th class="ps-3">{{ t('echo.portal.admin.backup.th_file') }}</th><th>{{ t('echo.portal.admin.backup.th_date') }}</th><th>{{ t('echo.portal.admin.backup.th_size') }}</th><th class="text-end pe-3">{{ t('echo.portal.admin.backup.th_action') }}</th></tr></thead><tbody id="backup-rows"></tbody></table></div></div>
                            </div>
                            <div class="col-md-6 mb-3">
                                <div class="card h-100 border-success"><div class="card-header text-success"><i class="bi bi-calendar-check"></i> {{ t('echo.portal.admin.backup.schedule_title') }}</div><div class="card-body small"><form action="/settings" method="post" class="mb-2"><div class="form-check form-switch"><input class="form-check-input" type="checkbox" name="auto_backup" {% if settings.auto_backup %}checked{% endif %}> {{ t('echo.portal.admin.backup.auto_backup') }}</div><div class="row g-2 mt-1"><div class="col-6"><label class="x-small">{{ t('echo.portal.admin.backup.interval_days') }}</label><input type="number" name="interval_days" class="form-control form-control-sm" value="{{settings.interval_days}}"></div><div class="col-6"><label class="x-small">{{ t('echo.portal.admin.backup.hour') }}</label><input type="time" name="backup_time" class="form-control form-control-sm" value="{{settings.backup_time}}"></div></div><div class="input-group mt-2"><select name="cleanup_mode" class="form-select form-select-sm"><option value="count" {% if settings.cleanup_mode == 'count' %}selected{% endif %}>{{ t('echo.portal.admin.backup.keep_count') }}</option><option value="days" {% if settings.cleanup_mode == 'days' %}selected{% endif %}>{{ t('echo.portal.admin.backup.max_days') }}</option></select><input type="number" name="cleanup_value" class="form-control form-control-sm" value="{{settings.cleanup_value}}"></div><button class="btn btn-sm btn-primary w-100 mt-2">{{ t('echo.portal.admin.backup.save_local_btn') }}</button></form><button class="btn btn-sm btn-outline-info w-100" data-bs-toggle="modal" data-bs-target="#extBackupModal"><i class="bi bi-cloud-upload"></i> {{ t('echo.portal.admin.backup.ext_btn') }}</button></div></div>
                            </div>
                        </div>
                        <div class="card border-secondary mb-3"><div class="card-header d-flex justify-content-between align-items-center py-2"><span class="small text-info"><i class="bi bi-journal-check"></i> {{ t('echo.portal.admin.backup.ops_journal_title') }}</span><button class="btn btn-sm btn-outline-secondary py-0" onclick="refreshMaintHistory()"><i class="bi bi-arrow-repeat"></i></button></div><div class="card-body p-2 bg-dark" style="max-height: 440px; overflow-y: auto;"><div id="backupHistoryList">{% for entry in history %}<div class="mb-2 pb-1 border-bottom border-secondary last-child-border-0"><span class="x-small text-info">{{ entry.timestamp }}</span><br><span style="font-size: 0.75rem;">{{ entry.report | safe }}</span></div>{% endfor %}{% if not history %}<span class="x-small text-muted">{{ t('echo.portal.admin.js.no_log') }}</span>{% endif %}</div></div></div>
                    </div>

                    <div class="tab-pane fade" id="v-pills-security" role="tabpanel">
                        <div class="card border-warning mb-3"><div class="card-header text-warning"><i class="bi bi-shield-lock"></i> {{ t('echo.portal.admin.security.card_title') }}</div><div class="card-body small"><div class="p-2 mb-3 rounded border border-warning bg-dark"><div class="d-flex justify-content-between align-items-center mb-1"><span class="fw-bold text-warning"><i class="bi bi-key-fill"></i> {{ t('echo.portal.admin.security.backup_key_title') }}</span>{% if secrets_meta.has_backup_key %}<span class="badge bg-success-subtle text-success border border-success font-monospace">{{ t('echo.portal.admin.security.key_active') }} · sha256:{{ secrets_meta.backup_key_fp }}</span>{% else %}<span class="badge bg-danger">{{ t('echo.portal.admin.security.key_missing') }}</span>{% endif %}</div><div class="alert alert-warning py-1 px-2 mb-2 x-small text-warning bg-transparent border-warning-subtle"><i class="bi bi-exclamation-triangle-fill"></i> {{ t('echo.portal.admin.security.backup_key_warning') }}</div><button type="button" class="btn btn-sm btn-warning w-100 fw-bold" onclick="copySecret('backup_key', this)" {% if not secrets_meta.has_backup_key %}disabled{% endif %}><i class="bi bi-clipboard"></i> {{ t('echo.portal.admin.security.copy_backup_key') }}</button></div><button type="button" class="btn btn-sm btn-outline-warning w-100 mb-2" onclick="copySecret('admin_password', this)" data-bs-toggle="tooltip" title="{{ t('echo.portal.admin.security.copy_admin_pwd_tooltip') }}" {% if not secrets_meta.has_admin_pwd %}disabled{% endif %}><i class="bi bi-clipboard"></i> {{ t('echo.portal.admin.security.copy_admin_pwd') }}</button><button class="btn btn-sm btn-outline-danger w-100 mb-2" id="btn-bunkerweb" data-bs-toggle="modal" data-bs-target="#bunkerwebModal" disabled>🛡️ {{ t('echo.portal.admin.security.waf_btn') }}</button><button class="btn btn-sm btn-outline-secondary w-100 mb-2" data-bs-toggle="collapse" data-bs-target="#ssh">{{ t('echo.portal.admin.security.change_sys_pwd') }}</button><div class="collapse mt-2" id="ssh"><form action="/action/security/passwd" method="post" class="bg-dark p-2 rounded"><input type="password" name="current_password" class="form-control form-control-sm mb-1" placeholder="{{ t('echo.portal.admin.security.current_pwd') }}"><input type="password" name="new_password" class="form-control form-control-sm mb-1" placeholder="{{ t('echo.portal.admin.security.new_pwd') }}"><input type="password" name="confirm_password" class="form-control form-control-sm mb-1" placeholder="{{ t('echo.portal.admin.security.confirm_pwd') }}"><button class="btn btn-sm btn-warning w-100">{{ t('echo.portal.admin.security.validate_btn') }}</button></form></div></div></div>
                    </div>

                    <div class="tab-pane fade" id="v-pills-docker" role="tabpanel">
                        <div class="card border-secondary mb-3"><div class="card-header d-flex flex-column gap-2"><div class="d-flex justify-content-between align-items-center"><span><i class="bi bi-box"></i> {{ t('echo.portal.admin.docker.card_title') }}</span><button class="btn btn-sm btn-link text-secondary p-0" onclick="refreshContainers()"><i class="bi bi-arrow-repeat"></i></button></div><div class="d-flex gap-2"><select id="docker-sort-by" class="form-select form-select-sm bg-dark text-white border-secondary" onchange="renderContainers()"><option value="name">{{ t('echo.portal.admin.docker.sort_name') }}</option><option value="cpu">{{ t('echo.portal.admin.js.cpu_label') }}</option><option value="ram">{{ t('echo.portal.admin.js.ram_label') }}</option><option value="size">{{ t('echo.portal.admin.js.size_label') }}</option><option value="volumes">{{ t('echo.portal.admin.docker.sort_volumes') }}</option><option value="started_at">{{ t('echo.portal.admin.docker.sort_started') }}</option></select><select id="docker-sort-order" class="form-select form-select-sm bg-dark text-white border-secondary" style="width: 80px;" onchange="renderContainers()"><option value="asc">{{ t('echo.portal.admin.docker.order_asc') }}</option><option value="desc">{{ t('echo.portal.admin.docker.order_desc') }}</option></select></div></div><div class="card-body p-0" style="height: 75vh; overflow-y: auto;"><ul class="list-group list-group-flush mb-0" id="container-list"></ul></div></div>
                    </div>

                </div>
            </div>
        </div>
        
        <!-- Modal Externalisation -->
        <div class="modal fade" id="extBackupModal" tabindex="-1"><div class="modal-dialog modal-lg"><div class="modal-content bg-dark text-light"><div class="modal-header border-secondary"><h5 class="modal-title"><i class="bi bi-cloud-arrow-up"></i> {{ t('echo.portal.admin.ext.modal_title') }}</h5><button type="button" class="btn-close btn-close-white" data-bs-dismiss="modal"></button></div><form action="/settings/external_backup" method="post"><div class="modal-body"><div class="mb-3"><label class="form-label text-info">{{ t('echo.portal.admin.ext.active_mode') }}</label><select name="ext_mode" class="form-select bg-dark text-light border-secondary"><option value="local" {% if settings.ext_mode == 'local' %}selected{% endif %}>{{ t('echo.portal.admin.ext.mode_local') }}</option><option value="sftp" {% if settings.ext_mode == 'sftp' %}selected{% endif %}>{{ t('echo.portal.admin.ext.mode_sftp') }}</option><option value="rclone" {% if settings.ext_mode == 'rclone' %}selected{% endif %}>{{ t('echo.portal.admin.ext.mode_rclone') }}</option></select></div><hr class="border-secondary"><div class="row"><div class="col-md-6"><h6 class="text-warning">{{ t('echo.portal.admin.ext.sftp_heading') }}</h6><div class="mb-2"><input type="text" name="sftp_host" class="form-control form-control-sm bg-dark text-light border-secondary" placeholder="{{ t('echo.portal.admin.ext.sftp_host_ph') }}" value="{{settings.sftp_host}}"></div><div class="mb-2"><input type="text" name="sftp_port" class="form-control form-control-sm bg-dark text-light border-secondary" placeholder="{{ t('echo.portal.admin.ext.sftp_port_ph') }}" value="{{settings.sftp_port}}"></div><div class="mb-2"><input type="text" name="sftp_user" class="form-control form-control-sm bg-dark text-light border-secondary" placeholder="{{ t('echo.portal.admin.ext.sftp_user_ph') }}" value="{{settings.sftp_user}}"></div><div class="mb-2"><input type="password" name="sftp_pass" autocomplete="new-password" class="form-control form-control-sm bg-dark text-light border-secondary" placeholder="{{ t('echo.portal.admin.ext.sftp_pass_saved_ph') if has_sftp_pass else t('echo.portal.admin.ext.sftp_pass_ph') }}" value=""></div><div class="mb-2"><input type="text" name="sftp_path" class="form-control form-control-sm bg-dark text-light border-secondary" placeholder="{{ t('echo.portal.admin.ext.sftp_path_ph') }}" value="{{settings.sftp_path}}"></div></div><div class="col-md-6"><h6 class="text-primary">{{ t('echo.portal.admin.ext.rclone_heading') }}</h6><div class="mb-2 d-flex gap-2"><select id="rcloneRemoteSelect" name="rclone_remote_name" class="form-select form-select-sm bg-dark text-light border-secondary"><option value="">{{ t('echo.portal.admin.ext.rclone_select_ph') }}</option>{% for r in rclone_remotes %}<option value="{{ r }}" {% if settings.rclone_remote and settings.rclone_remote.split(':')[0] == r %}selected{% endif %}>{{ r }}</option>{% endfor %}</select><button type="button" class="btn btn-sm btn-outline-primary text-nowrap" data-bs-toggle="modal" data-bs-target="#rcloneWizardModal">➕ {{ t('echo.portal.admin.ext.rclone_add_btn') }}</button><button type="button" class="btn btn-sm btn-outline-danger text-nowrap" onclick="deleteRcloneProfile()" title="{{ t('echo.portal.admin.ext.rclone_delete_tooltip') }}">✕</button></div><div class="mb-2"><input type="text" name="rclone_subpath" class="form-control form-control-sm bg-dark text-light border-secondary" placeholder="{{ t('echo.portal.admin.ext.rclone_subpath_ph') }}" value="{{settings.rclone_remote.split(':')[1] if ':' in settings.rclone_remote else ''}}"></div><small class="text-muted d-block" style="font-size:0.75rem;">{{ t('echo.portal.admin.ext.rclone_oauth_note') }}</small></div></div><hr class="border-secondary"><h6 class="text-danger">{{ t('echo.portal.admin.ext.cleanup_heading') }}</h6><div class="input-group mt-2 w-75"><select name="ext_cleanup_mode" class="form-select form-select-sm bg-dark text-light border-secondary"><option value="count" {% if settings.ext_cleanup_mode == 'count' %}selected{% endif %}>{{ t('echo.portal.admin.backup.keep_count') }}</option><option value="days" {% if settings.ext_cleanup_mode == 'days' %}selected{% endif %}>{{ t('echo.portal.admin.backup.max_days') }}</option></select><input type="number" name="ext_cleanup_value" class="form-control form-control-sm bg-dark text-light border-secondary" value="{{settings.ext_cleanup_value}}"></div><small class="text-muted d-block mt-1">{{ t('echo.portal.admin.ext.cleanup_note') }}</small></div><div class="modal-footer border-secondary"><button type="submit" class="btn btn-success">{{ t('echo.portal.admin.ext.save_btn') }}</button></div></form></div></div></div>
        
        <!-- Modal Wizard Rclone -->
        <div class="modal fade" id="rcloneWizardModal" tabindex="-1" style="background: rgba(0,0,0,0.8);"><div class="modal-dialog modal-lg"><div class="modal-content bg-dark text-light border-primary"><div class="modal-header border-secondary"><h5 class="modal-title text-primary"><i class="bi bi-magic"></i> {{ t('echo.portal.admin.rclone.modal_title') }}</h5><button type="button" class="btn-close btn-close-white" data-bs-dismiss="modal"></button></div><form action="/action/rclone/create" method="post" enctype="multipart/form-data" autocomplete="off" onsubmit="showLoader(window.ECHO_I18N.creating_cloud_profile || '...')"><div class="modal-body"><div class="row mb-3"><div class="col-md-6"><label class="form-label x-small" data-bs-toggle="tooltip" title="{{ t('echo.portal.admin.rclone.name_tooltip') }}">{{ t('echo.portal.admin.rclone.name_label') }} <i class="bi bi-info-circle"></i></label><input type="text" name="remote_name" class="form-control form-control-sm bg-dark text-light border-secondary" placeholder="{{ t('echo.portal.admin.rclone.name_ph') }}" required pattern="[a-zA-Z0-9_\\-]+"></div><div class="col-md-6"><label class="form-label x-small" data-bs-toggle="tooltip" title="{{ t('echo.portal.admin.rclone.provider_tooltip') }}">{{ t('echo.portal.admin.rclone.provider_label') }} <i class="bi bi-info-circle"></i></label><select id="wizardProvider" name="provider" class="form-select form-select-sm bg-dark text-light border-secondary" onchange="toggleWizardFields()"><option value="drive">Google Drive</option><option value="s3">{{ t('echo.portal.admin.rclone.provider_s3') }}</option><option value="webdav">{{ t('echo.portal.admin.rclone.provider_webdav') }}</option></select></div></div><hr class="border-secondary">
        
        <!-- Section S3 -->
        <div id="wiz_s3" style="display:none;"><div class="row g-2 mb-2"><div class="col-md-6"><label class="x-small" data-bs-toggle="tooltip" title="{{ t('echo.portal.admin.rclone.s3_provider_tooltip') }}">Provider <i class="bi bi-info-circle"></i></label><select name="s3_provider" class="form-select form-select-sm bg-dark text-light border-secondary"><option value="AWS">Amazon S3</option><option value="Cloudflare">Cloudflare R2</option><option value="Backblaze">Backblaze B2</option><option value="Other">{{ t('echo.portal.admin.rclone.s3_other') }}</option></select></div><div class="col-md-6"><label class="x-small" data-bs-toggle="tooltip" title="{{ t('echo.portal.admin.rclone.s3_region_tooltip') }}">{{ t('echo.portal.admin.rclone.s3_region_label') }} <i class="bi bi-info-circle"></i></label><input type="text" name="s3_region" class="form-control form-control-sm bg-dark text-light border-secondary" placeholder="{{ t('echo.portal.admin.rclone.s3_region_ph') }}"></div><div class="col-md-6"><label class="x-small" data-bs-toggle="tooltip" title="{{ t('echo.portal.admin.rclone.s3_ak_tooltip') }}">Access Key ID <i class="bi bi-info-circle"></i></label><input type="text" name="s3_access_key" class="form-control form-control-sm bg-dark text-light border-secondary" placeholder="AKIAIOSFODNN7EXAMPLE"></div><div class="col-md-6"><label class="x-small" data-bs-toggle="tooltip" title="{{ t('echo.portal.admin.rclone.s3_sk_tooltip') }}">Secret Access Key <i class="bi bi-info-circle"></i></label><input type="password" name="s3_secret_key" autocomplete="new-password" class="form-control form-control-sm bg-dark text-light border-secondary" placeholder="wJalrXUtnFEMI/K7MDENG/bPxRfi"></div><div class="col-md-12 mt-2"><label class="x-small" data-bs-toggle="tooltip" title="{{ t('echo.portal.admin.rclone.s3_endpoint_tooltip') }}">Endpoint URL <i class="bi bi-info-circle"></i></label><input type="text" name="s3_endpoint" class="form-control form-control-sm bg-dark text-light border-secondary" placeholder="https://s3.eu-west-1.amazonaws.com"></div></div></div>
        
        <!-- Section WebDAV -->
        <div id="wiz_webdav" style="display:none;"><div class="row g-2 mb-2"><div class="col-md-8"><label class="x-small" data-bs-toggle="tooltip" title="{{ t('echo.portal.admin.rclone.webdav_url_tooltip') }}">{{ t('echo.portal.admin.rclone.webdav_url_label') }} <i class="bi bi-info-circle"></i></label><input type="text" name="webdav_url" autocomplete="off" class="form-control form-control-sm bg-dark text-light border-secondary" placeholder="https://nextcloud.example.com/remote.php/webdav/"></div><div class="col-md-4"><label class="x-small" data-bs-toggle="tooltip" title="{{ t('echo.portal.admin.rclone.webdav_vendor_tooltip') }}">{{ t('echo.portal.admin.rclone.webdav_vendor_label') }} <i class="bi bi-info-circle"></i></label><select name="webdav_vendor" class="form-select form-select-sm bg-dark text-light border-secondary"><option value="nextcloud">Nextcloud</option><option value="owncloud">Owncloud</option><option value="other" selected>{{ t('echo.portal.admin.rclone.webdav_other') }}</option></select></div><div class="col-md-6"><label class="x-small" data-bs-toggle="tooltip" title="{{ t('echo.portal.admin.rclone.webdav_user_tooltip') }}">{{ t('echo.portal.admin.rclone.webdav_user_label') }} <i class="bi bi-info-circle"></i></label><input type="text" name="webdav_user" autocomplete="off" class="form-control form-control-sm bg-dark text-light border-secondary" placeholder="user@example.com"></div><div class="col-md-6"><label class="x-small" data-bs-toggle="tooltip" title="{{ t('echo.portal.admin.rclone.webdav_pass_tooltip') }}">{{ t('echo.portal.admin.rclone.webdav_pass_label') }} <i class="bi bi-info-circle"></i></label><input type="password" name="webdav_pass" autocomplete="new-password" class="form-control form-control-sm bg-dark text-light border-secondary" placeholder="{{ t('echo.portal.admin.rclone.webdav_pass_ph') }}"></div></div></div>
        
        
        <!-- Section Google Drive -->
        <div id="wiz_drive" style="display:block;">
            <ul class="nav nav-pills nav-fill mb-3" id="gdriveTabs" role="tablist">
                <li class="nav-item" role="presentation"><button class="nav-link active py-1 x-small" data-bs-toggle="pill" data-bs-target="#gdriveToken" type="button" role="tab">{{ t('echo.portal.admin.rclone.gdrive_tab1') }}</button></li>
                <li class="nav-item" role="presentation"><button class="nav-link py-1 x-small" data-bs-toggle="pill" data-bs-target="#gdriveJson" type="button" role="tab">{{ t('echo.portal.admin.rclone.gdrive_tab2') }}</button></li>
            </ul>
            <div class="tab-content">
                <div class="tab-pane fade show active" id="gdriveToken" role="tabpanel">
                    <div class="alert alert-dark border-secondary p-2 small mb-2 text-muted">
                        <i class="bi bi-info-circle text-info"></i> {{ t('echo.portal.admin.rclone.gdrive_intro') }}<br>
                        1. {{ t('echo.portal.admin.rclone.gdrive_step1') }} <a href="https://rclone.org/downloads/" target="_blank" class="text-primary">{{ t('echo.portal.admin.rclone.gdrive_official_link') }}</a><br>
                        2. {{ t('echo.portal.admin.rclone.gdrive_step2') }} <code class="text-warning">rclone authorize "drive"</code><br>
                        3. {{ t('echo.portal.admin.rclone.gdrive_step3') }}<br>
                        4. {{ t('echo.portal.admin.rclone.gdrive_step4') }}
                    </div>
                    <label class="x-small text-primary">{{ t('echo.portal.admin.rclone.gdrive_token_label') }}</label>
                    <textarea name="drive_token" class="form-control form-control-sm bg-dark text-light border-primary" rows="4" placeholder='{"access_token":"ya29.a0A...","token_type":"Bearer","refresh_token":"1//0f..."}'></textarea>
                </div>
                <div class="tab-pane fade" id="gdriveJson" role="tabpanel">
                    <div class="alert alert-dark border-secondary p-2 small mb-2 text-muted">
                        <i class="bi bi-shield-check text-success"></i> {{ t('echo.portal.admin.rclone.gdrive_sa_note') }}
                    </div>
                    <label class="x-small text-primary">{{ t('echo.portal.admin.rclone.gdrive_sa_file_label') }}</label>
                    <input type="file" name="drive_sa_file" class="form-control form-control-sm bg-dark text-light border-primary mb-2" accept=".json">
                    <label class="x-small text-primary">{{ t('echo.portal.admin.rclone.gdrive_sa_folder_label') }}</label>
                    <input type="text" name="drive_root_folder_id" class="form-control form-control-sm bg-dark text-light border-secondary" placeholder="ex: 1A2b3C4d5E6f7G8h9I0j...">
                </div>
            </div>
        </div>
        
        </div><div class="modal-footer border-secondary"><button type="button" class="btn btn-secondary" data-bs-dismiss="modal">{{ t('echo.portal.admin.common.cancel') }}</button><button type="submit" class="btn btn-primary">{{ t('echo.portal.admin.rclone.generate_btn') }}</button></div></form></div></div></div>
        
        <!-- Modal Auth Settings -->
        <div class="modal fade" id="authSettingsModal" tabindex="-1">
            <div class="modal-dialog modal-lg">
                <div class="modal-content bg-dark text-light">
                    <div class="modal-header border-secondary">
                        <h5 class="modal-title text-primary"><i class="bi bi-shield-lock"></i> {{ t('echo.portal.admin.sso_cfg.modal_title') }}</h5>
                        <button type="button" class="btn-close btn-close-white" data-bs-dismiss="modal"></button>
                    </div>
                    <form action="/action/auth/settings" method="post">
                        <div class="modal-body">
                            <h6 class="text-warning">{{ t('echo.portal.admin.sso_cfg.pwd_complexity') }}</h6>
                            <div class="row g-2 mb-3">
                                <div class="col-md-4">
                                    <label class="form-label x-small text-muted">{{ t('echo.portal.admin.sso_cfg.min_length') }}</label>
                                    <input type="number" name="pwd_min_length" class="form-control form-control-sm bg-dark text-light border-secondary" value="{{ auth_settings.pwd_min_length }}" min="8" max="64">
                                </div>
                                <div class="col-md-8 d-flex align-items-center flex-wrap gap-3 mt-4">
                                    <div class="form-check form-switch"><input class="form-check-input" type="checkbox" name="pwd_require_upper" id="reqUp" {{ 'checked' if auth_settings.pwd_require_upper }}><label class="form-check-label x-small" for="reqUp">{{ t('echo.portal.admin.sso_cfg.req_upper') }}</label></div>
                                    <div class="form-check form-switch"><input class="form-check-input" type="checkbox" name="pwd_require_lower" id="reqLow" {{ 'checked' if auth_settings.pwd_require_lower }}><label class="form-check-label x-small" for="reqLow">{{ t('echo.portal.admin.sso_cfg.req_lower') }}</label></div>
                                    <div class="form-check form-switch"><input class="form-check-input" type="checkbox" name="pwd_require_digit" id="reqDig" {{ 'checked' if auth_settings.pwd_require_digit }}><label class="form-check-label x-small" for="reqDig">{{ t('echo.portal.admin.sso_cfg.req_digit') }}</label></div>
                                    <div class="form-check form-switch"><input class="form-check-input" type="checkbox" name="pwd_require_special" id="reqSpec" {{ 'checked' if auth_settings.pwd_require_special }}><label class="form-check-label x-small" for="reqSpec">{{ t('echo.portal.admin.sso_cfg.req_special') }}</label></div>
                                </div>
                            </div>
                            <hr class="border-secondary">
                            <h6 class="text-info">{{ t('echo.portal.admin.sso_cfg.expirations_heading') }}</h6>
                            <div class="row g-2">
                                <div class="col-md-3">
                                    <label class="form-label x-small text-muted" data-bs-toggle="tooltip" title="{{ t('echo.portal.admin.sso_cfg.temp_exp_tooltip') }}">{{ t('echo.portal.admin.sso_cfg.temp_exp_label') }}</label>
                                    <input type="number" name="temp_pass_hours" class="form-control form-control-sm bg-dark text-light border-secondary" value="{{ auth_settings.temp_pass_hours }}" min="0">
                                </div>
                                <div class="col-md-2">
                                    <label class="form-label x-small text-muted" data-bs-toggle="tooltip" title="{{ t('echo.portal.admin.sso_cfg.otp_tol_tooltip') }}">{{ t('echo.portal.admin.sso_cfg.otp_tol_label') }}</label>
                                    <input type="number" name="totp_tolerance" class="form-control form-control-sm bg-dark text-light border-secondary" value="{{ auth_settings.totp_tolerance }}" min="0" max="5">
                                </div>
                                <div class="col-md-3">
                                    <label class="form-label x-small text-muted" data-bs-toggle="tooltip" title="{{ t('echo.portal.admin.sso_cfg.untrusted_max_tooltip') }}">{{ t('echo.portal.admin.sso_cfg.untrusted_max_label') }}</label>
                                    <select name="untrusted_session_timeout" class="form-select form-select-sm bg-dark text-light border-secondary">
                                        <option value="1" {% if auth_settings.get('untrusted_session_timeout', 24) == 1 %}selected{% endif %}>{{ t('echo.portal.admin.sso_cfg.h1') }}</option>
                                        <option value="2" {% if auth_settings.get('untrusted_session_timeout', 24) == 2 %}selected{% endif %}>{{ t('echo.portal.admin.sso_cfg.h2') }}</option>
                                        <option value="4" {% if auth_settings.get('untrusted_session_timeout', 24) == 4 %}selected{% endif %}>{{ t('echo.portal.admin.sso_cfg.h4') }}</option>
                                        <option value="8" {% if auth_settings.get('untrusted_session_timeout', 24) == 8 %}selected{% endif %}>{{ t('echo.portal.admin.sso_cfg.h8') }}</option>
                                        <option value="12" {% if auth_settings.get('untrusted_session_timeout', 24) == 12 %}selected{% endif %}>{{ t('echo.portal.admin.sso_cfg.h12') }}</option>
                                        <option value="24" {% if auth_settings.get('untrusted_session_timeout', 24) == 24 %}selected{% endif %}>{{ t('echo.portal.admin.sso_cfg.h24') }}</option>
                                    </select>
                                </div>
                                <div class="col-md-4">
                                    <label class="form-label x-small text-muted" data-bs-toggle="tooltip" title="{{ t('echo.portal.admin.sso_cfg.trusted_max_tooltip') }}">{{ t('echo.portal.admin.sso_cfg.trusted_max_label') }}</label>
                                    <select name="session_timeout" class="form-select form-select-sm bg-dark text-light border-secondary">
                                        <option value="168" {% if auth_settings.session_timeout == 168 %}selected{% endif %}>{{ t('echo.portal.admin.sso_cfg.w1') }}</option>
                                        <option value="720" {% if auth_settings.session_timeout == 720 %}selected{% endif %}>{{ t('echo.portal.admin.sso_cfg.m1') }}</option>
                                        <option value="2160" {% if auth_settings.session_timeout == 2160 %}selected{% endif %}>{{ t('echo.portal.admin.sso_cfg.m3') }}</option>
                                        <option value="4380" {% if auth_settings.session_timeout == 4380 %}selected{% endif %}>{{ t('echo.portal.admin.sso_cfg.m6') }}</option>
                                        <option value="8760" {% if auth_settings.session_timeout == 8760 %}selected{% endif %}>{{ t('echo.portal.admin.sso_cfg.y1') }}</option>
                                        <option value="0" {% if auth_settings.session_timeout == 0 %}selected{% endif %}>{{ t('echo.portal.admin.sso_cfg.eternal') }}</option>
                                    </select>
                                </div>
                            </div>
                            <hr class="border-secondary">
                            <h6 class="text-danger">{{ t('echo.portal.admin.sso_cfg.antibruteforce_heading') }}</h6>
                            <div class="row g-2">
                                <div class="col-md-4">
                                    <label class="form-label x-small text-muted" data-bs-toggle="tooltip" title="{{ t('echo.portal.admin.sso_cfg.retry_delay_tooltip') }}">{{ t('echo.portal.admin.sso_cfg.retry_delay_label') }}</label>
                                    <select name="login_retry_delay_sec" class="form-select form-select-sm bg-dark text-light border-secondary">
                                        <option value="0" {% if auth_settings.get('login_retry_delay_sec', 5) == 0 %}selected{% endif %}>{{ t('echo.portal.admin.sso_cfg.s0') }}</option>
                                        <option value="5" {% if auth_settings.get('login_retry_delay_sec', 5) == 5 %}selected{% endif %}>{{ t('echo.portal.admin.sso_cfg.s5') }}</option>
                                        <option value="10" {% if auth_settings.get('login_retry_delay_sec', 5) == 10 %}selected{% endif %}>{{ t('echo.portal.admin.sso_cfg.s10') }}</option>
                                        <option value="20" {% if auth_settings.get('login_retry_delay_sec', 5) == 20 %}selected{% endif %}>{{ t('echo.portal.admin.sso_cfg.s20') }}</option>
                                    </select>
                                </div>
                                <div class="col-md-3">
                                    <label class="form-label x-small text-muted" data-bs-toggle="tooltip" title="{{ t('echo.portal.admin.sso_cfg.max_attempts_tooltip') }}">{{ t('echo.portal.admin.sso_cfg.max_attempts_label') }}</label>
                                    <input type="number" name="unenrolled_max_attempts" class="form-control form-control-sm bg-dark text-light border-secondary" value="{{ auth_settings.get('unenrolled_max_attempts', 5) }}" min="1" max="20">
                                </div>
                                <div class="col-md-5">
                                    <label class="form-label x-small text-muted" data-bs-toggle="tooltip" title="{{ t('echo.portal.admin.sso_cfg.lockout_tooltip') }}">{{ t('echo.portal.admin.sso_cfg.lockout_label') }}</label>
                                    <select name="unenrolled_lockout_min" class="form-select form-select-sm bg-dark text-light border-secondary">
                                        <option value="-1" {% if auth_settings.get('unenrolled_lockout_min', 10) == -1 %}selected{% endif %}>{{ t('echo.portal.admin.sso_cfg.lockout_perm') }}</option>
                                        <option value="1" {% if auth_settings.get('unenrolled_lockout_min', 10) == 1 %}selected{% endif %}>{{ t('echo.portal.admin.sso_cfg.lockout_1m') }}</option>
                                        <option value="3" {% if auth_settings.get('unenrolled_lockout_min', 10) == 3 %}selected{% endif %}>{{ t('echo.portal.admin.sso_cfg.lockout_3m') }}</option>
                                        <option value="10" {% if auth_settings.get('unenrolled_lockout_min', 10) == 10 %}selected{% endif %}>{{ t('echo.portal.admin.sso_cfg.lockout_10m') }}</option>
                                        <option value="60" {% if auth_settings.get('unenrolled_lockout_min', 10) == 60 %}selected{% endif %}>{{ t('echo.portal.admin.sso_cfg.lockout_1h') }}</option>
                                        <option value="180" {% if auth_settings.get('unenrolled_lockout_min', 10) == 180 %}selected{% endif %}>{{ t('echo.portal.admin.sso_cfg.lockout_3h') }}</option>
                                        <option value="1440" {% if auth_settings.get('unenrolled_lockout_min', 10) == 1440 %}selected{% endif %}>{{ t('echo.portal.admin.sso_cfg.lockout_24h') }}</option>
                                    </select>
                                </div>
                            </div>
                        </div>
                        <div class="modal-footer border-secondary">
                            <button type="button" class="btn btn-secondary" data-bs-dismiss="modal">{{ t('echo.portal.admin.common.cancel') }}</button>
                            <button type="submit" class="btn btn-success">{{ t('echo.portal.admin.common.save') }}</button>
                        </div>
                    </form>
                </div>
            </div>
        </div>

        <!-- Modal Import Sauvegarde -->
        <div class="modal fade" id="uploadBackupModal" tabindex="-1"><div class="modal-dialog"><div class="modal-content bg-dark text-light border-info"><div class="modal-header border-secondary"><h5 class="modal-title text-info"><i class="bi bi-upload"></i> {{ t('echo.portal.admin.upload_modal.title') }}</h5><button type="button" class="btn-close btn-close-white" data-bs-dismiss="modal"></button></div><form action="/action/backup/upload" method="post" enctype="multipart/form-data" onsubmit="showLoader(window.ECHO_I18N.uploading_archive || '...')"><div class="modal-body small"><p class="text-muted mb-2">{{ t('echo.portal.admin.upload_modal.desc') }}</p><input type="file" name="backup_file" class="form-control form-control-sm bg-dark text-light border-secondary" accept=".enc,.xz" required></div><div class="modal-footer border-secondary"><button type="button" class="btn btn-secondary btn-sm" data-bs-dismiss="modal">{{ t('echo.portal.admin.common.cancel') }}</button><button type="submit" class="btn btn-info btn-sm">{{ t('echo.portal.admin.upload_modal.submit') }}</button></div></form></div></div></div>

        <!-- Modal Restauration Fail-Closed -->
        <div class="modal fade" id="restoreBackupModal" tabindex="-1"><div class="modal-dialog"><div class="modal-content bg-dark text-light border-warning"><div class="modal-header border-secondary"><h5 class="modal-title text-warning"><i class="bi bi-arrow-counterclockwise"></i> {{ t('echo.portal.admin.restore_modal.title') }}</h5><button type="button" class="btn-close btn-close-white" data-bs-dismiss="modal"></button></div><form action="/action/restore" method="post" autocomplete="off" onsubmit="showLoader(window.ECHO_I18N.restoring_archive || '...')"><input type="hidden" name="filename" id="restore-filename"><div class="modal-body small"><div class="mb-2"><span class="text-muted">{{ t('echo.portal.admin.restore_modal.target_archive') }}</span> <code id="restore-filename-label" class="text-light"></code> <span id="restore-enc-badge" class="ms-1"></span></div><div id="restore-key-group" class="mb-3"><label for="restore-backup-key" class="form-label text-warning fw-bold">{{ t('echo.portal.admin.restore_modal.key_label') }} (<code>ECHO_BACKUP_ENCRYPTION_KEY</code>)</label><div class="input-group input-group-sm"><input type="password" name="backup_key" id="restore-backup-key" class="form-control bg-dark text-light border-warning font-monospace" placeholder="{{ t('echo.portal.admin.restore_modal.key_ph') }}" autocomplete="off"><button type="button" class="btn btn-outline-secondary" onclick="toggleRestoreKeyVis()" title="{{ t('echo.portal.admin.restore_modal.toggle_vis') }}"><i class="bi bi-eye" id="restore-eye-icon"></i></button></div><div class="form-text text-muted x-small">{{ t('echo.portal.admin.restore_modal.key_help') }}</div></div><div id="restore-legacy-warn" class="alert alert-warning py-2 px-2 x-small mb-3" style="display:none;"><i class="bi bi-exclamation-triangle-fill"></i> {{ t('echo.portal.admin.restore_modal.legacy_warn') }}</div><div class="alert alert-danger py-2 px-2 x-small mb-0"><i class="bi bi-shield-exclamation"></i> {{ t('echo.portal.admin.restore_modal.danger_warn') }}</div></div><div class="modal-footer border-secondary"><button type="button" class="btn btn-secondary btn-sm" data-bs-dismiss="modal">{{ t('echo.portal.admin.common.cancel') }}</button><button type="submit" id="btn-restore-submit" class="btn btn-warning btn-sm fw-bold">{{ t('echo.portal.admin.restore_modal.submit') }}</button></div></form></div></div></div>

        <!-- Modal BunkerWeb -->
        <div class="modal fade" id="bunkerwebModal" tabindex="-1"><div class="modal-dialog modal-xl"><div class="modal-content bg-dark text-light"><div class="modal-header border-secondary"><h5 class="modal-title text-danger"><i class="bi bi-shield-lock-fill"></i> {{ t('echo.portal.admin.bw.modal_title') }}</h5><button type="button" class="btn-close btn-close-white" data-bs-dismiss="modal"></button></div><div class="modal-body">
            <ul class="nav nav-tabs border-secondary mb-3" id="bwTabs" role="tablist">
                <li class="nav-item" role="presentation"><button class="nav-link active py-1 small" data-bs-toggle="tab" data-bs-target="#bwBan" type="button" role="tab" onclick="refreshBwListBans()">{{ t('echo.portal.admin.bw.tab_ban') }}</button></li>
                <li class="nav-item" role="presentation"><button class="nav-link py-1 small" data-bs-toggle="tab" data-bs-target="#bwLogs" type="button" role="tab" onclick="refreshBwLogs()">{{ t('echo.portal.admin.bw.tab_logs') }}</button></li>
            </ul>
            <div class="tab-content">
                <div class="tab-pane fade show active" id="bwBan" role="tabpanel">
                    <div class="row mb-2"><div class="col-md-8 offset-md-2 text-center">
                        <div class="input-group"><input type="text" id="bwIp" class="form-control bg-dark text-light border-secondary" placeholder="{{ t('echo.portal.admin.bw.ip_ph') }}"><button class="btn btn-danger" onclick="bwAction('ban')">{{ t('echo.portal.admin.bw.ban_btn') }}</button><button class="btn btn-success" onclick="bwAction('unban')">{{ t('echo.portal.admin.js.bw_unban') }}</button></div>
                        <div id="bwResult" class="small mt-1 text-warning font-monospace" style="white-space: pre-wrap; text-align: left;"></div>
                    </div></div>
                    <hr class="border-secondary mb-2 mt-1">
                    <div class="d-flex justify-content-between mb-2 align-items-center">
                        <h6 class="text-danger mb-0"><i class="bi bi-shield-x"></i> {{ t('echo.portal.admin.bw.banned_ips_title') }}</h6>
                        <button class="btn btn-sm btn-outline-secondary py-0" onclick="refreshBwListBans()"><i class="bi bi-arrow-repeat"></i></button>
                    </div>
                    <div class="bg-black p-2 rounded border border-secondary" style="height: 350px; overflow-y: auto; font-family: monospace; font-size: 0.8rem;" id="bwBansContent">{{ t('echo.portal.admin.js.bw_loading') }}</div>
                </div>
                <div class="tab-pane fade" id="bwLogs" role="tabpanel">
                    <div class="d-flex justify-content-between mb-2"><input type="text" id="bwLogSearch" class="form-control form-control-sm bg-dark text-light border-secondary w-50" placeholder="{{ t('echo.portal.admin.bw.filter_logs_ph') }}" onkeyup="filterBwLogs()"><button class="btn btn-sm btn-outline-secondary" onclick="refreshBwLogs()"><i class="bi bi-arrow-repeat"></i> {{ t('echo.portal.admin.bw.refresh_btn') }}</button></div>
                    <div class="bg-black p-2 rounded border border-secondary" style="height: 400px; overflow-y: auto; font-family: monospace; font-size: 0.8rem;" id="bwLogContent">{{ t('echo.portal.admin.js.bw_loading') }}</div>
                </div>
            </div>
        </div></div></div></div>

    </div>
    {{ vendor_asset_tags('bootstrap_js') | safe }}
    <script>
        function onBootstrapReady(fn){if(typeof bootstrap!=='undefined'){fn();}else if(typeof window.__echoOnVendorReady==='function'){window.__echoOnVendorReady(fn);}}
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
        document.addEventListener("DOMContentLoaded", function() {
            const backupSwitch = document.querySelector('input[name="auto_backup"]');
            const cleanupInput = document.getElementById('cleanup_hour_input');
            const warningMsg = document.getElementById('maint-sync-warning');

            function syncUI() {
                if (backupSwitch && backupSwitch.checked) {
                    cleanupInput.setAttribute('disabled', 'disabled');
                    cleanupInput.style.opacity = '0.5';
                    warningMsg.style.display = 'block';
                } else {
                    cleanupInput.removeAttribute('disabled');
                    cleanupInput.style.opacity = '1';
                    warningMsg.style.display = 'none';
                }
            }
            if(backupSwitch) {
                backupSwitch.addEventListener('change', syncUI);
                syncUI();
            }
        });

        const initialTime = new Date('{{ server_time_iso }}');
        function initClock() {
            let now = initialTime;
            setInterval(() => {
                now.setSeconds(now.getSeconds() + 1);
                document.getElementById('clock').innerText = now.toLocaleTimeString(ECHO_BCP47);
            }, 1000);
        }
        function toggleWizardFields() {
            const provider = document.getElementById('wizardProvider').value;
            ['drive', 's3', 'webdav'].forEach(p => {
                const el = document.getElementById('wiz_' + p);
                if (el) {
                    const active = (provider === p);
                    el.style.display = active ? 'block' : 'none';
                    el.querySelectorAll('input, select, textarea').forEach(inp => { inp.disabled = !active; });
                }
            });
        }
        toggleWizardFields();
        function deleteRcloneProfile() {
            const sel = document.getElementById('rcloneRemoteSelect');
            const name = sel.value;
            if (!name) { alert(I18N.rclone_select_profile || 'Select a profile.'); return; }
            if (!confirm(i18nFmt('rclone_confirm_delete', { name: name }))) return;
            const f = document.createElement('form');
            f.method = 'POST'; f.action = '/action/rclone/delete';
            const i = document.createElement('input');
            i.type = 'hidden'; i.name = 'remote_name'; i.value = name;
            f.appendChild(i); document.body.appendChild(f); f.submit();
        }
        async function refreshMaintHistory() {
            try {
                const r = await fetch('/api/maint/history');
                const entries = await r.json();
                const html = entries.length ? entries.map(e => `<div class="mb-2 pb-1 border-bottom border-secondary last-child-border-0"><span class="x-small text-info">${e.timestamp}</span><br><span style="font-size: 0.75rem;">${e.report}</span></div>`).join('') : `<span class="x-small text-muted">${I18N.no_log || 'No log.'}</span>`;
                const el1 = document.getElementById('historyLogList');
                const el2 = document.getElementById('backupHistoryList');
                if (el1) el1.innerHTML = html;
                if (el2) el2.innerHTML = html;
            } catch (e) {}
        }
        window._wasTaskRunning = false;
        async function pollTaskStatus() {
            try {
                const r = await fetch('/api/task_status');
                const state = await r.json();
                const card = document.getElementById('task-progress-card');
                const statusEl = document.getElementById('task-progress-status');
                const elapsedEl = document.getElementById('task-progress-elapsed');
                const pctEl = document.getElementById('task-progress-pct');
                const barEl = document.getElementById('task-progress-bar');
                const btnBck = document.getElementById('btn-manual-backup');
                const btnPrn = document.getElementById('btn-run-pruning');
                const btnCon = document.getElementById('btn-consolidate');
                if (state.is_running) {
                    window._wasTaskRunning = true;
                    if (card) card.style.display = 'block';
                    if (statusEl) statusEl.innerText = state.status || (I18N.action_in_progress || 'Running...');
                    const pct = Math.min(100, Math.max(0, parseFloat(state.percent) || 0));
                    if (pctEl) pctEl.innerText = pct.toFixed(1).replace(/\\.0$/, '') + '%';
                    if (barEl) {
                        barEl.style.width = pct + '%';
                        barEl.className = 'progress-bar progress-bar-striped progress-bar-animated ' + (state.task_type === 'backup' ? 'bg-success' : (state.task_type === 'consolidate' ? 'bg-warning' : 'bg-info'));
                    }
                    if (elapsedEl && state.start_time) {
                        const sec = Math.max(0, Math.floor(Date.now() / 1000 - state.start_time));
                        const mUnit = I18N.min_short || 'm';
                        const sUnit = I18N.sec_short || 's';
                        elapsedEl.innerText = sec >= 60 ? `${Math.floor(sec / 60)}${mUnit} ${String(sec % 60).padStart(2, '0')}${sUnit}` : `${sec}${sUnit}`;
                    }
                    if (btnBck) btnBck.disabled = true;
                    if (btnPrn) btnPrn.disabled = true;
                    if (btnCon) btnCon.disabled = true;
                    if (state.task_type === 'backup') refreshBackups();
                } else if (window._wasTaskRunning) {
                    window._wasTaskRunning = false;
                    if (card) card.style.display = 'none';
                    if (btnBck) btnBck.disabled = false;
                    if (btnPrn) btnPrn.disabled = false;
                    if (btnCon) btnCon.disabled = false;
                    refreshBackups();
                    refreshMaintHistory();
                }
            } catch (e) {}
        }
        setInterval(pollTaskStatus, 2000);
        pollTaskStatus();

        function showLoader(m){document.getElementById('loader-msg').innerText=m||(I18N.action_in_progress||'Running...');document.getElementById('loader').style.display='flex'}
        function escHtml(s){return String(s||'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));}
        function handleRenameForm(formEl){
            const email = formEl.dataset.email || '';
            const curName = formEl.dataset.name || '';
            const n = prompt(i18nFmt('rename_prompt', { email: email }), curName);
            if (n !== null) { formEl.name.value = n; return true; }
            return false;
        }
        function handleDisableForm(formEl){
            const email = formEl.dataset.email || '';
            const msg = (email === 'admin@echo.local') ? (I18N.confirm_disable_admin || 'Confirm?') : (I18N.confirm_disable_user || 'Confirm?');
            return confirm(msg);
        }
        async function refreshAuthUsers(){try{try{const qr=await fetch('/api/auth/quota');if(qr.ok){const q=await qr.json();const bar=document.getElementById('auth-user-quota-bar');const badge=document.getElementById('auth-user-quota-badge');const capped=Number(q.max_users||0)>0;if(bar){bar.style.display=capped?'':'none';}if(badge&&capped){badge.textContent=i18nFmt('quota_badge',{count:q.count,max:q.max_users});badge.className=q.reached?'badge bg-danger':'badge bg-info text-dark';}const createBtn=document.getElementById('btn-auth-create-submit');if(createBtn){createBtn.disabled=capped&&!!q.reached;}}}catch(qe){console.error('Erreur AuthQuota:',qe);}const r=await fetch('/api/auth/users');const d=await r.json();document.getElementById('auth-users-list').innerHTML=d.map(u=>{let t='';let lockBadge='';let failText='';if(u.status==='Pending'){if(u.locked_until===-1){lockBadge=`<span class="badge bg-danger ms-1">${escHtml(I18N.locked_permanent)}</span>`;}else if(u.locked_until&&u.locked_until*1000>Date.now()){const tStr=new Date(u.locked_until*1000).toLocaleTimeString(ECHO_BCP47,{hour:'2-digit',minute:'2-digit',second:'2-digit'});lockBadge=`<span class="badge bg-danger ms-1">${escHtml(i18nFmt('locked_until',{time:tStr}))}</span>`;}if(u.failed_attempts&&u.failed_attempts>0){failText=`<br><small class="text-warning">⚠️ ${escHtml(i18nFmt('failed_attempts',{count:u.failed_attempts}))}</small>`;}if(u.expires){const e=new Date(u.expires*1000);t=`<br><small class="${e<new Date()?'text-danger':'text-info'}">⏳ ${escHtml(I18N.expires_prefix)} ${e.toLocaleDateString(ECHO_BCP47)} ${e.toLocaleTimeString(ECHO_BCP47,{hour:'2-digit',minute:'2-digit'})}</small>`;}}else if(u.status==='Active'&&u.last_enrollment){const l=new Date(u.last_enrollment*1000);t=`<br><small class="text-success">✅ ${escHtml(i18nFmt('enrolled_on',{date:l.toLocaleDateString(ECHO_BCP47)}))}</small>`;}const statusBadge=u.status==='Pending'?`<span class="badge bg-warning text-dark">${escHtml(I18N.status_pending)}</span>`:`<span class="badge bg-success">${escHtml(I18N.status_active_mfa)}</span>`;const nameDisplay = u.name ? escHtml(u.name) : escHtml(I18N.no_name_defined);const curGender = (u.gender === 'M' || u.gender === 'F') ? u.gender : 'X';const genderSelect = `<form action="/action/auth/gender" method="post" class="d-inline me-1"><input type="hidden" name="email" value="${escHtml(u.email)}"><select name="gender" class="form-select form-select-sm d-inline-block w-auto bg-dark text-light border-secondary py-0" style="font-size:0.78rem;" title="${escHtml(I18N.gender_tooltip)}" onchange="showLoader(I18N.updating); this.form.submit()"><option value="X" ${curGender==='X'?'selected':''}>${escHtml(I18N.gender_x)}</option><option value="M" ${curGender==='M'?'selected':''}>${escHtml(I18N.gender_m)}</option><option value="F" ${curGender==='F'?'selected':''}>${escHtml(I18N.gender_f)}</option></select></form>`;return `<tr><td class="align-middle">${escHtml(u.email)}<br><small class="text-secondary">${nameDisplay}</small></td><td class="align-middle">${statusBadge}${lockBadge}${t}${failText}</td><td class="text-end align-middle">${genderSelect}<form action="/action/auth/rename" method="post" class="d-inline" data-email="${escHtml(u.email)}" data-name="${escHtml(u.name||'')}" onsubmit="return handleRenameForm(this)"><input type="hidden" name="email" value="${escHtml(u.email)}"><input type="hidden" name="name" value=""><button class="btn btn-sm btn-outline-info py-0 me-1" title="${escHtml(I18N.rename_tooltip)}">✏️</button></form><form action="/action/auth/reset" method="post" class="d-inline" onsubmit="return confirm(I18N.reset_mfa_confirm)"><input type="hidden" name="email" value="${escHtml(u.email)}"><button class="btn btn-sm btn-warning py-0 me-1" title="${escHtml(I18N.reset_mfa_tooltip)}">🔑</button></form><form action="/action/auth/disable" method="post" class="d-inline" data-email="${escHtml(u.email)}" onsubmit="return handleDisableForm(this)"><input type="hidden" name="email" value="${escHtml(u.email)}"><button class="btn btn-sm btn-outline-warning py-0 me-1" title="${escHtml(I18N.disable_wan_tooltip)}">🚫</button></form><form action="/action/auth/delete" method="post" class="d-inline" onsubmit="return confirm(I18N.delete_user_confirm)"><input type="hidden" name="email" value="${escHtml(u.email)}"><button class="btn btn-sm btn-danger py-0" title="${escHtml(I18N.delete_user_tooltip)}">🗑️</button></form></td></tr>`}).join('')}catch(e){console.error('Erreur AuthUsers:',e)}}
        
        // Cache GeoIP en mémoire pour ne pas appeler l'API à chaque rafraîchissement
        const geoIpCache = {};
        async function fetchGeoIp(ip) {
            if (!ip || ip.startsWith('192.168.') || ip.startsWith('10.') || ip.startsWith('172.') || ip === '127.0.0.1') return I18N.geo_local_network || "Local Network";
            if (geoIpCache[ip]) return geoIpCache[ip];
            try { const r = await fetch(`http://ip-api.com/json/${ip}?fields=status,country,city`); const d = await r.json(); if (d.status === 'success') { geoIpCache[ip] = `${d.city}, ${d.country}`; return geoIpCache[ip]; } } catch(e) {}
            return I18N.geo_unknown || "Unknown";
        }
        
        function formatSessionCountdown(sec) {
            if (sec === null || sec === undefined || sec === '') return `<span class="badge bg-info text-dark">${escHtml(I18N.session_eternal)}</span>`;
            const s = parseInt(sec, 10);
            if (isNaN(s)) return `<span class="badge bg-info text-dark">${escHtml(I18N.session_eternal)}</span>`;
            if (s <= 0) return `<span class="badge bg-danger">${escHtml(I18N.session_expired)}</span>`;
            const d = Math.floor(s / 86400);
            const h = Math.floor((s % 86400) / 3600);
            const m = Math.floor((s % 3600) / 60);
            const remS = s % 60;
            const pad = (n) => String(n).padStart(2, '0');
            const dUnit = I18N.day_short || 'd';
            const hUnit = I18N.hour_short || 'h';
            const mUnit = I18N.min_short || 'm';
            if (d > 0) return `<span class="text-info font-monospace">⏳ ${d}${dUnit} ${pad(h)}${hUnit} ${pad(m)}${mUnit}</span>`;
            const cls = s < 600 ? 'text-warning fw-bold font-monospace' : 'text-info font-monospace';
            return `<span class="${cls}">⏳ ${pad(h)}:${pad(m)}:${pad(remS)}</span>`;
        }

        function updateSessionCountdowns() {
            const nowSec = Math.floor(Date.now() / 1000);
            document.querySelectorAll('.echo-session-countdown[data-expires-at]').forEach(el => {
                const expAttr = el.getAttribute('data-expires-at');
                if (!expAttr) return;
                const exp = parseInt(expAttr, 10);
                if (isNaN(exp)) return;
                const rem = exp - nowSec;
                el.innerHTML = formatSessionCountdown(rem);
                const row = el.closest('tr');
                if (row && rem <= 0) row.classList.add('opacity-50');
            });
        }
        if (window._echoSessionCountdownTimer) clearInterval(window._echoSessionCountdownTimer);
        window._echoSessionCountdownTimer = setInterval(updateSessionCountdowns, 1000);

        async function refreshAuthSessions() {
            try {
                const r = await fetch('/api/auth/sessions'); const d = await r.json();
                if (d.error) { document.getElementById('auth-sessions-list').innerHTML = `<tr><td colspan="5" class="text-danger">${escHtml(d.error)}</td></tr>`; return; }
                if (d.sessions.length === 0) { document.getElementById('auth-sessions-list').innerHTML = `<tr><td colspan="5" class="text-center text-muted">${escHtml(I18N.no_active_sessions)}</td></tr>`; return; }
                
                let html = '';
                for (const s of d.sessions) {
                    const idShort = s.session_id.substring(0, 8) + '...';
                    const dev = s.device ? s.device : '?';
                    const osb = s.os ? i18nFmt('browser_on_os', { browser: s.browser, os: s.os }) : (I18N.geo_unknown || 'Unknown');
                    const ip = s.ip_address ? s.ip_address.split(',').map(i => escHtml(i.trim())).join('<br>') : 'N/A';
                    const trustBadge = s.is_trusted
                        ? `<span class="badge bg-success-subtle text-success border border-success ms-1" title="${escHtml(I18N.trust_badge_title)}">${escHtml(I18N.trust_badge)}</span>`
                        : `<span class="badge bg-warning-subtle text-warning border border-warning ms-1" title="${escHtml(I18N.untrusted_badge_title)}">${escHtml(I18N.untrusted_badge)}</span>`;
                    const expAttr = s.expires_at !== null && s.expires_at !== undefined ? s.expires_at : '';
                    const countdownHtml = `<span class="echo-session-countdown" data-expires-at="${expAttr}">${formatSessionCountdown(s.time_remaining_sec)}</span>`;
                    const trClass = s.time_remaining_sec !== null && s.time_remaining_sec <= 0 ? 'opacity-50' : '';
                    html += `<tr class="${trClass}" id="session-${escHtml(s.session_id)}"><td class="align-middle fw-bold text-info">${escHtml(s.email)} ${trustBadge}<br><small class="text-muted fw-normal font-monospace">${escHtml(idShort)}</small></td><td class="align-middle">${escHtml(dev)}<br><small class="text-muted font-monospace">${escHtml(osb)}</small></td><td class="align-middle font-monospace">${ip}<br><small class="text-muted" id="geo-${escHtml(s.session_id)}">${escHtml(I18N.searching)}</small></td><td class="align-middle"><small>${escHtml(I18N.created_label)} ${escHtml(s.created_dt)}<br>${escHtml(I18N.expires_label)} <span class="text-light">${escHtml(s.expires_dt)}</span><br>${countdownHtml}</small></td><td class="text-end align-middle"><button class="btn btn-sm btn-danger py-0" onclick="revokeAuthSession('${escHtml(s.session_id)}')" title="${escHtml(I18N.revoke_session_tooltip)}"><i class="bi bi-trash"></i></button></td></tr>`;
                }
                document.getElementById('auth-sessions-list').innerHTML = html;
                
                // Fetch GeoIPs asynchronously
                for (const s of d.sessions) {
                    if (s.ip_address) {
                        const ips = s.ip_address.split(',').map(i => i.trim());
                        Promise.all(ips.map(fetchGeoIp)).then(locs => {
                            const el = document.getElementById(`geo-${s.session_id}`);
                            if (el) el.innerHTML = locs.map(escHtml).join('<br>');
                        });
                    } else {
                        const el = document.getElementById(`geo-${s.session_id}`);
                        if (el) el.innerText = "N/A";
                    }
                }
            } catch(e) { console.error('Erreur AuthSessions:', e); document.getElementById('auth-sessions-list').innerHTML = `<tr><td colspan="5" class="text-danger">${escHtml(I18N.loading_error)}</td></tr>`; }
        }
        
        async function revokeAuthSession(sessionId) {
            if (!confirm(I18N.confirm_revoke_session || 'Revoke?')) return;
            try {
                const r = await fetch('/action/auth/session/revoke', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({session_id: sessionId}) });
                const d = await r.json();
                if (d.status === 'success') {
                    const row = document.getElementById(`session-${sessionId}`);
                    if (row) row.remove();
                } else { alert((I18N.err_prefix || 'Error:') + ' ' + d.error); }
            } catch(e) { alert(I18N.err_network || 'Network error'); }
        }
        
        async function revokeAllAuthSessions() {
            if (!confirm(I18N.confirm_revoke_all || 'Revoke all?')) return;
            showLoader(I18N.purging_all_sessions || 'Purging...');
            try {
                const r = await fetch('/action/auth/session/revoke_all', { method: 'POST' });
                const d = await r.json();
                if (d.error) alert((I18N.err_prefix || 'Error:') + ' ' + d.error);
            } catch(e) { alert(I18N.err_network || 'Network error'); }
            finally {
                document.getElementById('loader').style.display = 'none';
                refreshAuthSessions();
            }
        }

        function confirmUserRole(formEl){ return confirm(i18nFmt('confirm_toggle_admin', { name: formEl.dataset.name || '' })); }
        function confirmUserPurge(formEl){ return confirm(i18nFmt('confirm_purge_tokens', { name: formEl.dataset.name || '' })); }
        async function refreshUsers(){const r=await fetch('/api/user_stats');const d=await r.json();document.getElementById('user-list').innerHTML=d.map(u=>{const isSys=u.email.endsWith('@echo.local');const roleBtn=isSys?(u.role==='admin'?`<span class="badge bg-danger me-2">${escHtml(I18N.role_sys_admin)}</span>`:`<span class="badge bg-secondary me-2">${escHtml(I18N.role_sys)}</span>`):`<form action="/action/user_role/${u.id}" method="post" class="d-inline me-2" data-name="${escHtml(u.name)}" onsubmit="return confirmUserRole(this)"><input type="hidden" name="new_role" value="${u.role==='admin'?'user':'admin'}"><button type="submit" class="btn btn-sm py-0 ${u.role==='admin'?'btn-danger':'btn-outline-secondary'}" style="font-size:0.7rem;" data-bs-toggle="tooltip" title="${escHtml(I18N.tooltip_toggle_role)}">${u.role==='admin'?escHtml(I18N.role_admin):escHtml(I18N.role_user)}</button></form>`;const purgeBtn=isSys?'':`<form action="/action/auth_reset/${u.id}" method="post" class="d-inline" data-name="${escHtml(u.name)}" onsubmit="return confirmUserPurge(this)"><button type="submit" class="btn btn-sm btn-link text-danger p-0" data-bs-toggle="tooltip" title="${escHtml(I18N.tooltip_purge_tokens)}"><i class="bi bi-shield-lock"></i></button></form>`;return `<tr><td class="ps-3">${escHtml(u.name)}</td><td>${escHtml(u.email)}</td><td class="text-center"><span class="badge bg-primary">${u.chat_count}</span></td><td class="text-center"><span class="badge bg-secondary" title="${u.profile_size_bytes || 0} ${escHtml(I18N.bytes_unit)}">${escHtml(u.profile_size_fmt || '0')}</span></td><td class="text-end pe-3">${roleBtn}${purgeBtn}</td></tr>`}).join('');onBootstrapReady(function(){var t=[].slice.call(document.querySelectorAll('[data-bs-toggle="tooltip"]'));t.map(function(e){return new bootstrap.Tooltip(e)});});}
        async function refreshBackups(){const r=await fetch('/api/backups');const d=await r.json();document.getElementById('backup-rows').innerHTML=d.map(b=>{const encBadge=b.encrypted?`<span class="badge bg-success-subtle text-success border border-success ms-1" title="${escHtml(I18N.backup_encrypted_title)}">${escHtml(I18N.backup_encrypted)}</span>`:`<span class="badge bg-warning-subtle text-warning border border-warning ms-1" title="${escHtml(I18N.backup_plain_title)}">${escHtml(I18N.backup_plain)}</span>`;const encName=encodeURIComponent(b.name);return `<tr><td class="ps-3 text-truncate" style="max-width:220px;" title="${escHtml(b.name)}">${escHtml(b.name)}<br>${encBadge}</td><td>${escHtml(b.date)}</td><td><span class="badge bg-secondary">${escHtml(b.size)}</span></td><td class="text-end pe-3"><div class="btn-group"><a href="/download/${encName}" class="btn btn-sm text-primary" title="${escHtml(I18N.tooltip_download)}"><i class="bi bi-download"></i></a><button type="button" class="btn btn-sm text-warning" onclick="openRestoreModal(decodeURIComponent('${encName}'), ${b.encrypted?'true':'false'})" title="${escHtml(I18N.tooltip_restore)}">↺</button><form action="/action/delete_backup" method="post" onsubmit="return confirm(I18N.confirm_delete_backup)" class="d-inline"><input type="hidden" name="filename" value="${escHtml(b.name)}"><button class="btn btn-sm btn-danger" title="${escHtml(I18N.tooltip_delete)}">×</button></form></div></td></tr>`}).join('')}
        function openRestoreModal(filename, isEncrypted) {
            document.getElementById('restore-filename').value = filename;
            document.getElementById('restore-filename-label').innerText = filename;
            const badgeEl = document.getElementById('restore-enc-badge');
            const keyGroup = document.getElementById('restore-key-group');
            const keyInput = document.getElementById('restore-backup-key');
            const legacyWarn = document.getElementById('restore-legacy-warn');
            const submitBtn = document.getElementById('btn-restore-submit');
            keyInput.value = '';
            keyInput.type = 'password';
            document.getElementById('restore-eye-icon').className = 'bi bi-eye';
            if (isEncrypted) {
                badgeEl.innerHTML = `<span class="badge bg-success-subtle text-success border border-success">${escHtml(I18N.restore_badge_enc)}</span>`;
                keyGroup.style.display = 'block';
                keyInput.required = true;
                legacyWarn.style.display = 'none';
                submitBtn.disabled = true;
            } else {
                badgeEl.innerHTML = `<span class="badge bg-warning-subtle text-warning border border-warning">${escHtml(I18N.restore_badge_plain)}</span>`;
                keyGroup.style.display = 'none';
                keyInput.required = false;
                legacyWarn.style.display = 'block';
                submitBtn.disabled = false;
            }
            new bootstrap.Modal(document.getElementById('restoreBackupModal')).show();
        }
        function toggleRestoreKeyVis() {
            const inp = document.getElementById('restore-backup-key');
            const ico = document.getElementById('restore-eye-icon');
            if (!inp || !ico) return;
            const show = inp.type === 'password';
            inp.type = show ? 'text' : 'password';
            ico.className = show ? 'bi bi-eye-slash' : 'bi bi-eye';
        }
        document.getElementById('restore-backup-key')?.addEventListener('input', function() {
            const submitBtn = document.getElementById('btn-restore-submit');
            if (this.required && submitBtn) submitBtn.disabled = (this.value.trim().length === 0);
        });
        let containersData = [];
        async function refreshContainers() { try { const r = await fetch('/api/containers'); containersData = await r.json(); renderContainers(); } catch(e) {} }
        function renderContainers() { const sortBy = document.getElementById('docker-sort-by')?.value || 'name'; const order = document.getElementById('docker-sort-order')?.value === 'asc' ? 1 : -1; let d = [...containersData]; d.sort((a, b) => { let valA, valB; if (sortBy === 'cpu') { valA = parseFloat(a.cpu) || 0; valB = parseFloat(b.cpu) || 0; } else if (sortBy === 'ram') { valA = parseFloat(a.ram) || 0; valB = parseFloat(b.ram) || 0; } else if (sortBy === 'size') { valA = a.size_bytes || 0; valB = b.size_bytes || 0; } else if (sortBy === 'volumes') { valA = a.total_volumes_bytes || 0; valB = b.total_volumes_bytes || 0; } else if (sortBy === 'started_at') { valA = new Date(a.started_at).getTime() || 0; valB = new Date(b.started_at).getTime() || 0; } else { valA = a.name.toLowerCase(); valB = b.name.toLowerCase(); } if (valA < valB) return -1 * order; if (valA > valB) return 1 * order; return 0; }); document.getElementById('container-list').innerHTML = d.map(c => { const cpuVal = parseFloat(c.cpu) || 0; const ramVal = parseFloat(c.ram) || 0; const diskVal = c.size_perc || 0; const cpuColor = cpuVal > 80 ? 'bg-danger' : (cpuVal > 50 ? 'bg-warning' : 'bg-info'); const ramColor = ramVal > 85 ? 'bg-danger' : (ramVal > 60 ? 'bg-warning' : 'bg-primary'); const diskColor = diskVal > 10 ? 'bg-danger' : (diskVal > 5 ? 'bg-warning' : 'bg-success'); let volsHtml = ''; if (c.volumes && c.volumes.length > 0) { volsHtml = `<div class="mt-2 p-2 rounded bg-dark border border-secondary" style="font-size: 0.70rem;"><div class="mb-2 text-light fw-bold"><i class="bi bi-hdd-network text-info"></i> ${escHtml(I18N.attached_volumes)}</div><ul class="list-unstyled mb-0 ms-1">${c.volumes.map(v => { if (v.type === 'bind') return `<li class="mb-1 d-flex justify-content-between"><span class="text-truncate" style="max-width:250px;" title="${escHtml(v.dest)}"><i class="bi bi-folder2 text-secondary ms-2"></i> ${escHtml(v.dest)}</span><span>${escHtml(v.size_str)}</span></li>`; const vColor = v.size_perc > 10 ? 'bg-danger' : (v.size_perc > 5 ? 'bg-warning' : 'bg-success'); return `<li class="mb-2"><div class="d-flex justify-content-between mb-1 text-muted"><span class="text-truncate" style="max-width:200px;" title="${escHtml(v.dest)}"><i class="bi bi-folder2 text-secondary ms-2"></i> ${escHtml(v.dest)}</span><span>${escHtml(v.size_str)}</span></div><div class="progress" style="height: 3px; background-color: #2b3035;"><div class="progress-bar ${vColor}" style="width: ${Math.min(v.size_perc, 100)}%"></div></div></li>`; }).join('')}</ul></div>`; } return `<li class="list-group-item bg-transparent small d-flex flex-column justify-content-center border-secondary py-2"><div class="d-flex justify-content-between align-items-center mb-2"><span class="fw-bold text-truncate text-light" style="max-width:180px;"><i class="bi bi-box"></i> ${escHtml(c.name)}</span><div class="d-flex align-items-center gap-2"><span class="badge ${(c.status==='Running'||c.status.startsWith('Up'))?'bg-success':'bg-danger'}">${escHtml(c.status)}</span><form action="/action/restart" method="post" class="m-0"><input type="hidden" name="container" value="${escHtml(c.id)}"><button class="btn btn-sm btn-link text-secondary p-0" title="${escHtml(I18N.tooltip_restart)}"><i class="bi bi-arrow-clockwise"></i></button></form></div></div><div class="row gx-3 align-items-center text-muted" style="font-size: 0.75rem;"><div class="col-4"><div class="d-flex justify-content-between mb-1"><span>${escHtml(I18N.cpu_label)}</span><span>${escHtml(c.cpu)}</span></div><div class="progress" style="height: 4px;"><div class="progress-bar ${cpuColor}" style="width: ${Math.min(cpuVal, 100)}%"></div></div></div><div class="col-4"><div class="d-flex justify-content-between mb-1"><span>${escHtml(I18N.ram_label)}</span><span>${escHtml(c.ram)}</span></div><div class="progress" style="height: 4px;"><div class="progress-bar ${ramColor}" style="width: ${Math.min(ramVal, 100)}%"></div></div></div><div class="col-4"><div class="d-flex justify-content-between mb-1"><span>${escHtml(I18N.size_label)}</span><span>${escHtml(c.size)}</span></div><div class="progress" style="height: 4px;"><div class="progress-bar ${diskColor}" style="width: ${Math.min(diskVal, 100)}%"></div></div></div></div>${volsHtml}</li>`; }).join(''); }
        async function copySecret(secretId, btnEl){
            try {
                const r = await fetch(`/api/admin/secrets/${encodeURIComponent(secretId)}`);
                if (!r.ok) { alert(I18N.err_secret_not_found || 'Secret not found.'); return; }
                const d = await r.json();
                if (!d.value) { alert(I18N.err_secret_empty || 'Empty secret.'); return; }

                if (navigator.clipboard && window.isSecureContext) {
                    await navigator.clipboard.writeText(d.value);
                } else {
                    let textArea = document.createElement("textarea");
                    textArea.value = d.value;
                    textArea.style.position = "fixed"; textArea.style.left = "-999999px"; textArea.style.top = "-999999px";
                    document.body.appendChild(textArea); textArea.focus(); textArea.select();
                    document.execCommand('copy');
                    document.body.removeChild(textArea);
                }
                if (btnEl) {
                    const orig = btnEl.innerHTML;
                    btnEl.innerHTML = `<i class="bi bi-check2"></i> ${escHtml(I18N.copied_clipboard)}`;
                    setTimeout(() => { btnEl.innerHTML = orig; }, 2000);
                } else {
                    alert(I18N.copied_clipboard || 'Copied!');
                }
            } catch (e) { alert(I18N.err_secret_network || 'Network error.'); }
        }
        function copyPwd(){ return copySecret('admin_password'); }
        setInterval(async()=>{const r=await fetch('/api/stats');
const d=await r.json();document.getElementById('cpu').innerText=d.cpu_percent;document.getElementById('cpu-bar').style.width=d.cpu_percent+'%';document.getElementById('cpu-details').innerText=i18nFmt('cores_load',{cores:d.cpu_count,load:d.cpu_load.join(', ')});document.getElementById('ram').innerText=d.ram_percent;document.getElementById('ram-bar').style.width=d.ram_percent+'%';document.getElementById('ram-text').innerText=d.ram_used+' / '+d.ram_total;document.getElementById('disk-pct').innerText=d.disk_percent;document.getElementById('disk-bar').style.width=d.disk_percent+'%';document.getElementById('disk-text').innerText=d.disk_used+' / '+d.disk_total;const dc=d.disk_percent>85?'danger':d.disk_percent>70?'warning':'success';document.getElementById('disk-pct-wrap').className='fs-4 fw-bold text-'+dc;document.getElementById('disk-bar').className='progress-bar bg-'+dc},3000);
        initClock();refreshUsers();refreshAuthUsers();refreshAuthSessions();refreshContainers();refreshBackups();
        
        async function checkBunkerWeb() { try { const r = await fetch('/api/bunkerweb/status'); const d = await r.json(); const btn = document.getElementById('btn-bunkerweb'); if (btn && d.active) { btn.disabled = false; } } catch(e) {} }
        async function bwAction(action) { const ip = document.getElementById('bwIp').value; if (!ip) return alert(I18N.bw_enter_ip || 'Enter IP'); const resEl = document.getElementById('bwResult'); resEl.innerText = I18N.bw_executing || 'Running...'; const fd = new FormData(); fd.append('action', action); fd.append('ip', ip); try { const r = await fetch('/api/bunkerweb/action', {method: 'POST', body: fd}); const d = await r.json(); if(d.error) resEl.innerHTML = `<span class="text-danger">${escHtml(I18N.err_prefix)} ${escHtml(d.error)}</span>`; else resEl.innerHTML = `<span class="text-success">${escHtml(d.output)}</span>`; } catch(e) { resEl.innerText = I18N.err_network || 'Network error'; } }
        async function refreshBwLogs() { const el = document.getElementById('bwLogContent'); el.innerHTML = escHtml(I18N.bw_loading_logs); try { const r = await fetch('/api/bunkerweb/logs'); const d = await r.json(); window.bwRawLogs = d; renderBwLogs(d); } catch(e) { el.innerText = I18N.bw_err_logs || 'Error'; } }
        function renderBwLogs(logs) { document.getElementById('bwLogContent').innerHTML = logs.map(l => `<div class="border-bottom border-secondary pb-1 mb-1">${escHtml(l)}</div>`).join('') || `<div class="text-muted">${escHtml(I18N.bw_no_logs)}</div>`; }
        function filterBwLogs() { if(!window.bwRawLogs) return; const term = document.getElementById('bwLogSearch').value.toLowerCase(); const filtered = window.bwRawLogs.filter(l => l.toLowerCase().includes(term)); renderBwLogs(filtered); }
        async function refreshBwListBans() { const el = document.getElementById('bwBansContent'); el.innerHTML = escHtml(I18N.bw_loading); try { const r = await fetch('/api/bunkerweb/list_bans'); const d = await r.json(); if(d.error) { el.innerHTML = `<span class="text-danger">${escHtml(I18N.err_prefix)} ${escHtml(d.error)}</span>`; return; } if(d.bans.length === 0) { el.innerHTML = `<span class="text-success">${escHtml(I18N.bw_no_bans)}</span>`; return; } el.innerHTML = `<table class="table table-dark table-sm table-hover"><thead><tr><th>${escHtml(I18N.bw_th_ip)}</th><th class="text-end">${escHtml(I18N.bw_th_action)}</th></tr></thead><tbody>` + d.bans.map(b => `<tr><td class="align-middle"><strong class="text-danger fs-5">${escHtml(b.ip)}</strong> <span class="badge bg-secondary">${escHtml(b.country)}</span> ${b.as_info ? `<span class="badge border border-info text-info ms-2"><i class="bi bi-hdd-network"></i> ${escHtml(b.as_info)}</span>` : ''}<br><small class="text-muted">${escHtml(b.type)}</small><br><small class="text-info">${b.details}</small></td><td class="text-end align-middle"><button class="btn btn-sm btn-success py-0" onclick="document.getElementById('bwIp').value='${escHtml(b.ip)}'; bwAction('unban');">${escHtml(I18N.bw_unban)}</button></td></tr>`).join('') + '</tbody></table>'; } catch(e) { el.innerHTML = escHtml(I18N.loading_error); } }
        function fmtObsBytes(b) { const n = Number(b || 0); if (n < 1024) return n + ' B'; if (n < 1048576) return (n / 1024).toFixed(1) + ' KB'; return (n / 1048576).toFixed(2) + ' MB'; }
        async function refreshObservabilityStatus() { const card = document.getElementById('observabilityCard'); if (!card) return; try { const r = await fetch('/api/observability/status'); if (!r.ok) return; const d = await r.json(); const otelEl = document.getElementById('obsOtelStatus'); if (otelEl) { const on = !!d.otel_enabled; otelEl.className = 'badge ' + (on ? 'bg-success' : 'bg-secondary'); otelEl.innerText = on ? (card.dataset.labelOtelOn || 'Active') : (card.dataset.labelOtelOff || 'Inactive'); } const st = d.storage || {}; const ct = d.counts || {}; const tEl = document.getElementById('obsTelSize'); if (tEl) tEl.innerText = fmtObsBytes(st.telemetry_bytes) + ' (' + (ct.telemetry_events || 0) + ')'; const aEl = document.getElementById('obsAudSize'); if (aEl) aEl.innerText = fmtObsBytes(st.audit_bytes) + ' (' + (ct.audit_events || 0) + ')'; const lEl = document.getElementById('obsLogsSize'); if (lEl) lEl.innerText = fmtObsBytes(st.debug_logs_bytes) + ' (' + (st.debug_logs_files || 0) + ')'; } catch(e) {} }
        async function verifyAuditChain() { const card = document.getElementById('observabilityCard'); const resEl = document.getElementById('obsAuditVerifyResult'); if (!resEl) return; resEl.className = 'badge bg-secondary'; resEl.innerText = '...'; try { const r = await fetch('/api/observability/verify-audit', {method: 'POST'}); const d = await r.json(); if (r.ok && d.valid) { resEl.className = 'badge bg-success'; resEl.innerText = (card?.dataset.labelVerifyOk || 'OK') + ' (' + (d.checked ?? 0) + ')'; } else { resEl.className = 'badge bg-danger'; resEl.innerText = (card?.dataset.labelVerifyFail || 'FAIL') + (d.error ? ': ' + d.error : ''); } } catch(e) { resEl.className = 'badge bg-danger'; resEl.innerText = card?.dataset.labelVerifyFail || 'FAIL'; } }
        checkBunkerWeb();
        refreshObservabilityStatus();
        document.getElementById('bunkerwebModal').addEventListener('shown.bs.modal', function() { refreshBwListBans(); });

        // Persistance des onglets (Sidebar + Sous-menus)
        document.addEventListener('shown.bs.tab', function (e) {
            const listId = e.target.closest('[role="tablist"]')?.id;
            if (listId) {
                const tabs = JSON.parse(localStorage.getItem('echoAdminTabs') || '{}');
                tabs[listId] = e.target.getAttribute('data-bs-target');
                localStorage.setItem('echoAdminTabs', JSON.stringify(tabs));
            }
        });
        onBootstrapReady(function() {
            const activeTabs = JSON.parse(localStorage.getItem('echoAdminTabs') || '{}');
            for (const [listId, target] of Object.entries(activeTabs)) {
                const btn = document.querySelector(`[data-bs-target="${target}"]`);
                if (btn) { try { new bootstrap.Tab(btn).show(); } catch(e) {} }
            }

            var tList=[].slice.call(document.querySelectorAll('[data-bs-toggle="tooltip"]')).map(function(el){return new bootstrap.Tooltip(el)});
        });
    </script>
</body></html>"""
