<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { getContext, onDestroy, onMount } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as I18nInstance } from 'i18next';
	import { toast } from 'svelte-sonner';
	import {
		createAutomation,
		deleteAutomation,
		listAutomations,
		runAutomation,
		toggleAutomation,
		type AutomationResponse
	} from '$lib/apis/automations';
	import { dateFromNs, humanizeRrule } from '$lib/utils/schedule';
	import Badge from '$lib/components/common/Badge.svelte';
	import Pagination from '$lib/components/common/Pagination.svelte';
	import ConfirmDialog from '$lib/components/chat/ConfirmDialog.svelte';
	import Icon from '$lib/components/icons/Icon.svelte';
	import EchoAutomationModal from './EchoAutomationModal.svelte';

	const i18n = getContext<Writable<I18nInstance>>('i18n');

	let items = $state<AutomationResponse[]>([]);
	let total = $state(0);
	let page = $state(1);
	let query = $state('');
	let statusFilter = $state('');
	let loading = $state(true);
	let timer: ReturnType<typeof setTimeout> | null = null;

	let modalOpen = $state(false);
	let editing = $state<AutomationResponse | null>(null);
	let cloning = $state<AutomationResponse | null>(null);
	let deleteTarget = $state<AutomationResponse | null>(null);
	let showDeleteConfirm = $state(false);
	let importInputEl = $state<HTMLInputElement | null>(null);

	const getToken = () =>
		typeof localStorage !== 'undefined' ? (localStorage.getItem('token') ?? '') : '';

	const loadList = async (targetPage = page) => {
		loading = true;
		try {
			const res = await listAutomations(getToken(), {
				query: query.trim() || undefined,
				status: statusFilter || undefined,
				page: targetPage
			});
			items = res.items ?? [];
			total = res.total ?? 0;
		} catch (err) {
			toast.error(err instanceof Error ? err.message : $i18n.t('echo.common.error'));
		} finally {
			loading = false;
		}
	};

	const scheduleSearch = () => {
		if (timer) clearTimeout(timer);
		page = 1;
		timer = setTimeout(() => void loadList(1), 250);
	};

	const exportAll = () => {
		const blob = new Blob([JSON.stringify(items, null, 2)], { type: 'application/json' });
		const url = URL.createObjectURL(blob);
		const a = document.createElement('a');
		a.href = url;
		a.download = 'automations-export.json';
		a.click();
		URL.revokeObjectURL(url);
	};

	const handleImport = async (event: Event) => {
		const input = event.currentTarget as HTMLInputElement;
		const file = input.files?.[0];
		input.value = '';
		if (!file) return;
		try {
			const parsed = JSON.parse(await file.text());
			const list = Array.isArray(parsed) ? parsed : [parsed];
			const token = getToken();
			let count = 0;
			for (const entry of list) {
				if (!entry?.name || !entry?.data?.prompt || !entry?.data?.rrule) continue;
				await createAutomation(token, {
					name: String(entry.name),
					is_active: false,
					data: {
						prompt: String(entry.data.prompt),
						model_id: String(entry.data.model_id || 'echo_orchestrator'),
						rrule: String(entry.data.rrule),
						target: entry.data.target ?? { type: 'chat' }
					}
				});
				count += 1;
			}
			toast.success(
				$i18n.t('echo.automations.imported', { defaultValue: 'Imported {{count}} automation(s).', count })
			);
			await loadList(1);
		} catch (err) {
			toast.error(err instanceof Error ? err.message : $i18n.t('echo.common.error'));
		}
	};

	const handleToggle = async (item: AutomationResponse) => {
		try {
			await toggleAutomation(getToken(), item.id);
			await loadList(page);
		} catch (err) {
			toast.error(err instanceof Error ? err.message : $i18n.t('echo.common.error'));
		}
	};

	const handleRun = async (item: AutomationResponse) => {
		try {
			await runAutomation(getToken(), item.id);
			toast.success($i18n.t('echo.automations.run_started', { defaultValue: 'Run queued.' }));
			await loadList(page);
		} catch (err) {
			toast.error(err instanceof Error ? err.message : $i18n.t('echo.common.error'));
		}
	};

	const confirmDelete = async () => {
		if (!deleteTarget) return;
		try {
			await deleteAutomation(getToken(), deleteTarget.id);
			deleteTarget = null;
			await loadList(page);
		} catch (err) {
			toast.error(err instanceof Error ? err.message : $i18n.t('echo.common.error'));
		}
	};

	onMount(() => {
		void loadList(1);
	});

	onDestroy(() => {
		if (timer) clearTimeout(timer);
	});
</script>

<div class="mx-auto flex w-full max-w-6xl flex-col gap-4 p-4">
	<header class="flex flex-wrap items-center justify-between gap-2">
		<h1 class="text-base font-semibold text-gray-900 dark:text-gray-100">
			{$i18n.t('echo.automations.title', { defaultValue: 'Automations' })}
		</h1>
		<div class="flex items-center gap-2">
			<input
				id="automations-import-file"
				name="automations_import_file"
				bind:this={importInputEl}
				type="file"
				accept="application/json"
				class="hidden"
				onchange={(e) => void handleImport(e)}
			/>
			<button
				type="button"
				onclick={() => importInputEl?.click()}
				class="rounded-lg border border-gray-200 px-2.5 py-1.5 text-xs hover:bg-gray-50 dark:border-gray-700 dark:hover:bg-gray-800"
			>
				{$i18n.t('echo.automations.import', { defaultValue: 'Import' })}
			</button>
			<button
				type="button"
				disabled={items.length === 0}
				onclick={exportAll}
				class="rounded-lg border border-gray-200 px-2.5 py-1.5 text-xs hover:bg-gray-50 disabled:opacity-40 dark:border-gray-700 dark:hover:bg-gray-800"
			>
				{$i18n.t('echo.automations.export', { defaultValue: 'Export' })}
			</button>
			<button
				type="button"
				onclick={() => {
					editing = null;
					cloning = null;
					modalOpen = true;
				}}
				class="inline-flex items-center gap-1 rounded-lg bg-gray-900 px-3 py-1.5 text-xs font-medium text-white hover:bg-black dark:bg-gray-100 dark:text-gray-900"
			>
				<Icon name="plus" className="size-3.5" />
				<span>{$i18n.t('echo.automations.new', { defaultValue: 'New' })}</span>
			</button>
		</div>
	</header>

	<div class="flex flex-wrap items-center gap-2">
		<input
			id="automations-search"
			name="automations_search"
			type="search"
			bind:value={query}
			oninput={scheduleSearch}
			placeholder={$i18n.t('echo.automations.search_placeholder', { defaultValue: 'Search automations...' })}
			class="w-full max-w-xs rounded-lg border border-gray-200 bg-white px-3 py-1.5 text-xs outline-none focus:border-gray-400 dark:border-gray-700 dark:bg-gray-900"
		/>
		<select
			id="automations-status"
			name="automations_status"
			bind:value={statusFilter}
			onchange={() => {
				page = 1;
				void loadList(1);
			}}
			class="rounded-lg border border-gray-200 bg-white px-2.5 py-1.5 text-xs dark:border-gray-700 dark:bg-gray-900"
		>
			<option value="">{$i18n.t('echo.automations.status_all', { defaultValue: 'All' })}</option>
			<option value="active">{$i18n.t('echo.automations.status_active', { defaultValue: 'Active' })}</option>
			<option value="paused">{$i18n.t('echo.automations.status_paused', { defaultValue: 'Paused' })}</option>
		</select>
	</div>

	{#if loading}
		<p class="py-10 text-center text-xs text-gray-500">{$i18n.t('echo.common.loading')}</p>
	{:else if items.length === 0}
		<div class="rounded-2xl border border-dashed border-gray-300 py-12 text-center text-xs text-gray-500 dark:border-gray-700">
			{$i18n.t('echo.automations.empty', { defaultValue: 'No automations configured.' })}
		</div>
	{:else}
		<div class="grid gap-3 md:grid-cols-2">
			{#each items as item (item.id)}
				<article class="flex flex-col gap-2 rounded-2xl border border-gray-200 bg-white p-4 dark:border-gray-800 dark:bg-gray-900">
					<div class="flex items-start justify-between gap-2">
						<div class="min-w-0 flex-1">
							<a href="/automations/{encodeURIComponent(item.id)}" class="truncate text-sm font-semibold text-gray-900 hover:underline dark:text-gray-100">
								{item.name}
							</a>
							<p class="text-[11px] text-gray-500">{humanizeRrule(item.data?.rrule ?? '')}</p>
						</div>
						<Badge
							tone={item.is_active ? 'success' : 'neutral'}
							content={item.is_active
								? $i18n.t('echo.automations.status_active', { defaultValue: 'Active' })
								: $i18n.t('echo.automations.status_paused', { defaultValue: 'Paused' })}
						/>
					</div>

					<p class="line-clamp-2 text-xs text-gray-600 dark:text-gray-400">{item.data?.prompt ?? ''}</p>

					{#if item.next_run_at}
						<p class="text-[11px] text-gray-500">
							{$i18n.t('echo.automations.next_run', { defaultValue: 'Next:' })} {dateFromNs(item.next_run_at).toLocaleString()}
						</p>
					{/if}
					{#if item.target_chat_exists === false}
						<p class="text-[11px] text-amber-600 dark:text-amber-400">
							{item.data?.target?.type === 'channel'
								? $i18n.t('echo.automation.target_channel_deleted', { defaultValue: 'Target channel deleted' })
								: $i18n.t('echo.automation.target_chat_deleted', { defaultValue: 'Target chat deleted' })}
						</p>
					{/if}

					<div class="flex flex-wrap items-center justify-end gap-1.5 pt-1 text-xs">
						<button type="button" onclick={() => void handleRun(item)} class="rounded-md border border-gray-200 px-2 py-1 hover:bg-gray-50 dark:border-gray-700 dark:hover:bg-gray-800">
							{$i18n.t('echo.automations.run_now', { defaultValue: 'Run' })}
						</button>
						<button type="button" onclick={() => void handleToggle(item)} class="rounded-md border border-gray-200 px-2 py-1 hover:bg-gray-50 dark:border-gray-700 dark:hover:bg-gray-800">
							{item.is_active
								? $i18n.t('echo.automations.pause', { defaultValue: 'Pause' })
								: $i18n.t('echo.automations.resume', { defaultValue: 'Resume' })}
						</button>
						<button
							type="button"
							onclick={() => {
								editing = null;
								cloning = item;
								modalOpen = true;
							}}
							class="rounded-md border border-gray-200 px-2 py-1 hover:bg-gray-50 dark:border-gray-700 dark:hover:bg-gray-800"
						>
							{$i18n.t('echo.automations.clone', { defaultValue: 'Clone' })}
						</button>
						<button
							type="button"
							onclick={() => {
								editing = item;
								cloning = null;
								modalOpen = true;
							}}
							class="rounded-md border border-gray-200 px-2 py-1 hover:bg-gray-50 dark:border-gray-700 dark:hover:bg-gray-800"
						>
							{$i18n.t('echo.prompts.edit', { defaultValue: 'Edit' })}
						</button>
						<button
							type="button"
							aria-label={$i18n.t('echo.common.delete')}
							onclick={() => {
								deleteTarget = item;
								showDeleteConfirm = true;
							}}
							class="rounded-md p-1.5 text-gray-500 hover:bg-red-50 hover:text-red-600 dark:hover:bg-red-950/40"
						>
							<Icon name="trash" className="size-3.5" />
						</button>
					</div>
				</article>
			{/each}
		</div>

		<Pagination bind:page count={total} perPage={30} onchange={(next) => void loadList(next)} />
	{/if}
</div>

<EchoAutomationModal
	bind:show={modalOpen}
	automation={editing}
	cloneFrom={cloning}
	onsave={() => void loadList(page)}
/>

<ConfirmDialog
	bind:show={showDeleteConfirm}
	title={$i18n.t('echo.automations.delete_title', { defaultValue: 'Delete automation' })}
	message={deleteTarget?.name ?? ''}
	confirmLabel={$i18n.t('echo.common.delete')}
	onConfirm={confirmDelete}
/>
