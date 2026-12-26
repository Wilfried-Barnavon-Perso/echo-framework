<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 6.68.22.1 -->
<script lang="ts">
	import { getContext, onMount } from 'svelte';
	import { toast } from 'svelte-sonner';
	import EchoModal from '$lib/components/echo/ui/EchoModal.svelte';
	import { getEchoToken } from '$lib/apis/echo';
	import { copyToClipboard } from '$lib/utils';
	import {
		createEvalBridgeSession,
		listEvalBridgeSessions,
		revokeEvalBridgeSession,
		type EvalBridgeCreateResponse,
		type EvalBridgeSession,
		type EvalEngineOption
	} from '$lib/apis/echo/telemetry';

	export let engines: EvalEngineOption[] = [];

	const i18n = getContext<any>('i18n');

	const TTL_OPTIONS = [
		{ value: 900, key: 'echo.admin.telemetry.bridge_ttl_15m' },
		{ value: 3600, key: 'echo.admin.telemetry.bridge_ttl_1h' },
		{ value: 14400, key: 'echo.admin.telemetry.bridge_ttl_4h' },
		{ value: 43200, key: 'echo.admin.telemetry.bridge_ttl_12h' },
		{ value: 86400, key: 'echo.admin.telemetry.bridge_ttl_24h' }
	] as const;

	let loading = false;
	let creating = false;
	let revokingId = '';
	let errorMsg = '';

	let sessions: EvalBridgeSession[] = [];
	let maxSessions = 5;
	let activeOrchestrator = false;

	let ttlSeconds = 3600;
	let mode: 'dry_run' | 'orchestrator' = 'dry_run';
	let maxRequests = 500;
	let selectedEngines: string[] = [];
	let enginesInitialized = false;

	let createdSecret: EvalBridgeCreateResponse | null = null;

	$: if (!enginesInitialized && engines.length > 0) {
		const configured = engines.filter((e) => e.configured).map((e) => e.engine_id);
		selectedEngines = configured.length > 0 ? configured : engines.map((e) => e.engine_id);
		enginesInitialized = true;
	}

	const toggleEngine = (engineId: string) => {
		if (selectedEngines.includes(engineId)) {
			selectedEngines = selectedEngines.filter((id) => id !== engineId);
		} else {
			selectedEngines = [...selectedEngines, engineId];
		}
	};

	const formatRemaining = (expiresAt: number): string => {
		const diffSec = Math.max(0, Math.floor(expiresAt - Date.now() / 1000));
		if (diffSec < 60) return `${diffSec}s`;
		const hours = Math.floor(diffSec / 3600);
		const mins = Math.floor((diffSec % 3600) / 60);
		return hours > 0 ? `${hours}h ${mins}m` : `${mins}m`;
	};

	const loadSessions = async () => {
		const token = getEchoToken();
		if (!token) return;
		loading = true;
		errorMsg = '';
		try {
			const res = await listEvalBridgeSessions(token);
			sessions = res.sessions ?? [];
			maxSessions = res.max_sessions ?? 5;
			activeOrchestrator = Boolean(res.active_orchestrator);
		} catch (err) {
			errorMsg =
				err instanceof Error ? err.message : $i18n.t('echo.admin.telemetry.bridge_error_load');
		} finally {
			loading = false;
		}
	};

	const handleCreate = async () => {
		if (selectedEngines.length === 0) {
			errorMsg = $i18n.t('echo.admin.telemetry.bridge_select_engine_required');
			return;
		}
		const token = getEchoToken();
		if (!token) return;
		creating = true;
		errorMsg = '';
		try {
			const clampedMax = Math.min(10000, Math.max(1, Math.floor(Number(maxRequests) || 500)));
			createdSecret = await createEvalBridgeSession(token, {
				ttl_seconds: ttlSeconds,
				mode,
				allowed_engines: selectedEngines,
				max_requests: clampedMax
			});
			await loadSessions();
		} catch (err) {
			errorMsg =
				err instanceof Error ? err.message : $i18n.t('echo.admin.telemetry.bridge_error_create');
		} finally {
			creating = false;
		}
	};

	const handleRevoke = async (tokenId: string) => {
		const token = getEchoToken();
		if (!token) return;
		revokingId = tokenId;
		errorMsg = '';
		try {
			await revokeEvalBridgeSession(token, tokenId);
			toast.success($i18n.t('echo.admin.telemetry.bridge_revoked_ok'));
			await loadSessions();
		} catch (err) {
			errorMsg =
				err instanceof Error ? err.message : $i18n.t('echo.admin.telemetry.bridge_error_revoke');
		} finally {
			revokingId = '';
		}
	};

	const copyValue = async (value: string) => {
		const copied = await copyToClipboard(value);
		if (copied) {
			toast.success($i18n.t('echo.admin.telemetry.bridge_copied'));
		} else {
			toast.error($i18n.t('echo.llm_auth.copy_failed'));
		}
	};

	const closeModal = () => {
		createdSecret = null;
	};

	onMount(() => {
		loadSessions();
	});

	$: orchestratorBlocked = mode === 'orchestrator' && activeOrchestrator;

	$: canCreate =
		!creating &&
		!loading &&
		sessions.length < maxSessions &&
		selectedEngines.length > 0 &&
		!orchestratorBlocked;
</script>

<section
	class="rounded-lg border border-gray-200 bg-white p-3 dark:border-gray-800 dark:bg-gray-900"
>
	<div class="mb-3 flex flex-wrap items-start justify-between gap-2">
		<div>
			<h3 class="text-xs font-semibold text-gray-900 dark:text-white">
				{$i18n.t('echo.admin.telemetry.bridge_title')}
			</h3>
			<p class="text-[11px] text-gray-500 dark:text-gray-400">
				{$i18n.t('echo.admin.telemetry.bridge_subtitle')}
			</p>
		</div>

		<div class="flex items-center gap-2">
			<span
				class="rounded-md bg-gray-100 px-2 py-0.5 text-[11px] font-medium text-gray-700 dark:bg-gray-800 dark:text-gray-300"
			>
				{$i18n.t('echo.admin.telemetry.bridge_slots_label', {
					used: sessions.length,
					max: maxSessions
				})}
			</span>
			<button
				type="button"
				on:click={loadSessions}
				disabled={loading}
				class="rounded-md border border-gray-200 px-2.5 py-1 text-xs font-medium text-gray-700 hover:bg-gray-50 disabled:opacity-50 dark:border-gray-700 dark:text-gray-200 dark:hover:bg-gray-800"
			>
				{$i18n.t('echo.admin.telemetry.bridge_btn_refresh')}
			</button>
			<button
				type="button"
				on:click={handleCreate}
				disabled={!canCreate}
				class="rounded-md bg-gray-900 px-3 py-1 text-xs font-medium text-white hover:bg-gray-800 disabled:opacity-50 dark:bg-white dark:text-gray-900 dark:hover:bg-gray-100"
			>
				{$i18n.t('echo.admin.telemetry.bridge_btn_create')}
			</button>
		</div>
	</div>

	<div class="mb-3 grid grid-cols-1 gap-2 sm:grid-cols-3">
		<label class="flex flex-col gap-1 text-[11px] text-gray-600 dark:text-gray-400">
			<span>{$i18n.t('echo.admin.telemetry.bridge_ttl_label')}</span>
			<select
				bind:value={ttlSeconds}
				class="rounded-md border border-gray-200 bg-transparent px-2 py-1 text-xs text-gray-900 outline-none dark:border-gray-700 dark:bg-gray-900 dark:text-white"
			>
				{#each TTL_OPTIONS as opt}
					<option value={opt.value}>{$i18n.t(opt.key)}</option>
				{/each}
			</select>
		</label>

		<label class="flex flex-col gap-1 text-[11px] text-gray-600 dark:text-gray-400">
			<span>{$i18n.t('echo.admin.telemetry.bridge_mode_label')}</span>
			<select
				bind:value={mode}
				class="rounded-md border border-gray-200 bg-transparent px-2 py-1 text-xs text-gray-900 outline-none dark:border-gray-700 dark:bg-gray-900 dark:text-white"
			>
				<option value="dry_run">{$i18n.t('echo.admin.telemetry.bridge_mode_dry_run')}</option>
				<option value="orchestrator">
					{$i18n.t('echo.admin.telemetry.bridge_mode_orchestrator')}
				</option>
			</select>
		</label>

		<label class="flex flex-col gap-1 text-[11px] text-gray-600 dark:text-gray-400">
			<span>{$i18n.t('echo.admin.telemetry.bridge_max_requests_label')}</span>
			<input
				type="number"
				min="1"
				max="10000"
				bind:value={maxRequests}
				class="rounded-md border border-gray-200 bg-transparent px-2 py-1 text-xs text-gray-900 outline-none dark:border-gray-700 dark:bg-gray-900 dark:text-white"
			/>
		</label>
	</div>

	<div class="mb-3">
		<div class="mb-1 text-[11px] text-gray-600 dark:text-gray-400">
			{$i18n.t('echo.admin.telemetry.bridge_engines_label')}
		</div>
		{#if engines.length === 0}
			<div class="text-[11px] text-gray-500 dark:text-gray-400">
				{$i18n.t('echo.admin.telemetry.bridge_engines_empty')}
			</div>
		{:else}
			<div class="flex flex-wrap gap-2">
				{#each engines as eng}
					<label
						class="inline-flex cursor-pointer items-center gap-1.5 rounded-md border border-gray-200 px-2 py-1 text-[11px] text-gray-700 dark:border-gray-700 dark:text-gray-300"
					>
						<input
							type="checkbox"
							checked={selectedEngines.includes(eng.engine_id)}
							on:change={() => toggleEngine(eng.engine_id)}
							class="rounded border-gray-300 dark:border-gray-600"
						/>
						<span>{eng.label || eng.engine_id}</span>
					</label>
				{/each}
			</div>
		{/if}
	</div>

	<div
		class="mb-3 rounded-md border border-amber-200 bg-amber-50/70 px-2.5 py-1.5 text-[11px] text-amber-800 dark:border-amber-900/50 dark:bg-amber-950/30 dark:text-amber-300"
	>
		{$i18n.t('echo.admin.telemetry.bridge_security_note')}
	</div>

	{#if mode === 'orchestrator'}
		<div
			class="mb-3 rounded-md border border-amber-200 bg-amber-50/70 px-2.5 py-1.5 text-[11px] text-amber-800 dark:border-amber-900/50 dark:bg-amber-950/30 dark:text-amber-300"
		>
			{$i18n.t('echo.admin.telemetry.bridge_mode_orchestrator_warning')}
			{#if activeOrchestrator}
				<div class="mt-1 font-medium text-red-700 dark:text-red-300">
					{$i18n.t('echo.admin.telemetry.bridge_orchestrator_busy')}
				</div>
			{/if}
		</div>
	{/if}

	{#if errorMsg}
		<div
			class="mb-3 rounded-md border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-700 dark:border-red-900/50 dark:bg-red-950/40 dark:text-red-300"
		>
			{errorMsg}
		</div>
	{/if}

	{#if sessions.length === 0}
		<div class="py-3 text-center text-xs text-gray-500 dark:text-gray-400">
			{$i18n.t('echo.admin.telemetry.bridge_empty')}
		</div>
	{:else}
		<div class="overflow-x-auto">
			<table class="w-full border-collapse text-left text-xs">
				<thead>
					<tr
						class="border-b border-gray-200 text-[11px] text-gray-500 dark:border-gray-800 dark:text-gray-400"
					>
						<th class="px-2 py-1.5 font-medium">{$i18n.t('echo.admin.telemetry.bridge_col_id')}</th>
						<th class="px-2 py-1.5 font-medium">
							{$i18n.t('echo.admin.telemetry.bridge_col_mode')}
						</th>
						<th class="px-2 py-1.5 font-medium">
							{$i18n.t('echo.admin.telemetry.bridge_col_ports')}
						</th>
						<th class="px-2 py-1.5 font-medium">
							{$i18n.t('echo.admin.telemetry.bridge_col_requests')}
						</th>
						<th class="px-2 py-1.5 font-medium">
							{$i18n.t('echo.admin.telemetry.bridge_col_expires')}
						</th>
						<th class="px-2 py-1.5 text-right font-medium">
							{$i18n.t('echo.admin.telemetry.bridge_col_actions')}
						</th>
					</tr>
				</thead>
				<tbody>
					{#each sessions as session (session.token_id)}
						<tr class="border-b border-gray-100 dark:border-gray-800/60">
							<td class="px-2 py-1.5 font-mono text-[11px] text-gray-900 dark:text-white">
								{session.token_id}
							</td>
							<td class="px-2 py-1.5 text-[11px] text-gray-700 dark:text-gray-300">
								{session.mode === 'orchestrator'
									? $i18n.t('echo.admin.telemetry.bridge_mode_orchestrator')
									: $i18n.t('echo.admin.telemetry.bridge_mode_dry_run')}
							</td>
							<td class="px-2 py-1.5 font-mono text-[11px] text-gray-700 dark:text-gray-300">
								{session.ssh_port} → {session.internal_port}
							</td>
							<td class="px-2 py-1.5 text-[11px] text-gray-700 dark:text-gray-300">
								{session.request_count} / {session.max_requests}
							</td>
							<td class="px-2 py-1.5 text-[11px] text-gray-700 dark:text-gray-300">
								{formatRemaining(session.expires_at)}
							</td>
							<td class="px-2 py-1.5 text-right">
								<button
									type="button"
									on:click={() => handleRevoke(session.token_id)}
									disabled={revokingId === session.token_id}
									class="rounded border border-gray-200 px-2 py-0.5 text-[11px] text-red-600 hover:bg-red-50 disabled:opacity-50 dark:border-gray-700 dark:text-red-400 dark:hover:bg-red-950/40"
								>
									{$i18n.t('echo.admin.telemetry.bridge_btn_revoke')}
								</button>
							</td>
						</tr>
					{/each}
				</tbody>
			</table>
		</div>
	{/if}
</section>

<EchoModal show={createdSecret !== null} size="lg" onRequestClose={closeModal}>
	{#if createdSecret}
		<div class="p-4">
			<div class="mb-2 flex items-center justify-between">
				<h4 class="text-sm font-semibold text-gray-900 dark:text-white">
					{$i18n.t('echo.admin.telemetry.bridge_modal_title')}
				</h4>
				<button
					type="button"
					on:click={closeModal}
					class="rounded-md px-2 py-1 text-xs text-gray-500 hover:bg-gray-100 dark:text-gray-400 dark:hover:bg-gray-800"
				>
					{$i18n.t('echo.admin.telemetry.bridge_btn_close')}
				</button>
			</div>

			<div
				class="mb-3 rounded-md border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-800 dark:border-amber-900/50 dark:bg-amber-950/40 dark:text-amber-300"
			>
				{$i18n.t('echo.admin.telemetry.bridge_modal_warning')}
			</div>

			<div class="space-y-2.5">
				<div>
					<div class="mb-1 text-[11px] font-medium text-gray-600 dark:text-gray-400">
						{$i18n.t('echo.admin.telemetry.bridge_secret_api_key')}
					</div>
					<div class="flex items-center gap-2">
						<input
							type="text"
							readonly
							value={createdSecret.api_key}
							class="w-full rounded-md border border-gray-200 bg-gray-50 px-2.5 py-1.5 font-mono text-xs text-gray-900 dark:border-gray-700 dark:bg-gray-800 dark:text-white"
						/>
						<button
							type="button"
							on:click={() => copyValue(createdSecret?.api_key ?? '')}
							class="shrink-0 rounded-md border border-gray-200 px-2.5 py-1.5 text-xs font-medium text-gray-700 hover:bg-gray-50 dark:border-gray-700 dark:text-gray-200 dark:hover:bg-gray-800"
						>
							{$i18n.t('echo.admin.telemetry.bridge_btn_copy')}
						</button>
					</div>
				</div>

				<div>
					<div class="mb-1 text-[11px] font-medium text-gray-600 dark:text-gray-400">
						{$i18n.t('echo.admin.telemetry.bridge_secret_ssh_cmd')}
					</div>
					<div class="flex items-center gap-2">
						<input
							type="text"
							readonly
							value={createdSecret.ssh_command}
							class="w-full rounded-md border border-gray-200 bg-gray-50 px-2.5 py-1.5 font-mono text-xs text-gray-900 dark:border-gray-700 dark:bg-gray-800 dark:text-white"
						/>
						<button
							type="button"
							on:click={() => copyValue(createdSecret?.ssh_command ?? '')}
							class="shrink-0 rounded-md border border-gray-200 px-2.5 py-1.5 text-xs font-medium text-gray-700 hover:bg-gray-50 dark:border-gray-700 dark:text-gray-200 dark:hover:bg-gray-800"
						>
							{$i18n.t('echo.admin.telemetry.bridge_btn_copy')}
						</button>
					</div>
				</div>

				<div>
					<div class="mb-1 text-[11px] font-medium text-gray-600 dark:text-gray-400">
						{$i18n.t('echo.admin.telemetry.bridge_secret_ssh_password')}
					</div>
					<div class="flex items-center gap-2">
						<input
							type="text"
							readonly
							value={createdSecret.ssh_password}
							class="w-full rounded-md border border-gray-200 bg-gray-50 px-2.5 py-1.5 font-mono text-xs text-gray-900 dark:border-gray-700 dark:bg-gray-800 dark:text-white"
						/>
						<button
							type="button"
							on:click={() => copyValue(createdSecret?.ssh_password ?? '')}
							class="shrink-0 rounded-md border border-gray-200 px-2.5 py-1.5 text-xs font-medium text-gray-700 hover:bg-gray-50 dark:border-gray-700 dark:text-gray-200 dark:hover:bg-gray-800"
						>
							{$i18n.t('echo.admin.telemetry.bridge_btn_copy')}
						</button>
					</div>
				</div>

				<div>
					<div class="mb-1 text-[11px] font-medium text-gray-600 dark:text-gray-400">
						{$i18n.t('echo.admin.telemetry.bridge_secret_base_url')}
					</div>
					<div class="flex items-center gap-2">
						<input
							type="text"
							readonly
							value={createdSecret.local_base_url}
							class="w-full rounded-md border border-gray-200 bg-gray-50 px-2.5 py-1.5 font-mono text-xs text-gray-900 dark:border-gray-700 dark:bg-gray-800 dark:text-white"
						/>
						<button
							type="button"
							on:click={() => copyValue(createdSecret?.local_base_url ?? '')}
							class="shrink-0 rounded-md border border-gray-200 px-2.5 py-1.5 text-xs font-medium text-gray-700 hover:bg-gray-50 dark:border-gray-700 dark:text-gray-200 dark:hover:bg-gray-800"
						>
							{$i18n.t('echo.admin.telemetry.bridge_btn_copy')}
						</button>
					</div>
				</div>
			</div>

			<div class="mt-4 flex justify-end">
				<button
					type="button"
					on:click={closeModal}
					class="rounded-md bg-gray-900 px-3 py-1.5 text-xs font-medium text-white hover:bg-gray-800 dark:bg-white dark:text-gray-900 dark:hover:bg-gray-100"
				>
					{$i18n.t('echo.admin.telemetry.bridge_btn_close')}
				</button>
			</div>
		</div>
	{/if}
</EchoModal>
