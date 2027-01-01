<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { getContext } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as I18nInstance } from 'i18next';
	import Icon from '$lib/components/icons/Icon.svelte';

	const i18n = getContext<Writable<I18nInstance>>('i18n');

	let {
		onEdit,
		onShare,
		onCreateSubfolder,
		onMarkRead,
		onDelete
	}: {
		onEdit?: () => void;
		onShare?: () => void;
		onCreateSubfolder?: () => void;
		onMarkRead?: () => void;
		onDelete?: () => void;
	} = $props();

	let open = $state(false);
</script>

<div class="relative">
	<button
		type="button"
		aria-label={$i18n.t('echo.shell.folders.menu_label')}
		aria-haspopup="menu"
		aria-expanded={open}
		onclick={(e) => {
			e.stopPropagation();
			open = !open;
		}}
		class="rounded p-0.5 text-gray-500 hover:bg-gray-200/70 hover:text-gray-900 dark:hover:bg-gray-700 dark:hover:text-gray-100"
	>
		<Icon name="ellipsis" className="size-3.5" />
	</button>
	{#if open}
		<div
			role="menu"
			class="absolute right-0 top-full z-50 mt-1 min-w-40 rounded-lg border border-gray-200 bg-white p-1 text-xs shadow-lg dark:border-gray-700 dark:bg-gray-900"
		>
			{#if onEdit}
				<button
					type="button"
					role="menuitem"
					onclick={() => {
						open = false;
						onEdit();
					}}
					class="flex w-full items-center gap-2 rounded-md px-2 py-1.5 text-left hover:bg-gray-100 dark:hover:bg-gray-800"
				>
					<Icon name="edit" className="size-3.5" />
					<span>{$i18n.t('echo.shell.folders.edit')}</span>
				</button>
			{/if}
			{#if onCreateSubfolder}
				<button
					type="button"
					role="menuitem"
					onclick={() => {
						open = false;
						onCreateSubfolder();
					}}
					class="flex w-full items-center gap-2 rounded-md px-2 py-1.5 text-left hover:bg-gray-100 dark:hover:bg-gray-800"
				>
					<Icon name="plus" className="size-3.5" />
					<span>{$i18n.t('echo.shell.folders.new_subfolder')}</span>
				</button>
			{/if}
			{#if onShare}
				<button
					type="button"
					role="menuitem"
					onclick={() => {
						open = false;
						onShare();
					}}
					class="flex w-full items-center gap-2 rounded-md px-2 py-1.5 text-left hover:bg-gray-100 dark:hover:bg-gray-800"
				>
					<Icon name="share" className="size-3.5" />
					<span>{$i18n.t('echo.shell.folders.share')}</span>
				</button>
			{/if}
			{#if onMarkRead}
				<button
					type="button"
					role="menuitem"
					onclick={() => {
						open = false;
						onMarkRead();
					}}
					class="flex w-full items-center gap-2 rounded-md px-2 py-1.5 text-left hover:bg-gray-100 dark:hover:bg-gray-800"
				>
					<Icon name="check" className="size-3.5" />
					<span>{$i18n.t('echo.shell.folders.mark_read')}</span>
				</button>
			{/if}
			{#if onDelete}
				<hr class="my-1 border-gray-200 dark:border-gray-800" />
				<button
					type="button"
					role="menuitem"
					onclick={() => {
						open = false;
						onDelete();
					}}
					class="flex w-full items-center gap-2 rounded-md px-2 py-1.5 text-left text-red-600 hover:bg-red-50 dark:text-red-400 dark:hover:bg-red-950/40"
				>
					<Icon name="trash" className="size-3.5" />
					<span>{$i18n.t('echo.shell.folders.delete')}</span>
				</button>
			{/if}
		</div>
	{/if}
</div>
