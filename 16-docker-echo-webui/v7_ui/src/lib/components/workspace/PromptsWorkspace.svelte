<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { getContext, onDestroy, onMount } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as I18nInstance } from 'i18next';
	import { goto } from '$app/navigation';
	import { toast } from 'svelte-sonner';
	import {
		createPrompt,
		deletePrompt,
		getPromptTags,
		listPrompts,
		togglePrompt,
		updatePromptAccess,
		type PromptAccessResponse
	} from '$lib/apis/prompts';
	import { workspaceCounts } from '$lib/stores';
	import Badge from '$lib/components/common/Badge.svelte';
	import Pagination from '$lib/components/common/Pagination.svelte';
	import ConfirmDialog from '$lib/components/chat/ConfirmDialog.svelte';
	import Icon from '$lib/components/icons/Icon.svelte';
	import PromptMenu from './PromptMenu.svelte';
	import AccessControlModal from './common/AccessControlModal.svelte';
	import type { AccessGrantItem } from './common/AccessControl.svelte';

	const i18n = getContext<Writable<I18nInstance>>('i18n');

	let items = $state<PromptAccessResponse[]>([]);
	let total = $state(0);
	let page = $state(1);
	let query = $state('');
	let selectedTag = $state('');
	let orderBy = $state('updated_at');
	let direction = $state<'asc' | 'desc'>('desc');
	let tags = $state<string[]>([]);
	let loading = $state(true);
	let timer: ReturnType<typeof setTimeout> | null = null;

	let deleteTarget = $state<PromptAccessResponse | null>(null);
	let showDeleteConfirm = $state(false);
	let accessTarget = $state<PromptAccessResponse | null>(null);
	let showAccessModal = $state(false);
	let accessDraft = $state<AccessGrantItem[]>([]);
	let importInputEl = $state<HTMLInputElement | null>(null);

	const getToken = () =>
		typeof localStorage !== 'undefined' ? (localStorage.getItem('token') ?? '') : '';

	const loadPrompts = async (targetPage = page) => {
		loading = true;
		try {
			const token = getToken();
			const [res, loadedTags] = await Promise.all([
				listPrompts(token, {
					query: query.trim() || undefined,
					tag: selectedTag || undefined,
					order_by: orderBy,
					direction,
					page: targetPage
				}),
				getPromptTags(token).catch(() => tags)
			]);
			items = res.items ?? [];
			total = res.total ?? 0;
			tags = loadedTags;
			workspaceCounts.update((c) => ({ ...c, prompts: total }));
		} catch (err) {
			toast.error(err instanceof Error ? err.message : $i18n.t('echo.common.error'));
		} finally {
			loading = false;
		}
	};

	const scheduleSearch = () => {
		if (timer) clearTimeout(timer);
		page = 1;
		timer = setTimeout(() => void loadPrompts(1), 250);
	};

	const exportPrompt = (prompt: PromptAccessResponse) => {
		const blob = new Blob([JSON.stringify([prompt], null, 2)], { type: 'application/json' });
		const url = URL.createObjectURL(blob);
		const a = document.createElement('a');
		a.href = url;
		a.download = `prompt-${prompt.command}.json`;
		a.click();
		URL.revokeObjectURL(url);
	};

	const exportAll = () => {
		const blob = new Blob([JSON.stringify(items, null, 2)], { type: 'application/json' });
		const url = URL.createObjectURL(blob);
		const a = document.createElement('a');
		a.href = url;
		a.download = 'prompts-export.json';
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
			let imported = 0;
			for (const entry of list) {
				if (!entry || typeof entry.command !== 'string' || typeof entry.name !== 'string') continue;
				await createPrompt(token, {
					command: `${entry.command.replace(/[^a-zA-Z0-9_-]/g, '-')}-${Date.now().toString(36).slice(-4)}`,
					name: entry.name,
					content: String(entry.content ?? ''),
					tags: Array.isArray(entry.tags) ? entry.tags : []
				});
				imported += 1;
			}
			toast.success($i18n.t('echo.prompts.imported', { defaultValue: 'Imported {{count}} prompt(s).', count: imported }));
			await loadPrompts(1);
		} catch (err) {
			toast.error(err instanceof Error ? err.message : $i18n.t('echo.common.error'));
		}
	};

	const handleClone = async (prompt: PromptAccessResponse) => {
		try {
			const cloned = await createPrompt(getToken(), {
				command: `${prompt.command}-copy-${Date.now().toString(36).slice(-4)}`,
				name: `${prompt.name} (copy)`,
				content: prompt.content,
				tags: prompt.tags ?? []
			});
			toast.success($i18n.t('echo.prompts.cloned', { defaultValue: 'Prompt cloned.' }));
			await goto(`/workspace/prompts/${encodeURIComponent(cloned.id)}`);
		} catch (err) {
			toast.error(err instanceof Error ? err.message : $i18n.t('echo.common.error'));
		}
	};

	const handleToggle = async (prompt: PromptAccessResponse) => {
		try {
			await togglePrompt(getToken(), prompt.id);
			await loadPrompts(page);
		} catch (err) {
			toast.error(err instanceof Error ? err.message : $i18n.t('echo.common.error'));
		}
	};

	const confirmDelete = async () => {
		if (!deleteTarget) return;
		try {
			await deletePrompt(getToken(), deleteTarget.id);
			deleteTarget = null;
			await loadPrompts(page);
		} catch (err) {
			toast.error(err instanceof Error ? err.message : $i18n.t('echo.common.error'));
		}
	};

	const openAccess = (prompt: PromptAccessResponse) => {
		accessTarget = prompt;
		accessDraft = (prompt.access_grants ?? [])
			.filter((g) => g.principal_type === 'user' || g.principal_type === 'anyone')
			.map((g) => ({
				principal_type: g.principal_type,
				principal_id: g.principal_id,
				permission: g.permission === 'write' ? 'write' : 'read'
			}));
		showAccessModal = true;
	};

	const saveAccess = async (grants: AccessGrantItem[]) => {
		if (!accessTarget) return;
		try {
			await updatePromptAccess(getToken(), accessTarget.id, grants);
			await loadPrompts(page);
		} catch (err) {
			toast.error(err instanceof Error ? err.message : $i18n.t('echo.common.error'));
		}
	};

	onMount(() => {
		void loadPrompts(1);
	});

	onDestroy(() => {
		if (timer) clearTimeout(timer);
	});
</script>

<div class="mx-auto flex w-full max-w-6xl flex-col gap-4">
	<div class="flex flex-wrap items-center justify-between gap-2">
		<div class="flex min-w-0 flex-1 flex-wrap items-center gap-2">
			<input
				id="prompts-search"
				name="prompts_search"
				type="search"
				bind:value={query}
				oninput={scheduleSearch}
				placeholder={$i18n.t('echo.prompts.search_placeholder', { defaultValue: 'Search prompts...' })}
				class="w-full max-w-xs rounded-lg border border-gray-200 bg-white px-3 py-1.5 text-xs outline-none focus:border-gray-400 dark:border-gray-700 dark:bg-gray-900"
			/>
			<select
				id="prompts-tag-filter"
				name="prompts_tag_filter"
				bind:value={selectedTag}
				onchange={() => {
					page = 1;
					void loadPrompts(1);
				}}
				class="rounded-lg border border-gray-200 bg-white px-2.5 py-1.5 text-xs dark:border-gray-700 dark:bg-gray-900"
			>
				<option value="">{$i18n.t('echo.prompts.all_tags', { defaultValue: 'All tags' })}</option>
				{#each tags as tag (tag)}
					<option value={tag}>#{tag}</option>
				{/each}
			</select>
			<select
				id="prompts-sort"
				name="prompts_sort"
				bind:value={orderBy}
				onchange={() => void loadPrompts(page)}
				class="rounded-lg border border-gray-200 bg-white px-2.5 py-1.5 text-xs dark:border-gray-700 dark:bg-gray-900"
			>
				<option value="updated_at">{$i18n.t('echo.prompts.sort_updated', { defaultValue: 'Updated' })}</option>
				<option value="name">{$i18n.t('echo.prompts.sort_name', { defaultValue: 'Name' })}</option>
				<option value="command">{$i18n.t('echo.prompts.sort_command', { defaultValue: 'Command' })}</option>
			</select>
			<button
				type="button"
				onclick={() => {
					direction = direction === 'desc' ? 'asc' : 'desc';
					void loadPrompts(page);
				}}
				class="rounded-lg border border-gray-200 px-2.5 py-1.5 text-xs hover:bg-gray-50 dark:border-gray-700 dark:hover:bg-gray-800"
			>
				{direction === 'desc' ? '↓' : '↑'}
			</button>
		</div>

		<div class="flex items-center gap-2">
			<input
				id="prompts-import-file"
				name="prompts_import_file"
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
				{$i18n.t('echo.prompts.import', { defaultValue: 'Import' })}
			</button>
			<button
				type="button"
				disabled={items.length === 0}
				onclick={exportAll}
				class="rounded-lg border border-gray-200 px-2.5 py-1.5 text-xs hover:bg-gray-50 disabled:opacity-40 dark:border-gray-700 dark:hover:bg-gray-800"
			>
				{$i18n.t('echo.prompts.export', { defaultValue: 'Export' })}
			</button>
			<a
				href="/workspace/prompts/create"
				class="inline-flex items-center gap-1 rounded-lg bg-gray-900 px-3 py-1.5 text-xs font-medium text-white hover:bg-black dark:bg-gray-100 dark:text-gray-900"
			>
				<Icon name="plus" className="size-3.5" />
				<span>{$i18n.t('echo.prompts.new', { defaultValue: 'New prompt' })}</span>
			</a>
		</div>
	</div>

	{#if loading}
		<p class="py-10 text-center text-xs text-gray-500">{$i18n.t('echo.common.loading')}</p>
	{:else if items.length === 0}
		<div class="rounded-2xl border border-dashed border-gray-300 py-12 text-center text-xs text-gray-500 dark:border-gray-700">
			{$i18n.t('echo.prompts.empty', { defaultValue: 'No prompts found.' })}
		</div>
	{:else}
		<div class="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
			{#each items as prompt (prompt.id)}
				<article class="flex flex-col justify-between gap-2 rounded-2xl border border-gray-200 bg-white p-3.5 dark:border-gray-800 dark:bg-gray-900">
					<div class="flex items-start justify-between gap-2">
						<a href="/workspace/prompts/{encodeURIComponent(prompt.id)}" class="min-w-0 flex-1">
							<h3 class="truncate text-sm font-medium text-gray-900 hover:underline dark:text-gray-100">
								{prompt.name}
							</h3>
							<p class="truncate font-mono text-xs text-gray-500">/{prompt.command}</p>
						</a>
						<PromptMenu
							{prompt}
							onEdit={() => void goto(`/workspace/prompts/${encodeURIComponent(prompt.id)}`)}
							onClone={() => void handleClone(prompt)}
							onExport={() => exportPrompt(prompt)}
							onToggle={() => void handleToggle(prompt)}
							onAccess={() => openAccess(prompt)}
							onDelete={() => {
								deleteTarget = prompt;
								showDeleteConfirm = true;
							}}
						/>
					</div>

					<p class="line-clamp-2 text-xs text-gray-600 dark:text-gray-400">{prompt.content}</p>

					<div class="flex flex-wrap items-center justify-between gap-2 pt-1">
						<div class="flex flex-wrap gap-1">
							{#each prompt.tags ?? [] as tag (tag)}
								<Badge tone="neutral" content="#{tag}" />
							{/each}
						</div>
						<Badge
							tone={prompt.is_active === false ? 'warning' : 'success'}
							content={prompt.is_active === false
								? $i18n.t('echo.common.disabled')
								: $i18n.t('echo.common.enabled')}
						/>
					</div>
				</article>
			{/each}
		</div>

		<Pagination bind:page count={total} perPage={30} onchange={(next) => void loadPrompts(next)} />
	{/if}
</div>

<ConfirmDialog
	bind:show={showDeleteConfirm}
	title={$i18n.t('echo.prompts.delete_title', { defaultValue: 'Delete prompt' })}
	message={deleteTarget ? `/${deleteTarget.command} — ${deleteTarget.name}` : ''}
	confirmLabel={$i18n.t('echo.common.delete')}
	onConfirm={confirmDelete}
/>

<AccessControlModal
	bind:show={showAccessModal}
	bind:accessGrants={accessDraft}
	onSave={saveAccess}
/>
