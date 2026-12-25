<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 6.57.3.2 -->
<script lang="ts">
	import { getContext, onMount } from 'svelte';
	import { getEchoToken } from '$lib/apis/echo';
	import {
		exportAuditJsonl,
		getAdminPricingConfig,
		getAuditEvents,
		getTelemetryCascades,
		getTelemetryDrift,
		getTelemetrySummary,
		getTelemetryTools,
		syncAdminPricing,
		updateAdminPricingConfig,
		verifyAuditChain,
		type AdminPricingConfig,
		type AuditListResponse,
		type AuditVerifyResponse,
		type TelemetryCascadesResponse,
		type TelemetryDriftResponse,
		type TelemetrySummaryResponse,
		type TelemetryToolsResponse
	} from '$lib/apis/echo/telemetry';
	import { invalidateEchoPricingRates, loadEchoPricingRates } from '$lib/stores/echo';
	import {
		CURRENCY_SYMBOLS,
		SUPPORTED_CURRENCIES,
		formatEchoCost,
		normalizeEchoCurrency,
		type EchoCurrency
	} from '$lib/utils/echo/currency';
	import EchoSemanticEvalPanel from '$lib/components/echo/EchoSemanticEvalPanel.svelte';

	const i18n = getContext<any>('i18n');

	const WINDOWS = [7, 14, 30, 90] as const;
	const AUDIT_PAGE_SIZE = 50;

	let activeSubTab: 'telemetry' | 'evals' = 'telemetry';
	let windowDays = 14;
	let loading = false;
	let loadError = '';

	let summary: TelemetrySummaryResponse | null = null;
	let toolsData: TelemetryToolsResponse | null = null;
	let cascadesData: TelemetryCascadesResponse | null = null;
	let driftData: TelemetryDriftResponse | null = null;
	let auditData: AuditListResponse | null = null;

	let outcomeFilter = '';
	let auditOffset = 0;

	let verifying = false;
	let verifyResult: AuditVerifyResponse | null = null;
	let verifyError = '';
	let exporting = false;
	let exportError = '';

	let pricingConfig: AdminPricingConfig | null = null;
	let selectedCurrency: EchoCurrency = 'USD';
	let syncingPricing = false;
	let syncMessage = '';
	let syncError = '';
	let currencyInitialized = false;

	const formatBytes = (bytes: number): string => {
		if (!Number.isFinite(bytes) || bytes <= 0) return '0 B';
		const units = ['B', 'KB', 'MB', 'GB'];
		let idx = 0;
		let value = bytes;
		while (value >= 1024 && idx < units.length - 1) {
			value /= 1024;
			idx += 1;
		}
		return `${idx === 0 ? value : value.toFixed(1)} ${units[idx]}`;
	};

	const formatInt = (value: number): string => Math.round(value || 0).toLocaleString();

	const formatCost = (value: number): string =>
		formatEchoCost(value, summary?.currency ?? selectedCurrency, $i18n.language);

	const formatTimestamp = (ts: number): string => {
		if (!ts) return '-';
		return new Date(ts * 1000).toLocaleString();
	};

	const shortHash = (hash: string): string => (hash ? hash.slice(0, 12) : '-');

	const formatDeltaPct = (delta: number | null): string => {
		if (delta === null || !Number.isFinite(delta)) return '—';
		return `${delta > 0 ? '+' : ''}${delta.toFixed(1)}%`;
	};

	$: driftHasAlert = driftData
		? Object.values(driftData.metrics).some((m) => m.alert) ||
			driftData.reasoning_by_model.some((r) => r.alert)
		: false;

	$: topReasoningDrift = driftData
		? (driftData.reasoning_by_model.find((r) => r.alert) ??
			driftData.reasoning_by_model[0] ??
			null)
		: null;

	const loadAudit = async () => {
		const token = getEchoToken();
		auditData = await getAuditEvents(token, {
			limit: AUDIT_PAGE_SIZE,
			offset: auditOffset,
			outcome: outcomeFilter || undefined
		});
	};

	const loadAll = async () => {
		loading = true;
		loadError = '';
		try {
			const token = getEchoToken();
			const [s, t, c, d, a, pricingCfg] = await Promise.all([
				getTelemetrySummary(token, windowDays, currencyInitialized ? selectedCurrency : undefined),
				getTelemetryTools(token, windowDays, 50),
				getTelemetryCascades(token, windowDays, 50),
				getTelemetryDrift(token, Math.min(windowDays, 30)).catch(() => null),
				getAuditEvents(token, {
					limit: AUDIT_PAGE_SIZE,
					offset: auditOffset,
					outcome: outcomeFilter || undefined
				}),
				getAdminPricingConfig(token).catch(() => null)
			]);
			if (pricingCfg) {
				pricingConfig = pricingCfg;
				if (!currencyInitialized) {
					selectedCurrency = normalizeEchoCurrency(pricingCfg.default_currency) ?? 'USD';
					currencyInitialized = true;
				}
			}
			summary = s;
			toolsData = t;
			cascadesData = c;
			driftData = d;
			auditData = a;
		} catch (err) {
			loadError = err instanceof Error ? err.message : String(err);
		} finally {
			loading = false;
		}
	};

	const handleCurrencyChange = async () => {
		syncMessage = '';
		syncError = '';
		const token = getEchoToken();
		try {
			const updated = await updateAdminPricingConfig(token, {
				default_currency: selectedCurrency
			});
			pricingConfig = updated;
			selectedCurrency = normalizeEchoCurrency(updated.default_currency) ?? selectedCurrency;
			currencyInitialized = true;
			invalidateEchoPricingRates();
			void loadEchoPricingRates(true);
			summary = await getTelemetrySummary(token, windowDays, selectedCurrency);
		} catch (err) {
			syncError = err instanceof Error ? err.message : String(err);
		}
	};

	const handleSyncPricing = async () => {
		syncingPricing = true;
		syncMessage = '';
		syncError = '';
		const token = getEchoToken();
		try {
			const res = await syncAdminPricing(token);
			pricingConfig = res.config;
			invalidateEchoPricingRates();
			void loadEchoPricingRates(true);
			summary = await getTelemetrySummary(token, windowDays, selectedCurrency);
			syncMessage = $i18n.t('echo.admin.telemetry.sync_pricing_ok', {
				models: res.models_synced,
				fx: res.fx_synced
			});
		} catch (err) {
			syncError = err instanceof Error ? err.message : String(err);
		} finally {
			syncingPricing = false;
		}
	};

	const handleWindowChange = async () => {
		await loadAll();
	};

	const handleOutcomeChange = async () => {
		auditOffset = 0;
		loadError = '';
		try {
			await loadAudit();
		} catch (err) {
			loadError = err instanceof Error ? err.message : String(err);
		}
	};

	const goAuditPage = async (direction: -1 | 1) => {
		if (!auditData) return;
		const nextOffset = Math.max(0, auditOffset + direction * AUDIT_PAGE_SIZE);
		if (direction === 1 && nextOffset >= auditData.total) return;
		auditOffset = nextOffset;
		loadError = '';
		try {
			await loadAudit();
		} catch (err) {
			loadError = err instanceof Error ? err.message : String(err);
		}
	};

	const handleVerify = async () => {
		verifying = true;
		verifyError = '';
		try {
			verifyResult = await verifyAuditChain(getEchoToken());
		} catch (err) {
			verifyError = err instanceof Error ? err.message : String(err);
		} finally {
			verifying = false;
		}
	};

	const handleExport = async () => {
		exporting = true;
		exportError = '';
		try {
			const blob = await exportAuditJsonl(getEchoToken());
			const url = URL.createObjectURL(blob);
			const link = document.createElement('a');
			link.href = url;
			link.download = 'echo-audit-export.jsonl';
			document.body.appendChild(link);
			link.click();
			link.remove();
			URL.revokeObjectURL(url);
		} catch (err) {
			exportError =
				err instanceof Error ? err.message : $i18n.t('echo.admin.telemetry.export_error');
		} finally {
			exporting = false;
		}
	};

	onMount(() => {
		void loadAll();
	});

	$: cacheHitPct = summary ? (summary.totals.cache_hit_rate * 100).toFixed(1) : '0.0';
	$: auditShown = auditData ? Math.min(auditOffset + auditData.events.length, auditData.total) : 0;
</script>

<div class="space-y-4">
	<!-- Switch sous-onglets -->
	<div
		role="tablist"
		class="inline-flex rounded-lg border border-gray-200 bg-gray-50 p-0.5 dark:border-gray-800 dark:bg-gray-900"
	>
		<button
			type="button"
			role="tab"
			aria-selected={activeSubTab === 'telemetry'}
			on:click={() => (activeSubTab = 'telemetry')}
			class="rounded-md px-3 py-1 text-xs font-medium transition {activeSubTab === 'telemetry'
				? 'bg-white text-gray-900 shadow-sm dark:bg-gray-800 dark:text-white'
				: 'text-gray-600 hover:text-gray-900 dark:text-gray-400 dark:hover:text-white'}"
		>
			{$i18n.t('echo.admin.telemetry.subtab_telemetry')}
		</button>
		<button
			type="button"
			role="tab"
			aria-selected={activeSubTab === 'evals'}
			on:click={() => (activeSubTab = 'evals')}
			class="rounded-md px-3 py-1 text-xs font-medium transition {activeSubTab === 'evals'
				? 'bg-white text-gray-900 shadow-sm dark:bg-gray-800 dark:text-white'
				: 'text-gray-600 hover:text-gray-900 dark:text-gray-400 dark:hover:text-white'}"
		>
			{$i18n.t('echo.admin.telemetry.subtab_evals')}
		</button>
	</div>

	{#if activeSubTab === 'evals'}
		<EchoSemanticEvalPanel />
	{:else}
	<!-- Barre supérieure -->
	<div
		class="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-gray-200 bg-white p-3 dark:border-gray-800 dark:bg-gray-900"
	>
		<div class="flex flex-wrap items-center gap-2">
			<select
				bind:value={windowDays}
				on:change={handleWindowChange}
				aria-label={$i18n.t('echo.admin.telemetry.tab_title')}
				class="rounded-md border border-gray-200 bg-transparent px-2 py-1 text-xs outline-none dark:border-gray-700 dark:bg-gray-900"
			>
				{#each WINDOWS as d}
					<option value={d}>{$i18n.t('echo.admin.telemetry.window_days', { days: d })}</option>
				{/each}
			</select>

			<select
				bind:value={selectedCurrency}
				on:change={handleCurrencyChange}
				aria-label={$i18n.t('echo.admin.telemetry.currency_label')}
				class="rounded-md border border-gray-200 bg-transparent px-2 py-1 text-xs outline-none dark:border-gray-700 dark:bg-gray-900"
			>
				{#each SUPPORTED_CURRENCIES as cur}
					<option value={cur}>{cur} ({CURRENCY_SYMBOLS[cur]})</option>
				{/each}
			</select>

			<button
				type="button"
				on:click={handleSyncPricing}
				disabled={syncingPricing}
				class="rounded-md border border-gray-200 px-2.5 py-1 text-xs font-medium text-gray-700 hover:bg-gray-50 disabled:opacity-50 dark:border-gray-700 dark:text-gray-200 dark:hover:bg-gray-800"
			>
				{$i18n.t('echo.admin.telemetry.sync_pricing_btn')}
			</button>

			{#if pricingConfig?.fx_as_of}
				<span
					class="rounded-full bg-gray-100 px-2 py-0.5 text-[11px] text-gray-600 dark:bg-gray-800 dark:text-gray-300"
				>
					{$i18n.t('echo.admin.telemetry.fx_as_of', { date: pricingConfig.fx_as_of })}
				</span>
			{/if}

			<button
				type="button"
				on:click={loadAll}
				disabled={loading}
				class="rounded-md border border-gray-200 px-2.5 py-1 text-xs font-medium text-gray-700 hover:bg-gray-50 disabled:opacity-50 dark:border-gray-700 dark:text-gray-200 dark:hover:bg-gray-800"
			>
				{$i18n.t('echo.admin.telemetry.refresh')}
			</button>
		</div>

		{#if summary}
			<div class="flex flex-wrap items-center gap-2 text-[11px]">
				<span
					class="rounded-full px-2 py-0.5 font-medium"
					class:bg-emerald-100={summary.otel_enabled}
					class:text-emerald-800={summary.otel_enabled}
					class:dark:bg-emerald-900={summary.otel_enabled}
					class:dark:text-emerald-200={summary.otel_enabled}
					class:bg-gray-100={!summary.otel_enabled}
					class:text-gray-600={!summary.otel_enabled}
					class:dark:bg-gray-800={!summary.otel_enabled}
					class:dark:text-gray-300={!summary.otel_enabled}
				>
					{summary.otel_enabled
						? $i18n.t('echo.admin.telemetry.otel_on')
						: $i18n.t('echo.admin.telemetry.otel_off')}
				</span>
				<span
					class="rounded-full bg-gray-100 px-2 py-0.5 text-gray-700 dark:bg-gray-800 dark:text-gray-300"
				>
					{$i18n.t('echo.admin.telemetry.log_format', { format: summary.log_format })}
				</span>
				<span
					class="rounded-full bg-gray-100 px-2 py-0.5 text-gray-700 dark:bg-gray-800 dark:text-gray-300"
				>
					{$i18n.t('echo.admin.telemetry.db_size', {
						name: 'telemetry.db',
						size: summary.db_exists
							? formatBytes(summary.db_size_bytes)
							: $i18n.t('echo.admin.telemetry.db_missing')
					})}
				</span>
				{#if auditData}
					<span
						class="rounded-full bg-gray-100 px-2 py-0.5 text-gray-700 dark:bg-gray-800 dark:text-gray-300"
					>
						{$i18n.t('echo.admin.telemetry.db_size', {
							name: 'audit.db',
							size: auditData.db_exists
								? formatBytes(auditData.db_size_bytes)
								: $i18n.t('echo.admin.telemetry.db_missing')
						})}
					</span>
				{/if}
			</div>
		{/if}
	</div>

	{#if syncMessage}
		<div
			class="rounded-lg border border-emerald-200 bg-emerald-50 px-3 py-2 text-xs text-emerald-800 dark:border-emerald-900 dark:bg-emerald-950/40 dark:text-emerald-200"
		>
			{syncMessage}
		</div>
	{/if}

	{#if syncError}
		<div
			class="rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-700 dark:border-red-900 dark:bg-red-950/40 dark:text-red-300"
		>
			{syncError}
		</div>
	{/if}

	{#if loadError}
		<div
			class="rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-700 dark:border-red-900 dark:bg-red-950/40 dark:text-red-300"
		>
			{loadError}
		</div>
	{/if}

	{#if loading && !summary}
		<div class="py-10 text-center text-xs text-gray-500">
			{$i18n.t('echo.admin.telemetry.loading')}
		</div>
	{:else if summary}
		<!-- Grille KPIs Cortex (6 cartes) -->
		<div class="grid grid-cols-2 gap-3 lg:grid-cols-3 xl:grid-cols-6">
			<div
				class="rounded-lg border border-gray-200 bg-white p-3 dark:border-gray-800 dark:bg-gray-900"
			>
				<div class="text-[11px] text-gray-500 dark:text-gray-400">
					{$i18n.t('echo.admin.telemetry.kpi_turns')}
				</div>
				<div class="mt-1 text-lg font-semibold text-gray-900 dark:text-white">
					{formatInt(summary.totals.llm_turns + summary.totals.subagent_slices)}
				</div>
				<div class="mt-0.5 text-[11px] text-gray-500 dark:text-gray-400">
					{$i18n.t('echo.admin.telemetry.kpi_turns_sub', {
						llm: formatInt(summary.totals.llm_turns),
						sub: formatInt(summary.totals.subagent_slices)
					})}
				</div>
			</div>

			<div
				class="rounded-lg border border-gray-200 bg-white p-3 dark:border-gray-800 dark:bg-gray-900"
			>
				<div class="text-[11px] text-gray-500 dark:text-gray-400">
					{$i18n.t('echo.admin.telemetry.kpi_input_tokens')}
				</div>
				<div class="mt-1 text-lg font-semibold text-gray-900 dark:text-white">
					{formatInt(summary.totals.input_tokens)}
				</div>
				<div class="mt-0.5 text-[11px] text-gray-500 dark:text-gray-400">
					{$i18n.t('echo.admin.telemetry.kpi_cache_hit', { rate: cacheHitPct })}
				</div>
			</div>

			<div
				class="rounded-lg border border-gray-200 bg-white p-3 dark:border-gray-800 dark:bg-gray-900"
			>
				<div class="text-[11px] text-gray-500 dark:text-gray-400">
					{$i18n.t('echo.admin.telemetry.kpi_output_tokens')}
				</div>
				<div class="mt-1 text-lg font-semibold text-gray-900 dark:text-white">
					{formatInt(summary.totals.output_tokens)}
				</div>
				<div class="mt-0.5 text-[11px] text-gray-500 dark:text-gray-400">
					{$i18n.t('echo.admin.telemetry.kpi_reasoning_sub', {
						count: formatInt(summary.totals.reasoning_tokens)
					})}
				</div>
			</div>

			<div
				class="rounded-lg border border-gray-200 bg-white p-3 dark:border-gray-800 dark:bg-gray-900"
			>
				<div class="text-[11px] text-gray-500 dark:text-gray-400">
					{$i18n.t('echo.admin.telemetry.kpi_cost')}
				</div>
				<div class="mt-1 text-lg font-semibold text-gray-900 dark:text-white">
					{formatCost(summary.totals.cost_converted ?? summary.totals.cost_usd)}
				</div>
				<div class="mt-0.5 text-[11px] text-gray-500 dark:text-gray-400">
					{$i18n.t('echo.admin.telemetry.kpi_cost_sub', {
						events: formatInt(summary.totals.events_count)
					})}
				</div>
			</div>

			<div
				class="rounded-lg border border-gray-200 bg-white p-3 dark:border-gray-800 dark:bg-gray-900"
			>
				<div class="text-[11px] text-gray-500 dark:text-gray-400">
					{$i18n.t('echo.admin.telemetry.kpi_latency')}
				</div>
				<div class="mt-1 text-lg font-semibold text-gray-900 dark:text-white">
					{summary.totals.avg_duration_ms.toFixed(1)} ms
				</div>
				<div class="mt-0.5 text-[11px] text-gray-500 dark:text-gray-400">
					{$i18n.t('echo.admin.telemetry.kpi_latency_sub', {
						errors: formatInt(summary.totals.error_count)
					})}
				</div>
			</div>

			<div
				class="rounded-lg border border-gray-200 bg-white p-3 dark:border-gray-800 dark:bg-gray-900"
			>
				<div class="text-[11px] text-gray-500 dark:text-gray-400">
					{$i18n.t('echo.admin.telemetry.kpi_tools')}
				</div>
				<div class="mt-1 text-lg font-semibold text-gray-900 dark:text-white">
					{formatInt(summary.totals.tool_calls)}
				</div>
				<div class="mt-0.5 text-[11px] text-gray-500 dark:text-gray-400">
					{$i18n.t('echo.admin.telemetry.kpi_tools_sub', {
						cascades: formatInt(summary.totals.cognitive_cascades),
						compactions: formatInt(summary.totals.compactions)
					})}
				</div>
			</div>
		</div>

		{#if driftData}
			<!-- Santé comportementale (dérive) -->
			<section
				class="rounded-lg border border-gray-200 bg-white p-3 dark:border-gray-800 dark:bg-gray-900"
			>
				<div class="mb-2 flex flex-wrap items-center justify-between gap-2">
					<div>
						<h3 class="text-xs font-semibold text-gray-900 dark:text-white">
							{$i18n.t('echo.admin.telemetry.drift_title')}
						</h3>
						<p class="text-[11px] text-gray-500 dark:text-gray-400">
							{$i18n.t('echo.admin.telemetry.drift_subtitle', {
								days: driftData.window_days
							})}
						</p>
					</div>
					<span
						class="rounded-full px-2 py-0.5 text-[11px] font-medium {driftHasAlert
							? 'bg-amber-100 text-amber-800 dark:bg-amber-900/40 dark:text-amber-300'
							: 'bg-emerald-100 text-emerald-800 dark:bg-emerald-900/40 dark:text-emerald-300'}"
					>
						{$i18n.t(
							driftHasAlert
								? 'echo.admin.telemetry.drift_status_alert'
								: 'echo.admin.telemetry.drift_status_ok'
						)}
					</span>
				</div>

				<div class="grid grid-cols-2 gap-3 lg:grid-cols-4">
					<div
						class="rounded-lg border border-gray-200 bg-white p-3 dark:border-gray-800 dark:bg-gray-900"
					>
						<div class="flex items-center justify-between gap-1 text-[11px] text-gray-500 dark:text-gray-400">
							<span>{$i18n.t('echo.admin.telemetry.drift_tool_errors')}</span>
							<span
								class="font-medium {driftData.metrics.tool_error_rate.alert ||
								driftData.metrics.loop_traces_count.alert
									? 'text-red-600 dark:text-red-400'
									: 'text-gray-500 dark:text-gray-400'}"
							>
								{formatDeltaPct(driftData.metrics.tool_error_rate.delta_pct)}
							</span>
						</div>
						<div class="mt-1 text-lg font-semibold text-gray-900 dark:text-white">
							{(driftData.metrics.tool_error_rate.current * 100).toFixed(1)}%
						</div>
						<div
							class="mt-0.5 text-[11px] {driftData.metrics.loop_traces_count.alert
								? 'font-medium text-amber-700 dark:text-amber-300'
								: 'text-gray-500 dark:text-gray-400'}"
						>
							{$i18n.t('echo.admin.telemetry.drift_loop_traces', {
								count: formatInt(driftData.metrics.loop_traces_count.current)
							})}
						</div>
					</div>

					<div
						class="rounded-lg border border-gray-200 bg-white p-3 dark:border-gray-800 dark:bg-gray-900"
					>
						<div class="flex items-center justify-between gap-1 text-[11px] text-gray-500 dark:text-gray-400">
							<span>{$i18n.t('echo.admin.telemetry.drift_agentivity')}</span>
							<span
								class="font-medium {driftData.metrics.tools_per_turn.alert ||
								driftData.metrics.subagents_per_turn.alert
									? 'text-amber-700 dark:text-amber-300'
									: 'text-gray-500 dark:text-gray-400'}"
							>
								{formatDeltaPct(driftData.metrics.tools_per_turn.delta_pct)}
							</span>
						</div>
						<div class="mt-1 text-lg font-semibold text-gray-900 dark:text-white">
							{driftData.metrics.tools_per_turn.current.toFixed(2)}
						</div>
						<div class="mt-0.5 text-[11px] text-gray-500 dark:text-gray-400">
							{$i18n.t('echo.admin.telemetry.drift_agentivity_sub', {
								sub: driftData.metrics.subagents_per_turn.current.toFixed(2)
							})}
						</div>
					</div>

					<div
						class="rounded-lg border border-gray-200 bg-white p-3 dark:border-gray-800 dark:bg-gray-900"
					>
						<div class="flex items-center justify-between gap-1 text-[11px] text-gray-500 dark:text-gray-400">
							<span>{$i18n.t('echo.admin.telemetry.drift_cascade_rate')}</span>
							<span
								class="font-medium {driftData.metrics.cascade_rate.alert
									? 'text-amber-700 dark:text-amber-300'
									: 'text-gray-500 dark:text-gray-400'}"
							>
								{formatDeltaPct(driftData.metrics.cascade_rate.delta_pct)}
							</span>
						</div>
						<div class="mt-1 text-lg font-semibold text-gray-900 dark:text-white">
							{(driftData.metrics.cascade_rate.current * 100).toFixed(1)}%
						</div>
					</div>

					<div
						class="rounded-lg border border-gray-200 bg-white p-3 dark:border-gray-800 dark:bg-gray-900"
					>
						<div class="flex items-center justify-between gap-1 text-[11px] text-gray-500 dark:text-gray-400">
							<span>{$i18n.t('echo.admin.telemetry.drift_reasoning_ratio')}</span>
							{#if topReasoningDrift}
								<span
									class="font-medium {topReasoningDrift.alert
										? 'text-amber-700 dark:text-amber-300'
										: 'text-gray-500 dark:text-gray-400'}"
								>
									{formatDeltaPct(topReasoningDrift.delta_pct)}
								</span>
							{/if}
						</div>
						{#if topReasoningDrift}
							<div class="mt-1 text-lg font-semibold text-gray-900 dark:text-white">
								{(topReasoningDrift.current_ratio * 100).toFixed(1)}%
							</div>
							<div class="mt-0.5 truncate text-[11px] text-gray-500 dark:text-gray-400">
								{topReasoningDrift.model_id || topReasoningDrift.engine_id}
							</div>
						{:else}
							<div class="mt-1 text-sm font-medium text-gray-400">
								{$i18n.t('echo.admin.telemetry.drift_no_data')}
							</div>
						{/if}
					</div>
				</div>
			</section>
		{/if}

		<!-- Moteurs & Modèles -->
		<section
			class="rounded-lg border border-gray-200 bg-white p-3 dark:border-gray-800 dark:bg-gray-900"
		>
			<h3 class="mb-2 text-xs font-semibold text-gray-900 dark:text-white">
				{$i18n.t('echo.admin.telemetry.section_engines')}
			</h3>
			{#if summary.by_engine.length === 0}
				<p class="py-4 text-center text-xs text-gray-500">
					{$i18n.t('echo.admin.telemetry.empty_data')}
				</p>
			{:else}
				<div class="overflow-x-auto">
					<table class="w-full text-left text-xs">
						<thead class="border-b border-gray-200 text-[11px] text-gray-500 dark:border-gray-800">
							<tr>
								<th class="px-2 py-1.5">{$i18n.t('echo.admin.telemetry.col_engine')}</th>
								<th class="px-2 py-1.5">{$i18n.t('echo.admin.telemetry.col_model')}</th>
								<th class="px-2 py-1.5 text-right">{$i18n.t('echo.admin.telemetry.col_calls')}</th>
								<th class="px-2 py-1.5 text-right">{$i18n.t('echo.admin.telemetry.col_errors')}</th>
								<th class="px-2 py-1.5 text-right">{$i18n.t('echo.admin.telemetry.col_input')}</th>
								<th class="px-2 py-1.5 text-right">{$i18n.t('echo.admin.telemetry.col_cached')}</th>
								<th class="px-2 py-1.5 text-right">{$i18n.t('echo.admin.telemetry.col_output')}</th>
								<th class="px-2 py-1.5 text-right">
									{$i18n.t('echo.admin.telemetry.col_reasoning')}
								</th>
								<th class="px-2 py-1.5 text-right">{$i18n.t('echo.admin.telemetry.col_cost')}</th>
								<th class="px-2 py-1.5 text-right">{$i18n.t('echo.admin.telemetry.col_avg_ms')}</th>
							</tr>
						</thead>
						<tbody class="divide-y divide-gray-100 dark:divide-gray-800">
							{#each summary.by_engine as row}
								<tr>
									<td class="px-2 py-1.5 font-mono text-[11px]">{row.engine_id || '-'}</td>
									<td class="px-2 py-1.5 font-mono text-[11px]">{row.model_id || '-'}</td>
									<td class="px-2 py-1.5 text-right">{formatInt(row.events_count)}</td>
									<td class="px-2 py-1.5 text-right">{formatInt(row.error_count)}</td>
									<td class="px-2 py-1.5 text-right">{formatInt(row.input_tokens)}</td>
									<td class="px-2 py-1.5 text-right">{formatInt(row.cached_tokens)}</td>
									<td class="px-2 py-1.5 text-right">{formatInt(row.output_tokens)}</td>
									<td class="px-2 py-1.5 text-right">{formatInt(row.reasoning_tokens)}</td>
									<td class="px-2 py-1.5 text-right">
										{#if row.is_payg === false}
											<span
												class="rounded bg-gray-100 px-1.5 py-0.5 text-[10px] text-gray-500 dark:bg-gray-800 dark:text-gray-400"
											>
												{$i18n.t('echo.admin.telemetry.non_payg_badge')}
											</span>
										{:else}
											{formatCost(row.cost_converted ?? row.cost_usd)}
										{/if}
									</td>
									<td class="px-2 py-1.5 text-right">{row.avg_duration_ms.toFixed(1)}</td>
								</tr>
							{/each}
						</tbody>
					</table>
				</div>
			{/if}
		</section>

		<!-- Top Outils & Cascades -->
		<div class="grid grid-cols-1 gap-3 xl:grid-cols-2">
			<section
				class="rounded-lg border border-gray-200 bg-white p-3 dark:border-gray-800 dark:bg-gray-900"
			>
				<h3 class="mb-2 text-xs font-semibold text-gray-900 dark:text-white">
					{$i18n.t('echo.admin.telemetry.section_tools')}
				</h3>
				{#if !toolsData || toolsData.tools.length === 0}
					<p class="py-4 text-center text-xs text-gray-500">
						{$i18n.t('echo.admin.telemetry.empty_data')}
					</p>
				{:else}
					<div class="overflow-x-auto">
						<table class="w-full text-left text-xs">
							<thead class="border-b border-gray-200 text-[11px] text-gray-500 dark:border-gray-800">
								<tr>
									<th class="px-2 py-1.5">{$i18n.t('echo.admin.telemetry.col_tool')}</th>
									<th class="px-2 py-1.5 text-right">{$i18n.t('echo.admin.telemetry.col_calls')}</th>
									<th class="px-2 py-1.5 text-right">{$i18n.t('echo.admin.telemetry.col_errors')}</th>
									<th class="px-2 py-1.5 text-right">{$i18n.t('echo.admin.telemetry.col_avg_ms')}</th>
									<th class="px-2 py-1.5 text-right">{$i18n.t('echo.admin.telemetry.col_max_ms')}</th>
								</tr>
							</thead>
							<tbody class="divide-y divide-gray-100 dark:divide-gray-800">
								{#each toolsData.tools as tool}
									<tr>
										<td class="px-2 py-1.5 font-mono text-[11px]">{tool.tool_name || '-'}</td>
										<td class="px-2 py-1.5 text-right">{formatInt(tool.calls)}</td>
										<td class="px-2 py-1.5 text-right">{formatInt(tool.errors)}</td>
										<td class="px-2 py-1.5 text-right">{tool.avg_duration_ms.toFixed(1)}</td>
										<td class="px-2 py-1.5 text-right">{formatInt(tool.max_duration_ms)}</td>
									</tr>
								{/each}
							</tbody>
						</table>
					</div>
				{/if}
			</section>

			<section
				class="rounded-lg border border-gray-200 bg-white p-3 dark:border-gray-800 dark:bg-gray-900"
			>
				<h3 class="mb-2 text-xs font-semibold text-gray-900 dark:text-white">
					{$i18n.t('echo.admin.telemetry.section_cascades')}
				</h3>
				{#if !cascadesData || cascadesData.cascades.length === 0}
					<p class="py-4 text-center text-xs text-gray-500">
						{$i18n.t('echo.admin.telemetry.empty_data')}
					</p>
				{:else}
					<div class="overflow-x-auto">
						<table class="w-full text-left text-xs">
							<thead class="border-b border-gray-200 text-[11px] text-gray-500 dark:border-gray-800">
								<tr>
									<th class="px-2 py-1.5">{$i18n.t('echo.admin.telemetry.col_kind')}</th>
									<th class="px-2 py-1.5">{$i18n.t('echo.admin.telemetry.col_engine')}</th>
									<th class="px-2 py-1.5">{$i18n.t('echo.admin.telemetry.col_model')}</th>
									<th class="px-2 py-1.5">{$i18n.t('echo.admin.telemetry.col_thinking')}</th>
									<th class="px-2 py-1.5">{$i18n.t('echo.admin.telemetry.col_status')}</th>
									<th class="px-2 py-1.5">{$i18n.t('echo.admin.telemetry.col_error_code')}</th>
									<th class="px-2 py-1.5 text-right">{$i18n.t('echo.admin.telemetry.col_count')}</th>
								</tr>
							</thead>
							<tbody class="divide-y divide-gray-100 dark:divide-gray-800">
								{#each cascadesData.cascades as row}
									<tr>
										<td class="px-2 py-1.5 font-mono text-[11px]">{row.kind || '-'}</td>
										<td class="px-2 py-1.5 font-mono text-[11px]">{row.engine_id || '-'}</td>
										<td class="px-2 py-1.5 font-mono text-[11px]">{row.model_id || '-'}</td>
										<td class="px-2 py-1.5">{row.thinking_level || '-'}</td>
										<td class="px-2 py-1.5">{row.status || '-'}</td>
										<td class="px-2 py-1.5 font-mono text-[11px]">{row.error_code || '-'}</td>
										<td class="px-2 py-1.5 text-right">{formatInt(row.events_count)}</td>
									</tr>
								{/each}
							</tbody>
						</table>
					</div>
				{/if}
			</section>
		</div>

		<!-- Audit Immuable (HMAC-SHA256) -->
		<section
			class="space-y-3 rounded-lg border border-gray-200 bg-white p-3 dark:border-gray-800 dark:bg-gray-900"
		>
			<div class="flex flex-wrap items-center justify-between gap-2">
				<h3 class="text-xs font-semibold text-gray-900 dark:text-white">
					{$i18n.t('echo.admin.telemetry.section_audit')}
				</h3>
				<div class="flex flex-wrap items-center gap-2">
					<select
						bind:value={outcomeFilter}
						on:change={handleOutcomeChange}
						aria-label={$i18n.t('echo.admin.telemetry.filter_outcome')}
						class="rounded-md border border-gray-200 bg-transparent px-2 py-1 text-xs outline-none dark:border-gray-700 dark:bg-gray-900"
					>
						<option value="">{$i18n.t('echo.admin.telemetry.outcome_all')}</option>
						<option value="ok">{$i18n.t('echo.admin.telemetry.outcome_ok')}</option>
						<option value="denied">{$i18n.t('echo.admin.telemetry.outcome_denied')}</option>
						<option value="error">{$i18n.t('echo.admin.telemetry.outcome_error')}</option>
					</select>

					<button
						type="button"
						on:click={handleVerify}
						disabled={verifying}
						class="rounded-md border border-gray-200 px-2.5 py-1 text-xs font-medium text-gray-700 hover:bg-gray-50 disabled:opacity-50 dark:border-gray-700 dark:text-gray-200 dark:hover:bg-gray-800"
					>
						{$i18n.t('echo.admin.telemetry.btn_verify')}
					</button>

					<button
						type="button"
						on:click={handleExport}
						disabled={exporting}
						class="rounded-md border border-gray-200 px-2.5 py-1 text-xs font-medium text-gray-700 hover:bg-gray-50 disabled:opacity-50 dark:border-gray-700 dark:text-gray-200 dark:hover:bg-gray-800"
					>
						{$i18n.t('echo.admin.telemetry.btn_export')}
					</button>
				</div>
			</div>

			{#if verifyError}
				<div
					class="rounded-md border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-700 dark:border-red-900 dark:bg-red-950/40 dark:text-red-300"
				>
					{verifyError}
				</div>
			{/if}

			{#if exportError}
				<div
					class="rounded-md border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-700 dark:border-red-900 dark:bg-red-950/40 dark:text-red-300"
				>
					{exportError}
				</div>
			{/if}

			{#if verifyResult}
				<div
					class="rounded-md border px-3 py-2 text-xs"
					class:border-emerald-200={verifyResult.valid && verifyResult.db_exists}
					class:bg-emerald-50={verifyResult.valid && verifyResult.db_exists}
					class:text-emerald-800={verifyResult.valid && verifyResult.db_exists}
					class:dark:border-emerald-900={verifyResult.valid && verifyResult.db_exists}
					class:dark:bg-emerald-950={verifyResult.valid && verifyResult.db_exists}
					class:dark:text-emerald-200={verifyResult.valid && verifyResult.db_exists}
					class:border-gray-200={!verifyResult.db_exists}
					class:bg-gray-50={!verifyResult.db_exists}
					class:text-gray-700={!verifyResult.db_exists}
					class:dark:border-gray-800={!verifyResult.db_exists}
					class:dark:bg-gray-800={!verifyResult.db_exists}
					class:dark:text-gray-300={!verifyResult.db_exists}
					class:border-red-200={!verifyResult.valid}
					class:bg-red-50={!verifyResult.valid}
					class:text-red-700={!verifyResult.valid}
					class:dark:border-red-900={!verifyResult.valid}
					class:dark:bg-red-950={!verifyResult.valid}
					class:dark:text-red-300={!verifyResult.valid}
				>
					{#if !verifyResult.db_exists}
						{$i18n.t('echo.admin.telemetry.verify_absent')}
					{:else if verifyResult.valid}
						{$i18n.t('echo.admin.telemetry.verify_valid', {
							events: formatInt(verifyResult.events_checked),
							seals: formatInt(verifyResult.seals_checked),
							mode: verifyResult.hmac_mode
						})}
					{:else}
						<div>
							{$i18n.t('echo.admin.telemetry.verify_invalid', {
								count: verifyResult.errors.length
							})}
						</div>
						{#if verifyResult.errors.length > 0}
							<div class="mt-1 font-mono text-[11px]">{verifyResult.errors.join(', ')}</div>
						{/if}
					{/if}
				</div>
			{/if}

			{#if !auditData || auditData.events.length === 0}
				<p class="py-4 text-center text-xs text-gray-500">
					{$i18n.t('echo.admin.telemetry.empty_data')}
				</p>
			{:else}
				<div class="overflow-x-auto">
					<table class="w-full text-left text-xs">
						<thead class="border-b border-gray-200 text-[11px] text-gray-500 dark:border-gray-800">
							<tr>
								<th class="px-2 py-1.5">{$i18n.t('echo.admin.telemetry.col_seq')}</th>
								<th class="px-2 py-1.5">{$i18n.t('echo.admin.telemetry.col_time')}</th>
								<th class="px-2 py-1.5">{$i18n.t('echo.admin.telemetry.col_event_type')}</th>
								<th class="px-2 py-1.5">{$i18n.t('echo.admin.telemetry.col_service')}</th>
								<th class="px-2 py-1.5">{$i18n.t('echo.admin.telemetry.col_actor')}</th>
								<th class="px-2 py-1.5">{$i18n.t('echo.admin.telemetry.col_action')}</th>
								<th class="px-2 py-1.5">{$i18n.t('echo.admin.telemetry.col_outcome')}</th>
								<th class="px-2 py-1.5">{$i18n.t('echo.admin.telemetry.col_hash')}</th>
							</tr>
						</thead>
						<tbody class="divide-y divide-gray-100 dark:divide-gray-800">
							{#each auditData.events as ev}
								<tr>
									<td class="px-2 py-1.5 font-mono text-[11px]">{ev.seq}</td>
									<td class="whitespace-nowrap px-2 py-1.5 text-[11px]">
										{formatTimestamp(ev.ts)}
									</td>
									<td class="px-2 py-1.5 font-mono text-[11px]">{ev.event_type}</td>
									<td class="px-2 py-1.5 font-mono text-[11px]">{ev.service}</td>
									<td class="px-2 py-1.5 font-mono text-[11px]">{ev.actor_id || '-'}</td>
									<td class="px-2 py-1.5">{ev.action || '-'}</td>
									<td class="px-2 py-1.5">{ev.outcome || '-'}</td>
									<td class="px-2 py-1.5 font-mono text-[11px]">{shortHash(ev.entry_hash)}</td>
								</tr>
							{/each}
						</tbody>
					</table>
				</div>

				<div class="flex items-center justify-between pt-1 text-[11px] text-gray-500">
					<span>
						{$i18n.t('echo.admin.telemetry.pagination_info', {
							shown: auditShown,
							total: auditData.total
						})}
					</span>
					<div class="flex items-center gap-2">
						<button
							type="button"
							on:click={() => goAuditPage(-1)}
							disabled={auditOffset === 0}
							class="rounded border border-gray-200 px-2 py-0.5 disabled:opacity-40 dark:border-gray-700"
						>
							{$i18n.t('echo.admin.telemetry.btn_prev')}
						</button>
						<button
							type="button"
							on:click={() => goAuditPage(1)}
							disabled={auditOffset + AUDIT_PAGE_SIZE >= auditData.total}
							class="rounded border border-gray-200 px-2 py-0.5 disabled:opacity-40 dark:border-gray-700"
						>
							{$i18n.t('echo.admin.telemetry.btn_next')}
						</button>
					</div>
				</div>
			{/if}

			{#if auditData && auditData.seals.length > 0}
				<div class="border-t border-gray-200 pt-2 dark:border-gray-800">
					<h4 class="mb-1.5 text-[11px] font-semibold text-gray-600 dark:text-gray-300">
						{$i18n.t('echo.admin.telemetry.section_seals')}
					</h4>
					<div class="overflow-x-auto">
						<table class="w-full text-left text-[11px]">
							<thead class="text-gray-500">
								<tr>
									<th class="px-2 py-1">{$i18n.t('echo.admin.telemetry.col_seq')}</th>
									<th class="px-2 py-1">{$i18n.t('echo.admin.telemetry.col_time')}</th>
									<th class="px-2 py-1">{$i18n.t('echo.admin.telemetry.col_seal_range')}</th>
									<th class="px-2 py-1 text-right">{$i18n.t('echo.admin.telemetry.col_count')}</th>
									<th class="px-2 py-1">{$i18n.t('echo.admin.telemetry.col_reason')}</th>
									<th class="px-2 py-1">{$i18n.t('echo.admin.telemetry.col_hash')}</th>
								</tr>
							</thead>
							<tbody class="divide-y divide-gray-100 dark:divide-gray-800">
								{#each auditData.seals as seal}
									<tr>
										<td class="px-2 py-1 font-mono">#{seal.seal_id}</td>
										<td class="whitespace-nowrap px-2 py-1">{formatTimestamp(seal.sealed_at)}</td>
										<td class="px-2 py-1 font-mono">{seal.first_seq}–{seal.last_seq}</td>
										<td class="px-2 py-1 text-right">{formatInt(seal.event_count)}</td>
										<td class="px-2 py-1">{seal.reason}</td>
										<td class="px-2 py-1 font-mono">{shortHash(seal.seal_hmac)}</td>
									</tr>
								{/each}
							</tbody>
						</table>
					</div>
				</div>
			{/if}
		</section>
	{/if}
	{/if}
</div>
