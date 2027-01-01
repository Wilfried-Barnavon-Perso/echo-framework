<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.2 -->
<script lang="ts">
	import { getContext } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as I18nInstance } from 'i18next';
	import { createFolder, updateFolderById, type FolderDetail } from '$lib/apis/folders';
	import Icon from '$lib/components/icons/Icon.svelte';

	const i18n = getContext<Writable<I18nInstance>>('i18n');

	let {
		show = $bindable(false),
		folder = null,
		parentId = null,
		onSaved
	}: {
		show?: boolean;
		folder?: FolderDetail | null;
		parentId?: string | null;
		onSaved?: (saved: FolderDetail) => void;
	} = $props();

	let name = $state('');
	let systemPrompt = $state('');
	let saving = $state(false);
	let errorMsg = $state('');

	$effect(() => {
		if (show) {
			name = folder?.name ?? '';
			systemPrompt = typeof folder?.data?.system_prompt === 'string' ? folder.data.system_prompt : '';
			errorMsg = '';
		}
	});

	const submit = async () => {
		const trimmed = name.trim();
		if (!trimmed) {
			errorMsg = $i18n.t('echo.shell.folders.name_required');
			return;
		}
		saving = true;
		errorMsg = '';
		try {
			const token = typeof localStorage !== 'undefined' ? (localStorage.getItem('token') ?? '') : '';
			const data = {
				...(folder?.data ?? {}),
				system_prompt: systemPrompt
			};
			const saved = folder
				? await updateFolderById(token, folder.id, { name: trimmed, data })
				: await createFolder(token, { name: trimmed, data, parent_id: parentId });
			show = false;
			onSaved?.(saved);
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : $i18n.t('echo.shell.errors.generic');
		} finally {
			saving = false;
		}
	};
</script>

<svelte:window
	onkeydown={(e) => {
		if (show && e.key === 'Escape') show = false;
	}}
/>

{#if show}
	<div class="fixed inset-0 z-[150] flex items-center justify-center bg-black/50 p-4">
		<div
			role="dialog"
			aria-modal="true"
			class="w-full max-w-md rounded-2xl border border-gray-200 bg-white p-4 shadow-xl dark:border-gray-800 dark:bg-gray-900"
		>
			<div class="mb-3 flex items-center justify-between">
				<h2 class="text-sm font-semibold text-gray-900 dark:text-gray-100">
					{folder
						? $i18n.t('echo.shell.folders.edit_title')
						: $i18n.t('echo.shell.folders.create_title')}
				</h2>
				<button
					type="button"
					aria-label={$i18n.t('echo.shell.common.dismiss')}
					onclick={() => (show = false)}
					class="rounded-lg p-1 text-gray-500 hover:bg-gray-100 dark:hover:bg-gray-800"
				>
					<Icon name="x" className="size-4" />
				</button>
			</div>
			<form
				class="flex flex-col gap-3"
				onsubmit={(e) => {
					e.preventDefault();
					void submit();
				}}
			>
				<label class="flex flex-col gap-1 text-xs">
					<span class="font-medium text-gray-700 dark:text-gray-300">
						{$i18n.t('echo.shell.folders.name_label')}
					</span>
					<input
		id="echo-lib-components-layout-sidebar-foldermodal-1"
		name="echo-lib-components-layout-sidebar-foldermodal-1"
						type="text"
						bind:value={name}
						class="rounded-lg border border-gray-200 bg-white px-2.5 py-1.5 text-sm outline-none focus:border-gray-400 dark:border-gray-700 dark:bg-gray-950"
					/>
				</label>
				<label class="flex flex-col gap-1 text-xs">
					<span class="font-medium text-gray-700 dark:text-gray-300">
						{$i18n.t('echo.shell.folders.system_prompt_label')}
					</span>
					<textarea
		id="echo-lib-components-layout-sidebar-foldermodal-2"
		name="echo-lib-components-layout-sidebar-foldermodal-2"
						rows={4}
						bind:value={systemPrompt}
						class="rounded-lg border border-gray-200 bg-white px-2.5 py-1.5 text-xs outline-none focus:border-gray-400 dark:border-gray-700 dark:bg-gray-950"
					></textarea>
				</label>
				{#if errorMsg}
					<p class="text-xs text-red-600 dark:text-red-400">{errorMsg}</p>
				{/if}
				<div class="flex justify-end gap-2">
					<button
						type="button"
						onclick={() => (show = false)}
						class="rounded-lg border border-gray-200 px-3 py-1.5 text-xs font-medium hover:bg-gray-50 dark:border-gray-700 dark:hover:bg-gray-800"
					>
						{$i18n.t('echo.shell.common.cancel')}
					</button>
					<button
						type="submit"
						disabled={saving}
						class="rounded-lg bg-gray-900 px-3 py-1.5 text-xs font-medium text-white hover:bg-gray-800 disabled:opacity-50 dark:bg-white dark:text-gray-900 dark:hover:bg-gray-200"
					>
						{$i18n.t('echo.shell.folders.save')}
					</button>
				</div>
			</form>
		</div>
	</div>
{/if}
