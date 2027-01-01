<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import i18n from '$lib/i18n';
	import Loader from '$lib/components/common/Loader.svelte';
	import Icon from '$lib/components/icons/Icon.svelte';

	let {
		id,
		content = '',
		files = [],
		sending = false,
		error = '',
		onSendNow,
		onEdit,
		onDelete
	}: {
		id: string;
		content?: string;
		files?: Array<Record<string, any>>;
		sending?: boolean;
		error?: string;
		onSendNow: (id: string) => void;
		onEdit?: (id: string) => void;
		onDelete: (id: string) => void;
	} = $props();

	let uploadFailed = $derived(files.some((f) => f.status === 'error'));
	let sendDisabled = $derived(sending || files.some((f) => f.status === 'uploading' || f.status === 'error'));
	let sendLabel = $derived(
		sending
			? $i18n.t('echo.queue.sending', { defaultValue: 'Sending…' })
			: uploadFailed
				? $i18n.t('echo.queue.upload_failed', { defaultValue: 'Upload failed' })
				: sendDisabled
					? $i18n.t('echo.queue.waiting_upload', { defaultValue: 'Waiting for upload' })
					: $i18n.t('echo.queue.send_now', { defaultValue: 'Send now' })
	);
</script>

<div class="flex items-center gap-2 px-2 py-1.5 text-sm">
	<span class="shrink-0 text-gray-400">
		<Icon name="arrow-right" className="size-3.5" />
	</span>

	<div class="flex min-w-0 flex-1 items-center gap-2">
		{#if files.length > 0}
			<span class="shrink-0 rounded bg-gray-100 px-1.5 py-0.5 text-[11px] text-gray-600 dark:bg-gray-800 dark:text-gray-300">
				{files.length}
			</span>
		{/if}
		{#if content}
			<p class="truncate text-gray-700 dark:text-gray-200">{content}</p>
		{:else if files.length === 0}
			<p class="truncate italic text-gray-400">
				{$i18n.t('echo.queue.empty_message', { defaultValue: 'Empty message' })}
			</p>
		{/if}
		{#if error}
			<span class="shrink-0 text-xs text-red-500" title={error}>
				{$i18n.t('echo.common.error')}
			</span>
		{:else if sending}
			<Loader size="sm" />
		{/if}
	</div>

	<div class="flex shrink-0 items-center gap-1">
		<button
			type="button"
			disabled={sendDisabled}
			title={sendLabel}
			aria-label={sendLabel}
			class="rounded p-1 text-gray-500 transition hover:bg-gray-100 hover:text-gray-800 disabled:opacity-40 dark:hover:bg-gray-800 dark:hover:text-gray-200"
			onclick={() => {
				if (!sendDisabled) onSendNow(id);
			}}
		>
			<Icon name="arrow-right" className="size-3.5 -rotate-90" />
		</button>
		{#if onEdit}
			<button
				type="button"
				disabled={sending}
				title={$i18n.t('echo.queue.edit', { defaultValue: 'Edit' })}
				aria-label={$i18n.t('echo.queue.edit', { defaultValue: 'Edit' })}
				class="rounded p-1 text-gray-500 transition hover:bg-gray-100 hover:text-gray-800 disabled:opacity-40 dark:hover:bg-gray-800 dark:hover:text-gray-200"
				onclick={() => onEdit(id)}
			>
				<Icon name="edit" className="size-3.5" />
			</button>
		{/if}
		<button
			type="button"
			disabled={sending}
			title={$i18n.t('echo.common.delete')}
			aria-label={$i18n.t('echo.common.delete')}
			class="rounded p-1 text-gray-500 transition hover:bg-gray-100 hover:text-red-500 disabled:opacity-40 dark:hover:bg-gray-800"
			onclick={() => onDelete(id)}
		>
			<Icon name="trash" className="size-3.5" />
		</button>
	</div>
</div>
