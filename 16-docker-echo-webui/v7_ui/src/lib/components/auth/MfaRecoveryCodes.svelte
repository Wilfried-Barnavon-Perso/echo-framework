<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { getContext } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as I18nInstance } from 'i18next';
	import { copyToClipboard } from '$lib/utils';

	const i18n = getContext<Writable<I18nInstance>>('i18n');

	let {
		codes = [],
		onConfirmed
	}: {
		codes?: string[];
		onConfirmed?: () => void;
	} = $props();

	let copied = $state(false);
	let saved = $state(false);

	async function handleCopy() {
		copied = await copyToClipboard(codes.join('\n'));
		if (copied) {
			setTimeout(() => {
				copied = false;
			}, 2000);
		}
	}

	function handleDownload() {
		const blob = new Blob([`${codes.join('\n')}\n`], { type: 'text/plain;charset=utf-8' });
		const url = URL.createObjectURL(blob);
		const a = document.createElement('a');
		a.href = url;
		a.download = 'echo-mfa-recovery-codes.txt';
		a.click();
		URL.revokeObjectURL(url);
	}
</script>

<div class="flex flex-col gap-3 rounded-xl border border-amber-300 bg-amber-50/70 p-4 dark:border-amber-800 dark:bg-amber-950/30">
	<h3 class="text-sm font-semibold text-amber-900 dark:text-amber-200">
		{$i18n.t('echo.shell.mfa.recovery_codes_title')}
	</h3>
	<p class="text-xs text-amber-800 dark:text-amber-300">
		{$i18n.t('echo.shell.mfa.recovery_codes_hint')}
	</p>
	<div class="grid grid-cols-2 gap-2 rounded-lg border border-amber-200 bg-white p-3 font-mono text-xs dark:border-amber-800/70 dark:bg-gray-950">
		{#each codes as code (code)}
			<span class="select-all text-center tracking-wider">{code}</span>
		{/each}
	</div>
	<div class="flex flex-wrap items-center gap-2">
		<button
			type="button"
			class="rounded-lg border border-gray-300 px-3 py-1.5 text-xs font-medium hover:bg-gray-100 dark:border-gray-700 dark:hover:bg-gray-800"
			onclick={handleCopy}
		>
			{copied ? $i18n.t('echo.shell.common.copied') : $i18n.t('echo.shell.common.copy')}
		</button>
		<button
			type="button"
			class="rounded-lg border border-gray-300 px-3 py-1.5 text-xs font-medium hover:bg-gray-100 dark:border-gray-700 dark:hover:bg-gray-800"
			onclick={handleDownload}
		>
			{$i18n.t('echo.shell.common.download')}
		</button>
	</div>
	{#if onConfirmed}
		<label class="flex items-center gap-2 text-xs text-gray-700 dark:text-gray-300">
			<input
		id="echo-lib-components-auth-mfarecoverycodes-1"
		name="echo-lib-components-auth-mfarecoverycodes-1" type="checkbox" bind:checked={saved} class="size-4 accent-gray-900 dark:accent-white" />
			<span>{$i18n.t('echo.shell.mfa.recovery_saved_confirm')}</span>
		</label>
		<button
			type="button"
			disabled={!saved}
			class="self-end rounded-lg bg-gray-900 px-4 py-1.5 text-xs font-medium text-white disabled:opacity-40 dark:bg-white dark:text-gray-900"
			onclick={() => onConfirmed?.()}
		>
			{$i18n.t('echo.shell.common.continue')}
		</button>
	{/if}
</div>
