<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import i18n from '$lib/i18n';
	import Icon from '$lib/components/icons/Icon.svelte';

	let {
		show = $bindable(false),
		onSelectCamera,
		onSelectScreen
	}: {
		show?: boolean;
		onSelectCamera?: () => void;
		onSelectScreen?: () => void;
	} = $props();
</script>

<div class="relative">
	<button
		type="button"
		aria-label={$i18n.t('echo.call.video_source', { defaultValue: 'Video source' })}
		onclick={() => (show = !show)}
		class="flex size-10 items-center justify-center rounded-full bg-gray-100 text-gray-700 hover:bg-gray-200 dark:bg-gray-800 dark:text-gray-200 dark:hover:bg-gray-700"
	>
		<Icon name="monitor" className="size-4" />
	</button>

	{#if show}
		<div
			class="absolute bottom-full left-1/2 z-50 mb-2 w-44 -translate-x-1/2 rounded-xl border border-gray-200 bg-white p-1 shadow-xl dark:border-gray-700 dark:bg-gray-900"
		>
			<button
				type="button"
				onclick={() => {
					show = false;
					onSelectCamera?.();
				}}
				class="flex w-full items-center gap-2 rounded-lg px-3 py-2 text-left text-xs text-gray-800 hover:bg-gray-100 dark:text-gray-200 dark:hover:bg-gray-800"
			>
				<Icon name="user" className="size-3.5" />
				<span>{$i18n.t('echo.call.camera', { defaultValue: 'Camera' })}</span>
			</button>
			<button
				type="button"
				onclick={() => {
					show = false;
					onSelectScreen?.();
				}}
				class="flex w-full items-center gap-2 rounded-lg px-3 py-2 text-left text-xs text-gray-800 hover:bg-gray-100 dark:text-gray-200 dark:hover:bg-gray-800"
			>
				<Icon name="monitor" className="size-3.5" />
				<span>{$i18n.t('echo.call.screen_share', { defaultValue: 'Share screen' })}</span>
			</button>
		</div>
	{/if}
</div>
