<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import i18n from '$lib/i18n';
	import type { ModelItem } from '$lib/types';

	let {
		selectedModels = [],
		onSelectPrompt = () => {}
	}: {
		selectedModels?: ModelItem[];
		onSelectPrompt?: (prompt: string) => void;
	} = $props();

	let modelName = $derived(selectedModels[0]?.name || selectedModels[0]?.id || 'ECHO');
</script>

<div class="m-auto flex max-w-xl flex-col items-center px-6 py-12 text-center">
	<div class="mb-3 text-2xl font-medium tracking-tight text-gray-900 dark:text-gray-100">
		{modelName}
	</div>
	<p class="text-sm text-gray-500 dark:text-gray-400">
		{$i18n.t('echo.chat.placeholder_subtitle', {
			defaultValue: 'How can I help you today?'
		})}
	</p>
	{#if onSelectPrompt}
		<button
			type="button"
			class="sr-only"
			aria-label={$i18n.t('echo.chat.placeholder_subtitle', { defaultValue: 'Select prompt' })}
			onclick={() => onSelectPrompt('')}
		></button>
	{/if}
</div>
