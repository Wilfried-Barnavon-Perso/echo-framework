<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { getContext } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as I18nInstance } from 'i18next';
	import type { PromptAccessResponse } from '$lib/apis/prompts';
	import Icon from '$lib/components/icons/Icon.svelte';

	const i18n = getContext<Writable<I18nInstance>>('i18n');

	let {
		prompt,
		onEdit,
		onClone,
		onExport,
		onToggle,
		onAccess,
		onDelete
	}: {
		prompt: PromptAccessResponse;
		onEdit?: () => void;
		onClone?: () => void;
		onExport?: () => void;
		onToggle?: () => void;
		onAccess?: () => void;
		onDelete?: () => void;
	} = $props();

	let open = $state(false);

	const run = (cb?: () => void) => {
		open = false;
		cb?.();
	};
</script>

<svelte:window
	onclick={() => {
		if (open) open = false;
	}}
/>

<div class="relative inline-block">
	<button
		type="button"
		aria-label={$i18n.t('echo.prompts.actions', { defaultValue: 'Prompt actions' })}
		aria-expanded={open}
		onclick={(e) => {
			e.stopPropagation();
			open = !open;
		}}
		class="rounded-lg p-1.5 text-gray-500 hover:bg-gray-100 hover:text-gray-800 dark:hover:bg-gray-800 dark:hover:text-gray-200"
	>
		<Icon name="ellipsis" className="size-4" />
	</button>

	{#if open}
		<div
			role="menu"
			tabindex="-1"
			onclick={(e) => e.stopPropagation()}
			onkeydown={(e) => {
				if (e.key === 'Escape') open = false;
			}}
			class="absolute right-0 z-30 mt-1 w-44 rounded-xl border border-gray-200 bg-white p-1 text-xs shadow-lg dark:border-gray-700 dark:bg-gray-900"
		>
			{#if onEdit}
				<button type="button" role="menuitem" onclick={() => run(onEdit)} class="flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-left hover:bg-gray-100 dark:hover:bg-gray-800">
					<Icon name="edit" className="size-3.5" />
					<span>{$i18n.t('echo.prompts.edit', { defaultValue: 'Edit' })}</span>
				</button>
			{/if}
			{#if onClone}
				<button type="button" role="menuitem" onclick={() => run(onClone)} class="flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-left hover:bg-gray-100 dark:hover:bg-gray-800">
					<Icon name="clone" className="size-3.5" />
					<span>{$i18n.t('echo.prompts.clone', { defaultValue: 'Clone' })}</span>
				</button>
			{/if}
			{#if onExport}
				<button type="button" role="menuitem" onclick={() => run(onExport)} class="flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-left hover:bg-gray-100 dark:hover:bg-gray-800">
					<Icon name="download" className="size-3.5" />
					<span>{$i18n.t('echo.shell.chat_menu.export_json', { defaultValue: 'Export JSON' })}</span>
				</button>
			{/if}
			{#if onToggle && prompt.write_access !== false}
				<button type="button" role="menuitem" onclick={() => run(onToggle)} class="flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-left hover:bg-gray-100 dark:hover:bg-gray-800">
					<Icon name="check" className="size-3.5" />
					<span>
						{prompt.is_active === false
							? $i18n.t('echo.prompts.enable', { defaultValue: 'Enable' })
							: $i18n.t('echo.prompts.disable', { defaultValue: 'Disable' })}
					</span>
				</button>
			{/if}
			{#if onAccess && prompt.write_access !== false}
				<button type="button" role="menuitem" onclick={() => run(onAccess)} class="flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-left hover:bg-gray-100 dark:hover:bg-gray-800">
					<Icon name="share" className="size-3.5" />
					<span>{$i18n.t('echo.access.title', { defaultValue: 'Access control' })}</span>
				</button>
			{/if}
			{#if onDelete && prompt.write_access !== false}
				<hr class="my-1 border-gray-100 dark:border-gray-800" />
				<button type="button" role="menuitem" onclick={() => run(onDelete)} class="flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-left text-red-600 hover:bg-red-50 dark:text-red-400 dark:hover:bg-red-950/40">
					<Icon name="trash" className="size-3.5" />
					<span>{$i18n.t('echo.common.delete')}</span>
				</button>
			{/if}
		</div>
	{/if}
</div>
