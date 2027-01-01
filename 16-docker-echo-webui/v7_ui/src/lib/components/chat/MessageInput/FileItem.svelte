<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import i18n from '$lib/i18n';
	import Icon from '$lib/components/icons/Icon.svelte';

	export interface ComposerFileEntry {
		id: string;
		name: string;
		type?: 'file' | 'image' | 'audio' | 'video' | string;
		mimeType?: string;
		size?: number;
		progress?: number;
		status?: 'uploading' | 'processing' | 'uploaded' | 'error' | string;
		url?: string;
		error?: string;
		file?: File;
		serverId?: string;
	}

	let {
		item,
		onRemove,
		onClick
	}: {
		item: ComposerFileEntry;
		onRemove?: (id: string) => void;
		onClick?: (item: ComposerFileEntry) => void;
	} = $props();

	function formatSize(bytes?: number): string {
		if (!bytes || bytes <= 0) return '';
		if (bytes < 1024) return `${bytes} B`;
		if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
		if (bytes < 1024 * 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
		return `${(bytes / (1024 * 1024 * 1024)).toFixed(2)} GB`;
	}

	const isImage = $derived(
		item.type === 'image' || Boolean(item.mimeType?.startsWith('image/'))
	);
	const isBusy = $derived(item.status === 'uploading' || item.status === 'processing');
	const pct = $derived(Math.max(0, Math.min(100, Math.round(item.progress ?? 0))));
</script>

<div
	class="group relative flex max-w-[14rem] items-center gap-2 rounded-xl border px-2.5 py-1.5 text-xs transition {item.status === 'error'
		? 'border-red-300 bg-red-50/70 text-red-700 dark:border-red-800 dark:bg-red-950/40 dark:text-red-300'
		: 'border-gray-200 bg-gray-50/80 text-gray-800 dark:border-gray-700 dark:bg-gray-800/80 dark:text-gray-200'}"
>
	{#if isImage && item.url}
		<img src={item.url} alt={item.name} class="size-8 shrink-0 rounded-lg object-cover" />
	{:else}
		<div class="flex size-8 shrink-0 items-center justify-center rounded-lg bg-white text-gray-500 shadow-2xs dark:bg-gray-900 dark:text-gray-400">
			<Icon name="file" className="size-4" />
		</div>
	{/if}

	<button
		type="button"
		onclick={() => onClick?.(item)}
		class="min-w-0 flex-1 text-left"
		title={item.error || item.name}
	>
		<div class="truncate font-medium">{item.name}</div>
		<div class="truncate text-[10px] text-gray-500 dark:text-gray-400">
			{#if item.status === 'uploading'}
				{$i18n.t('echo.composer.uploading_pct', { pct, defaultValue: `Uploading ${pct}%` })}
			{:else if item.status === 'processing'}
				{$i18n.t('echo.composer.processing', { defaultValue: 'Processing…' })}
			{:else if item.status === 'error'}
				{item.error || $i18n.t('echo.composer.upload_error', { defaultValue: 'Upload failed' })}
			{:else}
				{formatSize(item.size)}
			{/if}
		</div>
	</button>

	{#if onRemove}
		<button
			type="button"
			aria-label={$i18n.t('echo.composer.remove_file', { defaultValue: 'Remove file' })}
			onclick={() => onRemove(item.id)}
			class="shrink-0 rounded-full p-0.5 text-gray-400 hover:bg-gray-200 hover:text-gray-700 dark:hover:bg-gray-700 dark:hover:text-gray-100"
		>
			<Icon name="x" className="size-3.5" />
		</button>
	{/if}

	{#if isBusy}
		<div class="absolute inset-x-1 bottom-0.5 h-0.5 overflow-hidden rounded-full bg-gray-200 dark:bg-gray-700">
			<div
				class="h-full bg-indigo-500 transition-all duration-150"
				style="width: {item.status === 'processing' ? 100 : pct}%"
			></div>
		</div>
	{/if}
</div>
