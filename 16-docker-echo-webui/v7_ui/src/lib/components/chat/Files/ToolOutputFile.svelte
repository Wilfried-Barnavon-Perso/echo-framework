<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import Icon from '$lib/components/icons/Icon.svelte';
	import { getFileIconName } from '$lib/utils/fileIcon';
	import { getFileContentUrl } from '$lib/apis/files';

	let {
		file,
		onOpen
	}: {
		file: { id?: string; filename?: string; name?: string; content_type?: string; url?: string };
		onOpen?: (file: { id?: string; filename?: string; name?: string; content_type?: string; url?: string }) => void;
	} = $props();

	const label = $derived(file.filename || file.name || file.id || 'file');
	const iconName = $derived(getFileIconName(label, file.content_type));
	const downloadUrl = $derived(file.url || (file.id ? getFileContentUrl(file.id) : ''));
</script>

<div class="inline-flex items-center gap-2 rounded-lg border border-gray-200 bg-gray-50 px-2.5 py-1.5 text-xs dark:border-gray-800 dark:bg-gray-900">
	<Icon name={iconName} className="size-4 shrink-0 text-gray-500" />
	<button
		type="button"
		class="max-w-52 truncate font-medium text-gray-800 hover:underline dark:text-gray-100"
		onclick={() => onOpen?.(file)}
	>
		{label}
	</button>
	{#if downloadUrl}
		<a
			href={downloadUrl}
			download={label}
			class="rounded p-0.5 text-gray-500 hover:bg-gray-200 hover:text-gray-800 dark:hover:bg-gray-800 dark:hover:text-gray-100"
			aria-label="Download"
		>
			<Icon name="download" className="size-3.5" />
		</a>
	{/if}
</div>
