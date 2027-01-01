<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { getContext } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as I18nInstance } from 'i18next';
	import JSZip from 'jszip';
	import {
		deleteFileById,
		getFileBlob,
		getFiles,
		type StoredFileItem
	} from '$lib/apis/files';
	import Icon from '$lib/components/icons/Icon.svelte';

	const i18n = getContext<Writable<I18nInstance>>('i18n');
	const DELETE_BATCH_SIZE = 3;

	let {
		show = $bindable(false)
	}: {
		show?: boolean;
	} = $props();

	let items = $state<StoredFileItem[]>([]);
	let selectedIds = $state<string[]>([]);
	let loading = $state(false);
	let busy = $state(false);

	const getToken = () =>
		typeof localStorage !== 'undefined' ? (localStorage.getItem('token') ?? '') : '';

	const load = async () => {
		loading = true;
		try {
			const res = await getFiles(getToken(), { content: false, limit: 200 });
			items = res.items ?? [];
			selectedIds = [];
		} catch {
			items = [];
		} finally {
			loading = false;
		}
	};

	const toggle = (id: string) => {
		selectedIds = selectedIds.includes(id)
			? selectedIds.filter((entry) => entry !== id)
			: [...selectedIds, id];
	};

	const deleteSelected = async () => {
		if (selectedIds.length === 0) return;
		busy = true;
		const token = getToken();
		const queue = [...selectedIds];
		try {
			for (let i = 0; i < queue.length; i += DELETE_BATCH_SIZE) {
				const batch = queue.slice(i, i + DELETE_BATCH_SIZE);
				await Promise.allSettled(batch.map((id) => deleteFileById(token, id)));
			}
			await load();
		} finally {
			busy = false;
		}
	};

	const downloadZip = async () => {
		const target = items.filter((it) => selectedIds.includes(it.id));
		if (target.length === 0) return;
		busy = true;
		try {
			const zip = new JSZip();
			const token = getToken();
			for (const file of target) {
				const blob = await getFileBlob(token, file.id);
				zip.file(file.filename || file.id, blob);
			}
			const archive = await zip.generateAsync({ type: 'blob' });
			const url = URL.createObjectURL(archive);
			const a = document.createElement('a');
			a.href = url;
			a.download = 'echo-files.zip';
			document.body.appendChild(a);
			a.click();
			a.remove();
			URL.revokeObjectURL(url);
		} finally {
			busy = false;
		}
	};

	$effect(() => {
		if (show) void load();
	});
</script>

{#if show}
	<div class="fixed inset-0 z-[150] flex items-center justify-center bg-black/50 p-4">
		<div
			role="dialog"
			aria-modal="true"
			class="flex max-h-[80dvh] w-full max-w-2xl flex-col rounded-2xl border border-gray-200 bg-white p-4 shadow-xl dark:border-gray-800 dark:bg-gray-900"
		>
			<div class="mb-3 flex items-center justify-between gap-2">
				<h2 class="text-sm font-semibold text-gray-900 dark:text-gray-100">
					{$i18n.t('echo.shell.modals.files_title')}
				</h2>
				<div class="flex items-center gap-1.5">
					{#if selectedIds.length > 0}
						<button
							type="button"
							disabled={busy}
							onclick={() => void downloadZip()}
							class="inline-flex items-center gap-1 rounded-lg border border-gray-200 px-2.5 py-1 text-xs hover:bg-gray-50 disabled:opacity-50 dark:border-gray-700 dark:hover:bg-gray-800"
						>
							<Icon name="download" className="size-3.5" />
							<span>{$i18n.t('echo.shell.modals.download_zip')}</span>
						</button>
						<button
							type="button"
							disabled={busy}
							onclick={() => void deleteSelected()}
							class="inline-flex items-center gap-1 rounded-lg bg-red-600 px-2.5 py-1 text-xs text-white hover:bg-red-700 disabled:opacity-50"
						>
							<Icon name="trash" className="size-3.5" />
							<span>{$i18n.t('echo.shell.modals.delete_selected', { count: selectedIds.length })}</span>
						</button>
					{/if}
					<button
						type="button"
						aria-label={$i18n.t('echo.shell.common.dismiss')}
						onclick={() => (show = false)}
						class="rounded-lg p-1 text-gray-500 hover:bg-gray-100 dark:hover:bg-gray-800"
					>
						<Icon name="x" className="size-4" />
					</button>
				</div>
			</div>

			<div class="min-h-0 flex-1 overflow-y-auto">
				{#if loading}
					<p class="py-6 text-center text-xs text-gray-500">{$i18n.t('echo.shell.common.loading')}</p>
				{:else if items.length === 0}
					<p class="py-6 text-center text-xs text-gray-500">{$i18n.t('echo.shell.modals.empty_files')}</p>
				{:else}
					<ul class="flex flex-col gap-1">
						{#each items as item (item.id)}
							<li class="flex items-center gap-2 rounded-lg border border-gray-200/70 px-3 py-2 text-xs dark:border-gray-800">
								<input
		id="echo-lib-components-layout-modals-filesmodal-1"
		name="echo-lib-components-layout-modals-filesmodal-1"
									type="checkbox"
									checked={selectedIds.includes(item.id)}
									onchange={() => toggle(item.id)}
									class="size-3.5 accent-gray-900 dark:accent-white"
								/>
								<Icon name="file" className="size-3.5 shrink-0 text-gray-400" />
								<span class="min-w-0 flex-1 truncate">{item.filename || item.id}</span>
								<button
									type="button"
									aria-label={$i18n.t('echo.shell.chat_menu.delete')}
									onclick={() => void deleteFileById(getToken(), item.id).then(load)}
									class="rounded p-1 text-gray-400 hover:bg-red-50 hover:text-red-600 dark:hover:bg-red-950/40"
								>
									<Icon name="trash" className="size-3.5" />
								</button>
							</li>
						{/each}
					</ul>
				{/if}
			</div>
		</div>
	</div>
{/if}
