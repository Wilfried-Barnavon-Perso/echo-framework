<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { getContext } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as I18nInstance } from 'i18next';
	import { getFunctionById, type AdminFunctionItem } from '$lib/apis/admin';
	import Badge from '$lib/components/common/Badge.svelte';

	const i18n = getContext<Writable<I18nInstance>>('i18n');

	let { id = '' }: { id?: string } = $props();

	let fnItem = $state<AdminFunctionItem | null>(null);
	let loading = $state(false);

	$effect(() => {
		if (!id) return;
		loading = true;
		const token = typeof localStorage !== 'undefined' ? (localStorage.getItem('token') ?? '') : '';
		void getFunctionById(token, id)
			.then((res) => {
				fnItem = res;
			})
			.catch(() => {
				fnItem = null;
			})
			.finally(() => {
				loading = false;
			});
	});
</script>

<div class="space-y-4 text-xs">
	<div class="flex flex-wrap items-center justify-between gap-2">
		<div class="flex items-center gap-2">
			<a
				href="/admin/functions"
				class="rounded-lg border border-gray-200 px-2.5 py-1 hover:bg-gray-50 dark:border-gray-700 dark:hover:bg-gray-800"
			>
				← {$i18n.t('echo.admin.nav_functions', { defaultValue: 'Fonctions' })}
			</a>
			<h2 class="text-sm font-semibold">{fnItem?.name || id}</h2>
			{#if fnItem?.type}
				<Badge tone="neutral">{fnItem.type}</Badge>
			{/if}
		</div>
		<Badge tone="warning">
			{$i18n.t('echo.admin.function_editor_readonly', { defaultValue: 'Lecture seule' })}
		</Badge>
	</div>

	{#if loading}
		<p class="py-8 text-center text-gray-500">{$i18n.t('echo.shell.common.loading', { defaultValue: 'Chargement…' })}</p>
	{:else if !fnItem}
		<p class="py-8 text-center text-gray-500">{$i18n.t('echo.admin.function_not_found', { defaultValue: 'Fonction introuvable.' })}</p>
	{:else}
		<div class="space-y-2">
			<label for="admin-function-source" class="block text-[11px] font-medium text-gray-500 dark:text-gray-400">
				{$i18n.t('echo.admin.function_source_label', { defaultValue: 'Code source (lecture seule)' })}
			</label>
			<textarea
				id="admin-function-source"
				name="functionSource"
				readonly
				rows="24"
				value={fnItem.content ?? ''}
				class="w-full rounded-xl border border-gray-200 bg-gray-50 p-3 font-mono text-[11px] leading-relaxed text-gray-800 outline-none dark:border-gray-800 dark:bg-gray-950 dark:text-gray-200"
			></textarea>
		</div>
	{/if}
</div>
