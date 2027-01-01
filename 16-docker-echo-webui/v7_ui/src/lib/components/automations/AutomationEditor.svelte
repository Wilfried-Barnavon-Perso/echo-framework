<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { getContext, onMount } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as I18nInstance } from 'i18next';
	import { goto } from '$app/navigation';
	import { page } from '$app/stores';
	import { toast } from 'svelte-sonner';
	import {
		deleteAutomation,
		getAutomationById,
		getAutomationRunById,
		getAutomationRuns,
		runAutomation,
		toggleAutomation,
		type AutomationResponse,
		type AutomationRunModel
	} from '$lib/apis/automations';
	import { dateFromNs, humanizeRrule } from '$lib/utils/schedule';
	import Badge from '$lib/components/common/Badge.svelte';
	import ConfirmDialog from '$lib/components/chat/ConfirmDialog.svelte';
	import EchoAutomationModal from './EchoAutomationModal.svelte';

	const i18n = getContext<Writable<I18nInstance>>('i18n');
	const RUNS_PAGE_SIZE = 50;

	let { automationId }: { automationId: string } = $props();

	let automation = $state<AutomationResponse | null>(null);
	let runs = $state<AutomationRunModel[]>([]);
	let selectedRun = $state<AutomationRunModel | null>(null);
	let hasMoreRuns = $state(false);
	let loading = $state(true);
	let loadingMore = $state(false);
	let showEditModal = $state(false);
	let showDeleteConfirm = $state(false);

	const getToken = () =>
		typeof localStorage !== 'undefined' ? (localStorage.getItem('token') ?? '') : '';

	const statusTone = (status: string): 'success' | 'danger' | 'warning' | 'info' | 'neutral' => {
		if (status === 'success') return 'success';
		if (status === 'error') return 'danger';
		if (status === 'running') return 'info';
		if (status === 'queued') return 'warning';
		return 'neutral';
	};

	const loadAll = async () => {
		loading = true;
		try {
			const token = getToken();
			const [auto, firstRuns] = await Promise.all([
				getAutomationById(token, automationId),
				getAutomationRuns(token, automationId, 0, RUNS_PAGE_SIZE)
			]);
			automation = auto;
			runs = firstRuns;
			hasMoreRuns = firstRuns.length >= RUNS_PAGE_SIZE;

			const requestedRunId = $page.url.searchParams.get('run');
			if (requestedRunId) {
				const local = firstRuns.find((r) => r.id === requestedRunId);
				selectedRun = local ?? (await getAutomationRunById(token, automationId, requestedRunId).catch(() => null));
			} else {
				selectedRun = firstRuns[0] ?? null;
			}
		} catch (err) {
			toast.error(err instanceof Error ? err.message : $i18n.t('echo.common.error'));
		} finally {
			loading = false;
		}
	};

	const loadMoreRuns = async () => {
		loadingMore = true;
		try {
			const next = await getAutomationRuns(getToken(), automationId, runs.length, RUNS_PAGE_SIZE);
			runs = [...runs, ...next];
			hasMoreRuns = next.length >= RUNS_PAGE_SIZE;
		} finally {
			loadingMore = false;
		}
	};

	const handleToggle = async () => {
		if (!automation) return;
		try {
			automation = await toggleAutomation(getToken(), automation.id);
		} catch (err) {
			toast.error(err instanceof Error ? err.message : $i18n.t('echo.common.error'));
		}
	};

	const handleRun = async () => {
		if (!automation) return;
		try {
			automation = await runAutomation(getToken(), automation.id);
			toast.success($i18n.t('echo.automations.run_started', { defaultValue: 'Run queued.' }));
			await loadAll();
		} catch (err) {
			toast.error(err instanceof Error ? err.message : $i18n.t('echo.common.error'));
		}
	};

	const confirmDelete = async () => {
		if (!automation) return;
		try {
			await deleteAutomation(getToken(), automation.id);
			await goto('/automations');
		} catch (err) {
			toast.error(err instanceof Error ? err.message : $i18n.t('echo.common.error'));
		}
	};

	onMount(() => {
		void loadAll();
	});
</script>

<div class="mx-auto flex w-full max-w-5xl flex-col gap-4 p-4">
	<div class="flex flex-wrap items-center justify-between gap-2">
		<a
			href="/automations"
			class="rounded-lg border border-gray-200 px-2.5 py-1.5 text-xs hover:bg-gray-50 dark:border-gray-700 dark:hover:bg-gray-800"
		>
			{$i18n.t('echo.prompts.back', { defaultValue: 'Back' })}
		</a>
		{#if automation}
			<div class="flex items-center gap-2 text-xs">
				<button type="button" onclick={() => void handleRun()} class="rounded-lg bg-gray-900 px-3 py-1.5 font-medium text-white hover:bg-black dark:bg-gray-100 dark:text-gray-900">
					{$i18n.t('echo.automations.run_now', { defaultValue: 'Run' })}
				</button>
				<button type="button" onclick={() => void handleToggle()} class="rounded-lg border border-gray-200 px-3 py-1.5 hover:bg-gray-50 dark:border-gray-700 dark:hover:bg-gray-800">
					{automation.is_active
						? $i18n.t('echo.automations.pause', { defaultValue: 'Pause' })
						: $i18n.t('echo.automations.resume', { defaultValue: 'Resume' })}
				</button>
				<button type="button" onclick={() => (showEditModal = true)} class="rounded-lg border border-gray-200 px-3 py-1.5 hover:bg-gray-50 dark:border-gray-700 dark:hover:bg-gray-800">
					{$i18n.t('echo.prompts.edit', { defaultValue: 'Edit' })}
				</button>
				<button type="button" onclick={() => (showDeleteConfirm = true)} class="rounded-lg border border-red-200 px-3 py-1.5 text-red-600 hover:bg-red-50 dark:border-red-900/60 dark:text-red-400">
					{$i18n.t('echo.common.delete')}
				</button>
			</div>
		{/if}
	</div>

	{#if loading}
		<p class="py-10 text-center text-xs text-gray-500">{$i18n.t('echo.common.loading')}</p>
	{:else if !automation}
		<p class="py-10 text-center text-xs text-gray-500">
			{$i18n.t('echo.automations.not_found', { defaultValue: 'Automation not found.' })}
		</p>
	{:else}
		<section class="flex flex-col gap-2 rounded-2xl border border-gray-200 bg-white p-4 dark:border-gray-800 dark:bg-gray-900">
			<div class="flex items-center justify-between gap-2">
				<h1 class="text-base font-semibold text-gray-900 dark:text-gray-100">{automation.name}</h1>
				<Badge
					tone={automation.is_active ? 'success' : 'neutral'}
					content={automation.is_active
						? $i18n.t('echo.automations.status_active', { defaultValue: 'Active' })
						: $i18n.t('echo.automations.status_paused', { defaultValue: 'Paused' })}
				/>
			</div>
			<p class="text-xs text-gray-500">{humanizeRrule(automation.data?.rrule ?? '')}</p>
			<p class="whitespace-pre-wrap rounded-lg bg-gray-50 p-3 font-mono text-xs dark:bg-gray-950">{automation.data?.prompt ?? ''}</p>
			{#if automation.next_runs && automation.next_runs.length > 0}
				<div class="text-[11px] text-gray-500">
					<span class="font-medium">{$i18n.t('echo.automations.upcoming_runs', { defaultValue: 'Upcoming:' })}</span>
					{automation.next_runs.slice(0, 3).map((ns) => dateFromNs(ns).toLocaleString()).join(' · ')}
				</div>
			{/if}
		</section>

		<section class="grid gap-3 md:grid-cols-[18rem_1fr]">
			<div class="flex flex-col gap-2 rounded-2xl border border-gray-200 bg-white p-3 dark:border-gray-800 dark:bg-gray-900">
				<h2 class="text-xs font-semibold text-gray-700 dark:text-gray-300">
					{$i18n.t('echo.automations.runs_title', { defaultValue: 'Execution history' })} ({runs.length})
				</h2>
				{#if runs.length === 0}
					<p class="py-4 text-xs text-gray-500">{$i18n.t('echo.automations.no_runs', { defaultValue: 'No runs yet.' })}</p>
				{:else}
					<ul class="flex max-h-96 flex-col gap-1 overflow-y-auto">
						{#each runs as run (run.id)}
							<li>
								<button
									type="button"
									onclick={() => (selectedRun = run)}
									class="flex w-full items-center justify-between gap-2 rounded-lg border px-2.5 py-2 text-left text-xs {selectedRun?.id === run.id
										? 'border-gray-900 bg-gray-50 dark:border-gray-100 dark:bg-gray-800'
										: 'border-gray-200 hover:bg-gray-50 dark:border-gray-800'}"
								>
									<span class="truncate text-[11px]">{dateFromNs(run.created_at).toLocaleString()}</span>
									<Badge tone={statusTone(run.status)} content={run.status} />
								</button>
							</li>
						{/each}
					</ul>
					{#if hasMoreRuns}
						<button
							type="button"
							disabled={loadingMore}
							onclick={() => void loadMoreRuns()}
							class="rounded-lg border border-gray-200 py-1.5 text-xs hover:bg-gray-50 disabled:opacity-50 dark:border-gray-700"
						>
							{$i18n.t('echo.shell.inbox.load_more', { defaultValue: 'Load more' })}
						</button>
					{/if}
				{/if}
			</div>

			<div class="rounded-2xl border border-gray-200 bg-white p-4 text-xs dark:border-gray-800 dark:bg-gray-900">
				{#if selectedRun}
					<div class="flex flex-col gap-2">
						<div class="flex items-center justify-between gap-2">
							<span class="font-mono text-gray-500">{selectedRun.id}</span>
							<Badge tone={statusTone(selectedRun.status)} content={selectedRun.status} />
						</div>
						<p class="text-gray-500">{dateFromNs(selectedRun.created_at).toLocaleString()}</p>
						{#if selectedRun.chat_id}
							<a href="/c/{encodeURIComponent(selectedRun.chat_id)}" class="inline-flex w-fit rounded-lg border border-gray-200 px-3 py-1.5 font-medium hover:bg-gray-50 dark:border-gray-700 dark:hover:bg-gray-800">
								{$i18n.t('echo.automations.open_chat', { defaultValue: 'Open chat' })}
							</a>
						{/if}
						{#if selectedRun.error}
							<pre class="whitespace-pre-wrap rounded-lg bg-red-500/10 p-3 font-mono text-[11px] text-red-700 dark:text-red-300">{selectedRun.error}</pre>
						{/if}
					</div>
				{:else}
					<p class="text-gray-500">{$i18n.t('echo.automations.select_run', { defaultValue: 'Select a run to inspect.' })}</p>
				{/if}
			</div>
		</section>
	{/if}
</div>

<EchoAutomationModal
	bind:show={showEditModal}
	{automation}
	onsave={() => void loadAll()}
/>

<ConfirmDialog
	bind:show={showDeleteConfirm}
	title={$i18n.t('echo.automations.delete_title', { defaultValue: 'Delete automation' })}
	message={automation?.name ?? ''}
	confirmLabel={$i18n.t('echo.common.delete')}
	onConfirm={confirmDelete}
/>
