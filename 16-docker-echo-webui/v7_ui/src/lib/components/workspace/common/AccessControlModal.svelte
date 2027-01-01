<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { getContext } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as I18nInstance } from 'i18next';
	import AccessControl, { type AccessGrantItem } from './AccessControl.svelte';
	import Icon from '$lib/components/icons/Icon.svelte';

	const i18n = getContext<Writable<I18nInstance>>('i18n');

	let {
		show = $bindable(false),
		accessGrants = $bindable<AccessGrantItem[]>([]),
		title = '',
		onSave
	}: {
		show?: boolean;
		accessGrants?: AccessGrantItem[];
		title?: string;
		onSave?: (grants: AccessGrantItem[]) => void | Promise<void>;
	} = $props();

	let draft = $state<AccessGrantItem[]>([]);
	let saving = $state(false);

	$effect(() => {
		if (show) {
			draft = accessGrants.map((g) => ({ ...g }));
		}
	});

	const save = async () => {
		saving = true;
		try {
			accessGrants = draft.map((g) => ({ ...g }));
			await onSave?.(accessGrants);
			show = false;
		} finally {
			saving = false;
		}
	};
</script>

{#if show}
	<div class="fixed inset-0 z-[150] flex items-center justify-center bg-black/50 p-4">
		<div
			role="dialog"
			aria-modal="true"
			aria-label={title || $i18n.t('echo.access.title', { defaultValue: 'Access control' })}
			class="w-full max-w-md rounded-2xl border border-gray-200 bg-white p-4 shadow-xl dark:border-gray-800 dark:bg-gray-900"
		>
			<div class="mb-3 flex items-center justify-between">
				<h2 class="text-sm font-semibold text-gray-900 dark:text-gray-100">
					{title || $i18n.t('echo.access.title', { defaultValue: 'Access control' })}
				</h2>
				<button
					type="button"
					aria-label={$i18n.t('echo.common.close')}
					onclick={() => (show = false)}
					class="rounded-lg p-1 text-gray-500 hover:bg-gray-100 dark:hover:bg-gray-800"
				>
					<Icon name="x" className="size-4" />
				</button>
			</div>

			<AccessControl bind:accessGrants={draft} idPrefix="access-modal" />

			<div class="mt-4 flex justify-end gap-2">
				<button
					type="button"
					onclick={() => (show = false)}
					class="rounded-lg border border-gray-200 px-3 py-1.5 text-xs font-medium hover:bg-gray-50 dark:border-gray-700 dark:hover:bg-gray-800"
				>
					{$i18n.t('echo.common.cancel')}
				</button>
				<button
					type="button"
					disabled={saving}
					onclick={() => void save()}
					class="rounded-lg bg-gray-900 px-3 py-1.5 text-xs font-medium text-white hover:bg-black disabled:opacity-50 dark:bg-gray-100 dark:text-gray-900"
				>
					{$i18n.t('echo.common.save')}
				</button>
			</div>
		</div>
	</div>
{/if}
