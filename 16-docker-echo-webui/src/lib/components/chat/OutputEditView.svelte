<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import i18n from '$lib/i18n';

	let {
		content = $bindable(''),
		onSave,
		onSaveAsCopy,
		onCancel
	}: {
		content?: string;
		onSave: (value: string) => void | Promise<void>;
		onSaveAsCopy?: (value: string) => void | Promise<void>;
		onCancel: () => void;
	} = $props();
</script>

<div class="w-full rounded-2xl border border-gray-200 bg-gray-50 p-3 dark:border-gray-800 dark:bg-gray-900">
	<textarea
		id="echo-lib-components-chat-outputeditview-1"
		name="echo-lib-components-chat-outputeditview-1"
		bind:value={content}
		rows="4"
		class="w-full resize-y rounded-lg border border-gray-200 bg-white px-3 py-2 text-sm text-gray-900 outline-hidden dark:border-gray-700 dark:bg-gray-950 dark:text-gray-100"
	></textarea>

	<div class="mt-2 flex flex-wrap justify-end gap-1.5">
		<button
			type="button"
			class="h-7 rounded-lg px-2.5 text-xs text-gray-600 hover:bg-gray-200/70 dark:text-gray-300 dark:hover:bg-gray-800"
			onclick={onCancel}
		>
			{$i18n.t('echo.common.cancel')}
		</button>
		{#if onSaveAsCopy}
			<button
				type="button"
				class="h-7 rounded-lg bg-gray-200 px-2.5 text-xs text-gray-800 hover:bg-gray-300 dark:bg-gray-800 dark:text-gray-100"
				onclick={() => onSaveAsCopy(content)}
			>
				{$i18n.t('echo.chat.save_as_copy', { defaultValue: 'Save As Copy' })}
			</button>
		{/if}
		<button
			type="button"
			class="h-7 rounded-lg bg-gray-900 px-2.5 text-xs text-white hover:bg-black dark:bg-gray-100 dark:text-gray-900"
			onclick={() => onSave(content)}
		>
			{$i18n.t('echo.common.save')}
		</button>
	</div>
</div>
