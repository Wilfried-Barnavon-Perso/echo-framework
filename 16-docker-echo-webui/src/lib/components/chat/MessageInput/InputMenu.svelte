<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import i18n from '$lib/i18n';
	import Icon from '$lib/components/icons/Icon.svelte';

	let {
		show = $bindable(false),
		fileUploadEnabled = true,
		screenCaptureSupported = false,
		onUploadFiles,
		onCaptureScreen
	}: {
		show?: boolean;
		fileUploadEnabled?: boolean;
		screenCaptureSupported?: boolean;
		onUploadFiles?: () => void;
		onCaptureScreen?: () => void;
	} = $props();
</script>

<div class="relative">
	<button
		type="button"
		aria-label={$i18n.t('echo.composer.attach_menu', { defaultValue: 'Attach' })}
		onclick={() => (show = !show)}
		class="flex size-8 items-center justify-center rounded-full text-gray-600 transition hover:bg-gray-100 hover:text-gray-900 dark:text-gray-300 dark:hover:bg-gray-800 dark:hover:text-gray-100"
	>
		<Icon name="plus" className="size-4" />
	</button>

	{#if show}
		<div
			role="menu"
			class="absolute bottom-full left-0 z-50 mb-2 w-52 rounded-2xl border border-gray-200 bg-white p-1.5 shadow-xl dark:border-gray-700 dark:bg-gray-900"
		>
			{#if fileUploadEnabled}
				<button
					type="button"
					role="menuitem"
					onclick={() => {
						show = false;
						onUploadFiles?.();
					}}
					class="flex w-full items-center gap-2.5 rounded-xl px-2.5 py-2 text-left text-xs text-gray-800 hover:bg-gray-100 dark:text-gray-200 dark:hover:bg-gray-800"
				>
					<Icon name="file" className="size-4 text-gray-500" />
					<span>{$i18n.t('echo.composer.upload_files', { defaultValue: 'Upload files' })}</span>
				</button>
			{/if}
			{#if screenCaptureSupported}
				<button
					type="button"
					role="menuitem"
					onclick={() => {
						show = false;
						onCaptureScreen?.();
					}}
					class="flex w-full items-center gap-2.5 rounded-xl px-2.5 py-2 text-left text-xs text-gray-800 hover:bg-gray-100 dark:text-gray-200 dark:hover:bg-gray-800"
				>
					<Icon name="monitor" className="size-4 text-gray-500" />
					<span>{$i18n.t('echo.composer.capture_screen', { defaultValue: 'Capture screen' })}</span>
				</button>
			{/if}
		</div>
	{/if}
</div>
