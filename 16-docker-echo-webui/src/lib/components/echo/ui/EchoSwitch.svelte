<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 6.68.24.1 -->
<script lang="ts">
	import { createEventDispatcher, getContext } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as i18nType } from 'i18next';

	export let state = false;
	export let tooltip: boolean | string = false;
	export let ariaLabel = '';
	export let disabled = false;

	const i18n = getContext<Writable<i18nType> | undefined>('i18n');
	const dispatch = createEventDispatcher<{ change: boolean }>();

	$: titleAttr =
		typeof tooltip === 'string'
			? tooltip
			: tooltip === true
				? state
					? $i18n
						? $i18n.t('echo.common.enabled')
						: 'Enabled'
					: $i18n
						? $i18n.t('echo.common.disabled')
						: 'Disabled'
				: undefined;

	function toggle(): void {
		if (disabled) {
			return;
		}
		const next = !state;
		state = next;
		dispatch('change', next);
	}
</script>

<button
	type="button"
	role="switch"
	aria-checked={state}
	aria-label={ariaLabel || undefined}
	title={titleAttr}
	{disabled}
	class="relative inline-flex h-5 w-9 shrink-0 cursor-pointer items-center rounded-full transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-emerald-500/60 disabled:cursor-not-allowed disabled:opacity-50 {state
		? 'bg-emerald-600'
		: 'bg-gray-300 dark:bg-gray-700'}"
	on:click={toggle}
>
	<span
		class="pointer-events-none inline-block h-4 w-4 rounded-full bg-white shadow transition-transform {state
			? 'translate-x-4'
			: 'translate-x-0.5'}"
	/>
</button>
