<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import type { Snippet } from 'svelte';
	import i18n from '$lib/i18n';
	import type { ModelItem } from '$lib/types';

	let {
		selectedModels = [],
		temporaryChatEnabled = false,
		composer
	}: {
		selectedModels?: ModelItem[];
		temporaryChatEnabled?: boolean;
		composer?: Snippet;
	} = $props();

	let title = $derived(selectedModels[0]?.name || selectedModels[0]?.id || 'ECHO');
</script>

<div class="mx-auto flex h-full w-full max-w-3xl flex-col items-center justify-center px-4">
	<div class="mb-6 text-center">
		<h1 class="text-3xl font-medium tracking-tight text-gray-900 dark:text-gray-100">
			{title}
		</h1>
		{#if temporaryChatEnabled}
			<p class="mt-2 text-xs text-amber-600 dark:text-amber-400">
				{$i18n.t('echo.chat.temporary_banner', {
					defaultValue: 'Temporary chat — not saved in history.'
				})}
			</p>
		{/if}
	</div>
	{#if composer}
		<div class="w-full">{@render composer()}</div>
	{/if}
</div>
