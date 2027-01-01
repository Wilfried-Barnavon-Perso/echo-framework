<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import languages from '$lib/i18n/locales/languages.json';

	let {
		value = $bindable('en-US'),
		disabled = false,
		ariaLabel = '',
		onchange
	}: {
		value?: string;
		disabled?: boolean;
		ariaLabel?: string;
		onchange?: (next: string) => void;
	} = $props();
</script>

<select
		id="echo-lib-components-common-languagemodeselect-1"
		name="echo-lib-components-common-languagemodeselect-1"
	bind:value
	{disabled}
	aria-label={ariaLabel || undefined}
	onchange={() => onchange?.(value)}
	class="rounded-lg border border-gray-200 bg-white px-2.5 py-1.5 text-xs text-gray-900 outline-none focus:border-gray-400 disabled:opacity-50 dark:border-gray-700 dark:bg-gray-900 dark:text-gray-100"
>
	{#each languages as lang (lang.code)}
		<option value={lang.code}>{lang.title}</option>
	{/each}
</select>
