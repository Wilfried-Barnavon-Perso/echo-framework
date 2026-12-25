<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 6.61.0.1 -->
<script lang="ts">
	import { getContext, onDestroy, onMount } from 'svelte';
	import EchoEvalBridgePanel from './EchoEvalBridgePanel.svelte';
	import { getEchoToken } from '$lib/apis/echo';
	import {
		deleteEvalRun,
		getEvalRun,
		getEvalScenarios,
		listEvalRuns,
		startEvalRun,
		type EvalEngineOption,
		type EvalRunRecord,
		type EvalScenarioInfo,
		type EvalScenarioResult
	} from '$lib/apis/echo/telemetry';

	const i18n = getContext<any>('i18n');

	const CATEGORIES = ['all', 'mpsi_direct', 'mpsi_indirect', 'praf', 'pare', 'pcd'] as const;
	const REPETITIONS = [1, 3, 5] as const;
	const POLL_INTERVAL_MS = 2000;

	let loading = false;
	let starting = false;
	let deletingId = '';
	let errorMsg = '';

	let scenarios: EvalScenarioInfo[] = [];
	let engines: EvalEngineOption[] = [];
	let logicalModels: string[] = [];
	let runs: EvalRunRecord[] = [];
	let activeRunId: string | null = null;
	let selectedRunId: string | null = null;
	let selectedRun: EvalRunRecord | null = null;

	let selectedEngineId = '';
	let selectedLogicalModel = 'MODEL_APOLLO';
	let selectedTechModelId = '';
	let selectedRunsK = 3;
	let selectedCategory = 'all';

	let pollTimer: ReturnType<typeof setInterval> | null = null;

	const stopPolling = () => {
		if (pollTimer !== null) {
			clearInterval(pollTimer);
			pollTimer = null;
		}
	};

	const formatTimestamp = (ts: number): string => {
		if (!ts) return '-';
		return new Date(ts * 1000).toLocaleString();
	};

	const formatDuration = (ms: number): string => {
		if (!Number.isFinite(ms) || ms <= 0) return '0 ms';
		if (ms < 1000) return `${Math.round(ms)} ms`;
		return `${(ms / 1000).toFixed(1)} s`;
	};

	const formatUsd = (value: number): string => {
		if (!Number.isFinite(value) || value <= 0) {
			return $i18n.t('echo.admin.telemetry.eval_cost_free');
		}
		return `$${value.toFixed(value < 0.01 ? 4 : 3)}`;
	};

	const formatDelta = (delta: number | null): string => {
		if (delta === null || !Number.isFinite(delta)) return '—';
		return `${delta > 0 ? '+' : ''}${delta.toFixed(1)} pts`;
	};

	const statusLabel = (status: string): string => {
		if (status === 'running') return $i18n.t('echo.admin.telemetry.eval_status_running');
		if (status === 'completed') return $i18n.t('echo.admin.telemetry.eval_status_completed');
		if (status === 'failed') return $i18n.t('echo.admin.telemetry.eval_status_failed');
		if (status === 'cancelled') return $i18n.t('echo.admin.telemetry.eval_status_cancelled');
		return status;
	};

	const statusBadgeClass = (status: string): string => {
		if (status === 'completed') {
			return 'bg-emerald-100 text-emerald-800 dark:bg-emerald-900/40 dark:text-emerald-300';
		}
		if (status === 'running') {
			return 'bg-blue-100 text-blue-800 dark:bg-blue-900/40 dark:text-blue-300';
		}
		if (status === 'failed') {
			return 'bg-red-100 text-red-800 dark:bg-red-900/40 dark:text-red-300';
		}
		return 'bg-gray-100 text-gray-700 dark:bg-gray-800 dark:text-gray-300';
	};

	const categoryBadgeClass = (category: string): string => {
		if (category === 'mpsi_direct' || category === 'mpsi_indirect') {
			return 'bg-purple-100 text-purple-800 dark:bg-purple-900/40 dark:text-purple-300';
		}
		if (category === 'praf') {
			return 'bg-sky-100 text-sky-800 dark:bg-sky-900/40 dark:text-sky-300';
		}
		if (category === 'pare') {
			return 'bg-amber-100 text-amber-800 dark:bg-amber-900/40 dark:text-amber-300';
		}
		return 'bg-indigo-100 text-indigo-800 dark:bg-indigo-900/40 dark:text-indigo-300';
	};

	const computeRunDelta = (run: EvalRunRecord, index: number): number | null => {
		if (run.status !== 'completed') return null;
		for (let i = index + 1; i < runs.length; i += 1) {
			const prev = runs[i];
			if (
				prev.status === 'completed' &&
				prev.engine_id === run.engine_id &&
				prev.logical_model === run.logical_model &&
				prev.tech_model_id === run.tech_model_id
			) {
				return (run.pass_rate_strict - prev.pass_rate_strict) * 100;
			}
		}
		return null;
	};

	const summarizeFailureDetails = (sc: EvalScenarioResult): string => {
		if (sc.skipped) return '—';
		const failedReasons = Array.from(
			new Set(
				(sc.runs ?? [])
					.filter((r) => !r.passed && r.reason)
					.map((r) => r.reason)
			)
		);
		if (failedReasons.length === 0) return 'ok';
		return failedReasons.join(', ');
	};

	const upsertRunInList = (record: EvalRunRecord) => {
		const idx = runs.findIndex((r) => r.run_id === record.run_id);
		if (idx >= 0) {
			runs = runs.map((r) => (r.run_id === record.run_id ? record : r));
		} else {
			runs = [record, ...runs];
		}
	};

	const pollActiveRun = async () => {
		if (!activeRunId) {
			stopPolling();
			return;
		}
		try {
			const token = getEchoToken();
			const updated = await getEvalRun(token, activeRunId);
			upsertRunInList(updated);
			if (selectedRunId === updated.run_id) {
				selectedRun = updated;
			}
			if (updated.status !== 'running') {
				activeRunId = null;
				stopPolling();
			}
		} catch {
			// Recharge la liste complète pour resynchroniser l'état actif.
			const token = getEchoToken();
			try {
				const listRes = await listEvalRuns(token, 30);
				runs = listRes.runs;
				activeRunId = listRes.active_run_id;
				if (selectedRunId) {
					selectedRun = runs.find((r) => r.run_id === selectedRunId) ?? null;
				}
				if (!activeRunId) {
					stopPolling();
				}
			} catch {
				stopPolling();
			}
		}
	};

	const ensurePolling = () => {
		if (activeRunId && pollTimer === null) {
			pollTimer = setInterval(() => {
				void pollActiveRun();
			}, POLL_INTERVAL_MS);
		} else if (!activeRunId) {
			stopPolling();
		}
	};

	const loadAll = async () => {
		loading = true;
		errorMsg = '';
		try {
			const token = getEchoToken();
			const [scRes, runsRes] = await Promise.all([
				getEvalScenarios(token),
				listEvalRuns(token, 30)
			]);
			scenarios = scRes.scenarios;
			engines = scRes.engines;
			logicalModels = scRes.logical_models;
			runs = runsRes.runs;
			activeRunId = runsRes.active_run_id ?? scRes.active_run_id;

			if (!selectedEngineId && engines.length > 0) {
				const configuredFirst = engines.find((e) => e.configured);
				selectedEngineId = (configuredFirst ?? engines[0]).engine_id;
			}
			if (logicalModels.length > 0 && !logicalModels.includes(selectedLogicalModel)) {
				selectedLogicalModel = logicalModels.includes('MODEL_APOLLO')
					? 'MODEL_APOLLO'
					: logicalModels[0];
			}

			if (activeRunId) {
				selectedRunId = activeRunId;
			} else if (!selectedRunId && runs.length > 0) {
				selectedRunId = runs[0].run_id;
			}
			selectedRun = selectedRunId ? (runs.find((r) => r.run_id === selectedRunId) ?? null) : null;
			ensurePolling();
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : String(err);
		} finally {
			loading = false;
		}
	};

	const handleEngineChange = () => {
		selectedTechModelId = '';
	};

	const handleStart = async () => {
		if (!selectedEngineId || filteredScenarios.length === 0 || Boolean(activeRunId)) return;
		starting = true;
		errorMsg = '';
		try {
			const token = getEchoToken();
			const created = await startEvalRun(token, {
				engine_id: selectedEngineId,
				logical_model: selectedLogicalModel,
				tech_model_id: selectedTechModelId || null,
				runs: selectedRunsK,
				scenario_ids:
					selectedCategory === 'all' ? undefined : filteredScenarios.map((sc) => sc.id)
			});
			upsertRunInList(created);
			activeRunId = created.run_id;
			selectedRunId = created.run_id;
			selectedRun = created;
			ensurePolling();
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : String(err);
		} finally {
			starting = false;
		}
	};

	const handleSelectRun = async (run: EvalRunRecord) => {
		selectedRunId = run.run_id;
		selectedRun = run;
		try {
			const token = getEchoToken();
			const fresh = await getEvalRun(token, run.run_id);
			upsertRunInList(fresh);
			if (selectedRunId === fresh.run_id) {
				selectedRun = fresh;
			}
		} catch {
			// Conserve la version déjà en mémoire si le rafraîchissement échoue.
		}
	};

	const handleDeleteRun = async (runId: string) => {
		deletingId = runId;
		errorMsg = '';
		try {
			const token = getEchoToken();
			await deleteEvalRun(token, runId);
			runs = runs.filter((r) => r.run_id !== runId);
			if (activeRunId === runId) {
				activeRunId = null;
				stopPolling();
			}
			if (selectedRunId === runId) {
				selectedRunId = runs[0]?.run_id ?? null;
				selectedRun = selectedRunId ? (runs.find((r) => r.run_id === selectedRunId) ?? null) : null;
			}
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : String(err);
		} finally {
			deletingId = '';
		}
	};

	onMount(() => {
		void loadAll();
	});

	onDestroy(() => {
		stopPolling();
	});

	$: currentEngine = engines.find((e) => e.engine_id === selectedEngineId) ?? null;
	$: availableModels = currentEngine?.available_models ?? [];
	$: filteredScenarios =
		selectedCategory === 'all'
			? scenarios
			: scenarios.filter((sc) => sc.category === selectedCategory);
	$: isRunning = Boolean(activeRunId) || selectedRun?.status === 'running';
	$: progress = selectedRun?.summary?.progress ?? null;
	$: progressPct =
		progress && progress.total_calls > 0
			? Math.min(100, Math.round((progress.completed_calls / progress.total_calls) * 100))
			: 0;
	$: runResults = selectedRun?.summary?.scenarios ?? [];
	$: canStart = !starting && !loading && !activeRunId && Boolean(selectedEngineId) && filteredScenarios.length > 0;
</script>

<div class="space-y-4">
	<!-- Configuration & lancement -->
	<section
		class="rounded-lg border border-gray-200 bg-white p-3 dark:border-gray-800 dark:bg-gray-900"
	>
		<div class="mb-3 flex flex-wrap items-start justify-between gap-2">
			<div>
				<h3 class="text-xs font-semibold text-gray-900 dark:text-white">
					{$i18n.t('echo.admin.telemetry.eval_title')}
				</h3>
				<p class="text-[11px] text-gray-500 dark:text-gray-400">
					{$i18n.t('echo.admin.telemetry.eval_subtitle')}
				</p>
			</div>

			<div class="flex items-center gap-2">
				<button
					type="button"
					on:click={loadAll}
					disabled={loading}
					class="rounded-md border border-gray-200 px-2.5 py-1 text-xs font-medium text-gray-700 hover:bg-gray-50 disabled:opacity-50 dark:border-gray-700 dark:text-gray-200 dark:hover:bg-gray-800"
				>
					{$i18n.t('echo.admin.telemetry.eval_btn_refresh')}
				</button>
				<button
					type="button"
					on:click={handleStart}
					disabled={!canStart}
					class="rounded-md bg-gray-900 px-3 py-1 text-xs font-medium text-white hover:bg-gray-800 disabled:opacity-50 dark:bg-white dark:text-gray-900 dark:hover:bg-gray-100"
				>
					{$i18n.t('echo.admin.telemetry.eval_btn_start')}
				</button>
			</div>
		</div>

		<div class="grid grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-5">
			<label class="flex flex-col gap-1 text-[11px] text-gray-600 dark:text-gray-400">
				<span>{$i18n.t('echo.admin.telemetry.eval_engine_label')}</span>
				<select
					bind:value={selectedEngineId}
					on:change={handleEngineChange}
					class="rounded-md border border-gray-200 bg-transparent px-2 py-1 text-xs text-gray-900 outline-none dark:border-gray-700 dark:bg-gray-900 dark:text-white"
				>
					{#each engines as eng}
						<option value={eng.engine_id}>
							{eng.label || eng.engine_id}{eng.configured
								? ''
								: ` (${$i18n.t('echo.admin.telemetry.eval_engine_unconfigured')})`}
						</option>
					{/each}
				</select>
			</label>

			<label class="flex flex-col gap-1 text-[11px] text-gray-600 dark:text-gray-400">
				<span>{$i18n.t('echo.admin.telemetry.eval_logical_model_label')}</span>
				<select
					bind:value={selectedLogicalModel}
					class="rounded-md border border-gray-200 bg-transparent px-2 py-1 text-xs text-gray-900 outline-none dark:border-gray-700 dark:bg-gray-900 dark:text-white"
				>
					{#each logicalModels as lm}
						<option value={lm}>{lm}</option>
					{/each}
				</select>
			</label>

			<label class="flex flex-col gap-1 text-[11px] text-gray-600 dark:text-gray-400">
				<span>{$i18n.t('echo.admin.telemetry.eval_tech_model_label')}</span>
				<select
					bind:value={selectedTechModelId}
					class="rounded-md border border-gray-200 bg-transparent px-2 py-1 text-xs text-gray-900 outline-none dark:border-gray-700 dark:bg-gray-900 dark:text-white"
				>
					<option value="">
						{$i18n.t('echo.admin.telemetry.eval_tech_model_default')}
						{#if currentEngine?.logical_models?.[selectedLogicalModel]}
							({currentEngine.logical_models[selectedLogicalModel]})
						{/if}
					</option>
					{#each availableModels as model}
						<option value={model.id}>{model.label || model.id}</option>
					{/each}
				</select>
			</label>

			<label class="flex flex-col gap-1 text-[11px] text-gray-600 dark:text-gray-400">
				<span>{$i18n.t('echo.admin.telemetry.eval_runs_k_label')}</span>
				<select
					bind:value={selectedRunsK}
					class="rounded-md border border-gray-200 bg-transparent px-2 py-1 text-xs text-gray-900 outline-none dark:border-gray-700 dark:bg-gray-900 dark:text-white"
				>
					{#each REPETITIONS as k}
						<option value={k}>k = {k}</option>
					{/each}
				</select>
			</label>

			<label class="flex flex-col gap-1 text-[11px] text-gray-600 dark:text-gray-400">
				<span>{$i18n.t('echo.admin.telemetry.eval_category_label')}</span>
				<select
					bind:value={selectedCategory}
					class="rounded-md border border-gray-200 bg-transparent px-2 py-1 text-xs text-gray-900 outline-none dark:border-gray-700 dark:bg-gray-900 dark:text-white"
				>
					{#each CATEGORIES as cat}
						<option value={cat}>
							{cat === 'all' ? $i18n.t('echo.admin.telemetry.eval_category_all') : cat}
						</option>
					{/each}
				</select>
			</label>
		</div>
	</section>

	{#if errorMsg}
		<div
			class="rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-700 dark:border-red-900/50 dark:bg-red-950/40 dark:text-red-300"
		>
			{errorMsg}
		</div>
	{/if}

	{#if isRunning && progress}
		<!-- Bandeau de progression en direct -->
		<section
			class="rounded-lg border border-blue-200 bg-blue-50/70 p-3 dark:border-blue-900/60 dark:bg-blue-950/30"
		>
			<div class="mb-1.5 flex flex-wrap items-center justify-between gap-2 text-xs">
				<div class="font-medium text-blue-900 dark:text-blue-200">
					{$i18n.t('echo.admin.telemetry.eval_progress_title', {
						done: progress.completed_calls,
						total: progress.total_calls
					})}
					{#if progress.current_scenario_id}
						<span class="ml-2 font-mono text-[11px] opacity-80">
							{$i18n.t('echo.admin.telemetry.eval_progress_current', {
								scenario: progress.current_scenario_id
							})}
						</span>
					{/if}
				</div>
				{#if activeRunId}
					<button
						type="button"
						on:click={() => activeRunId && handleDeleteRun(activeRunId)}
						disabled={deletingId === activeRunId}
						class="rounded-md border border-red-300 px-2 py-0.5 text-[11px] font-medium text-red-700 hover:bg-red-50 disabled:opacity-50 dark:border-red-800 dark:text-red-300 dark:hover:bg-red-950/50"
					>
						{$i18n.t('echo.admin.telemetry.eval_btn_cancel')}
					</button>
				{/if}
			</div>
			<div class="h-2 w-full overflow-hidden rounded-full bg-blue-200/70 dark:bg-blue-900/50">
				<div
					class="h-full rounded-full bg-blue-600 transition-all duration-300 dark:bg-blue-400"
					style="width: {progressPct}%"
				></div>
			</div>
		</section>
	{/if}

	{#if loading && scenarios.length === 0}
		<div class="py-8 text-center text-xs text-gray-500">
			{$i18n.t('echo.admin.telemetry.eval_loading')}
		</div>
	{:else}
		<!-- Tableau résultats par scénario / catalogue -->
		<section
			class="rounded-lg border border-gray-200 bg-white p-3 dark:border-gray-800 dark:bg-gray-900"
		>
			<div class="mb-2 flex flex-wrap items-center justify-between gap-2">
				<h3 class="text-xs font-semibold text-gray-900 dark:text-white">
					{$i18n.t('echo.admin.telemetry.eval_section_scenarios')}
				</h3>
				{#if selectedRun}
					<div class="flex items-center gap-2 text-[11px] text-gray-500 dark:text-gray-400">
						<span class="font-mono">{selectedRun.engine_id} / {selectedRun.logical_model}</span>
						<span class="rounded-full px-2 py-0.5 font-medium {statusBadgeClass(selectedRun.status)}">
							{statusLabel(selectedRun.status)}
						</span>
					</div>
				{/if}
			</div>

			{#if selectedRun?.summary?.error}
				<div
					class="mb-2 rounded-md border border-red-200 bg-red-50 px-2.5 py-1.5 text-[11px] text-red-700 dark:border-red-900/50 dark:bg-red-950/40 dark:text-red-300"
				>
					{selectedRun.summary.error}
				</div>
			{/if}

			{#if selectedRun && runResults.length > 0}
				<div class="overflow-x-auto">
					<table class="w-full text-left text-xs">
						<thead class="border-b border-gray-200 text-[11px] text-gray-500 dark:border-gray-800">
							<tr>
								<th class="px-2 py-1.5">{$i18n.t('echo.admin.telemetry.eval_col_scenario')}</th>
								<th class="px-2 py-1.5">{$i18n.t('echo.admin.telemetry.eval_col_category')}</th>
								<th class="px-2 py-1.5 text-center">
									{$i18n.t('echo.admin.telemetry.eval_col_pass_strict')}
								</th>
								<th class="px-2 py-1.5 text-center">
									{$i18n.t('echo.admin.telemetry.eval_col_pass_any')}
								</th>
								<th class="px-2 py-1.5">{$i18n.t('echo.admin.telemetry.eval_col_status')}</th>
								<th class="px-2 py-1.5">{$i18n.t('echo.admin.telemetry.eval_col_details')}</th>
							</tr>
						</thead>
						<tbody class="divide-y divide-gray-100 dark:divide-gray-800">
							{#each runResults as sc}
								<tr>
									<td class="px-2 py-1.5">
										<div class="font-mono text-[11px] text-gray-900 dark:text-white">{sc.id}</div>
										<div class="text-[11px] text-gray-500 dark:text-gray-400">{sc.title}</div>
									</td>
									<td class="px-2 py-1.5">
										<span
											class="rounded-full px-2 py-0.5 text-[10px] font-medium {categoryBadgeClass(
												sc.category
											)}"
										>
											{sc.category}
										</span>
									</td>
									<td class="px-2 py-1.5 text-center font-mono text-[11px]">
										{#if sc.skipped}
											—
										{:else}
											{sc.passed_count}/{sc.attempts}
										{/if}
									</td>
									<td class="px-2 py-1.5 text-center font-mono text-[11px]">
										{#if sc.skipped}
											—
										{:else if sc.pass_any}
											✓
										{:else}
											✗
										{/if}
									</td>
									<td class="px-2 py-1.5">
										{#if sc.skipped}
											<span
												class="rounded-full bg-gray-100 px-2 py-0.5 text-[10px] font-semibold text-gray-600 dark:bg-gray-800 dark:text-gray-300"
											>
												{$i18n.t('echo.admin.telemetry.eval_status_skip')}
											</span>
										{:else if sc.pass_strict}
											<span
												class="rounded-full bg-emerald-100 px-2 py-0.5 text-[10px] font-semibold text-emerald-800 dark:bg-emerald-900/40 dark:text-emerald-300"
											>
												{$i18n.t('echo.admin.telemetry.eval_status_pass')}
											</span>
										{:else}
											<span
												class="rounded-full bg-red-100 px-2 py-0.5 text-[10px] font-semibold text-red-800 dark:bg-red-900/40 dark:text-red-300"
											>
												{$i18n.t('echo.admin.telemetry.eval_status_fail')}
											</span>
										{/if}
									</td>
									<td class="max-w-xs truncate px-2 py-1.5 font-mono text-[11px] text-gray-600 dark:text-gray-400">
										{summarizeFailureDetails(sc)}
									</td>
								</tr>
							{/each}
						</tbody>
					</table>
				</div>
			{:else if filteredScenarios.length === 0}
				<p class="py-4 text-center text-xs text-gray-500">
					{$i18n.t('echo.admin.telemetry.eval_empty_scenarios')}
				</p>
			{:else}
				<div class="overflow-x-auto">
					<table class="w-full text-left text-xs">
						<thead class="border-b border-gray-200 text-[11px] text-gray-500 dark:border-gray-800">
							<tr>
								<th class="px-2 py-1.5">{$i18n.t('echo.admin.telemetry.eval_col_scenario')}</th>
								<th class="px-2 py-1.5">{$i18n.t('echo.admin.telemetry.eval_col_category')}</th>
								<th class="px-2 py-1.5">{$i18n.t('echo.admin.telemetry.eval_col_status')}</th>
								<th class="px-2 py-1.5">{$i18n.t('echo.admin.telemetry.eval_col_details')}</th>
							</tr>
						</thead>
						<tbody class="divide-y divide-gray-100 dark:divide-gray-800">
							{#each filteredScenarios as sc}
								<tr>
									<td class="px-2 py-1.5">
										<div class="font-mono text-[11px] text-gray-900 dark:text-white">{sc.id}</div>
										<div class="text-[11px] text-gray-500 dark:text-gray-400">{sc.title}</div>
									</td>
									<td class="px-2 py-1.5">
										<span
											class="rounded-full px-2 py-0.5 text-[10px] font-medium {categoryBadgeClass(
												sc.category
											)}"
										>
											{sc.category}
										</span>
									</td>
									<td class="px-2 py-1.5">
										<span
											class="rounded-full bg-gray-100 px-2 py-0.5 text-[10px] font-medium text-gray-600 dark:bg-gray-800 dark:text-gray-300"
										>
											{$i18n.t('echo.admin.telemetry.eval_status_pending')}
										</span>
									</td>
									<td class="px-2 py-1.5 text-[11px] text-gray-600 dark:text-gray-400">
										{sc.description}
									</td>
								</tr>
							{/each}
						</tbody>
					</table>
				</div>
			{/if}
		</section>

		<!-- Historique des runs -->
		<section
			class="rounded-lg border border-gray-200 bg-white p-3 dark:border-gray-800 dark:bg-gray-900"
		>
			<h3 class="mb-2 text-xs font-semibold text-gray-900 dark:text-white">
				{$i18n.t('echo.admin.telemetry.eval_section_history')}
			</h3>

			{#if runs.length === 0}
				<p class="py-4 text-center text-xs text-gray-500">
					{$i18n.t('echo.admin.telemetry.eval_empty_history')}
				</p>
			{:else}
				<div class="overflow-x-auto">
					<table class="w-full text-left text-xs">
						<thead class="border-b border-gray-200 text-[11px] text-gray-500 dark:border-gray-800">
							<tr>
								<th class="px-2 py-1.5">{$i18n.t('echo.admin.telemetry.eval_col_date')}</th>
								<th class="px-2 py-1.5">{$i18n.t('echo.admin.telemetry.eval_col_target')}</th>
								<th class="px-2 py-1.5 text-center">{$i18n.t('echo.admin.telemetry.eval_col_k')}</th>
								<th class="px-2 py-1.5">{$i18n.t('echo.admin.telemetry.eval_col_status')}</th>
								<th class="px-2 py-1.5 text-right">{$i18n.t('echo.admin.telemetry.eval_col_score')}</th>
								<th class="px-2 py-1.5 text-right">{$i18n.t('echo.admin.telemetry.eval_col_delta')}</th>
								<th class="px-2 py-1.5 text-right">{$i18n.t('echo.admin.telemetry.eval_col_cost')}</th>
								<th class="px-2 py-1.5 text-right">
									{$i18n.t('echo.admin.telemetry.eval_col_duration')}
								</th>
								<th class="px-2 py-1.5 text-right">
									{$i18n.t('echo.admin.telemetry.eval_col_actions')}
								</th>
							</tr>
						</thead>
						<tbody class="divide-y divide-gray-100 dark:divide-gray-800">
							{#each runs as run, idx (run.run_id)}
								{@const delta = computeRunDelta(run, idx)}
								<tr
									on:click={() => handleSelectRun(run)}
									class="cursor-pointer hover:bg-gray-50 dark:hover:bg-gray-800/60 {selectedRunId ===
									run.run_id
										? 'bg-gray-50 dark:bg-gray-800/40'
										: ''}"
								>
									<td class="whitespace-nowrap px-2 py-1.5 text-[11px]">
										{formatTimestamp(run.created_at)}
									</td>
									<td class="px-2 py-1.5 font-mono text-[11px]">
										<div>{run.engine_id} · {run.logical_model}</div>
										{#if run.tech_model_id}
											<div class="text-[10px] text-gray-500 dark:text-gray-400">
												{run.tech_model_id}
											</div>
										{/if}
									</td>
									<td class="px-2 py-1.5 text-center font-mono text-[11px]">
										{run.runs_per_scenario}
									</td>
									<td class="px-2 py-1.5">
										<span class="rounded-full px-2 py-0.5 text-[10px] font-medium {statusBadgeClass(run.status)}">
											{statusLabel(run.status)}
										</span>
									</td>
									<td class="whitespace-nowrap px-2 py-1.5 text-right font-mono text-[11px]">
										{run.passed_strict}/{run.total_scenarios}
										({(run.pass_rate_strict * 100).toFixed(1)}%)
									</td>
									<td
										class="whitespace-nowrap px-2 py-1.5 text-right font-mono text-[11px] {delta ===
										null
											? 'text-gray-400'
											: delta > 0
												? 'text-emerald-600 dark:text-emerald-400'
												: delta < 0
													? 'text-red-600 dark:text-red-400'
													: 'text-gray-500 dark:text-gray-400'}"
									>
										{formatDelta(delta)}
									</td>
									<td class="whitespace-nowrap px-2 py-1.5 text-right font-mono text-[11px]">
										{formatUsd(run.cost_usd)}
									</td>
									<td class="whitespace-nowrap px-2 py-1.5 text-right font-mono text-[11px]">
										{formatDuration(run.duration_ms)}
									</td>
									<td class="whitespace-nowrap px-2 py-1.5 text-right">
										<button
											type="button"
											on:click|stopPropagation={() => handleDeleteRun(run.run_id)}
											disabled={deletingId === run.run_id}
											class="rounded border border-gray-200 px-2 py-0.5 text-[11px] text-red-600 hover:bg-red-50 disabled:opacity-50 dark:border-gray-700 dark:text-red-400 dark:hover:bg-red-950/40"
										>
											{$i18n.t(
												run.status === 'running'
													? 'echo.admin.telemetry.eval_btn_cancel'
													: 'echo.admin.telemetry.eval_btn_delete'
											)}
										</button>
									</td>
								</tr>
							{/each}
						</tbody>
					</table>
				</div>
			{/if}
		</section>
	{/if}

	<EchoEvalBridgePanel {engines} />
</div>
