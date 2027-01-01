<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { getContext } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as I18nInstance } from 'i18next';
	import { getFunctionsList, type AdminFunctionItem } from '$lib/apis/admin';
	import type { EchoHostComponent } from '$lib/stores/echo/hostComponents';
	import Badge from '$lib/components/common/Badge.svelte';
	import Icon from '$lib/components/icons/Icon.svelte';

	const i18n = getContext<Writable<I18nInstance>>('i18n');

	let {
		valvesModalComponent = null
	}: {
		valvesModalComponent?: EchoHostComponent | null;
	} = $props();

	let items = $state<AdminFunctionItem[]>([]);
	let loading = $state(false);
	let showValves = $state(false);
	let selectedFunction = $state<AdminFunctionItem | null>(null);

	$effect(() => {
		loading = true;
		const token = typeof localStorage !== 'undefined' ? (localStorage.getItem('token') ?? '') : '';
		void getFunctionsList(token)
			.then((res) => {
				items = Array.isArray(res) ? res : [];
			})
			.catch(() => {
				items = [];
			})
			.finally(() => {
				loading = false;
			});
	});

	function openValves(fnItem: AdminFunctionItem) {
		selectedFunction = fnItem;
		showValves = true;
	}
</script>

<div class="space-y-4 text-xs">
	<div class="rounded-xl border border-amber-200 bg-amber-50/70 px-3.5 py-2.5 text-amber-900 dark:border-amber-900/60 dark:bg-amber-950/30 dark:text-amber-200">
		{$i18n.t('echo.admin.functions_readonly_banner', {
			defaultValue: 'Fonctions système gérées en lecture seule.'
		})}
	</div>

	{#if loading}
		<p class="py-8 text-center text-gray-500">{$i18n.t('echo.shell.common.loading', { defaultValue: 'Chargement…' })}</p>
	{:else if items.length === 0}
		<p class="py-8 text-center text-gray-500">{$i18n.t('echo.admin.functions_empty', { defaultValue: 'Aucune fonction enregistrée.' })}</p>
	{:else}
		<ul class="divide-y divide-gray-200/70 rounded-xl border border-gray-200/80 dark:divide-gray-800 dark:border-gray-800">
			{#each items as item (item.id)}
				<li class="flex items-center justify-between gap-3 px-4 py-3">
					<div class="min-w-0 flex-1">
						<div class="flex flex-wrap items-center gap-2">
							<a
								href={`/admin/functions/edit?id=${encodeURIComponent(item.id)}`}
								class="truncate font-semibold hover:underline"
							>
								{item.name}
							</a>
							<Badge tone="neutral">{item.type}</Badge>
							<Badge tone={item.is_active ? 'success' : 'neutral'}>
								{item.is_active
									? $i18n.t('echo.admin.status_enabled', { defaultValue: 'Activée' })
									: $i18n.t('echo.admin.status_disabled', { defaultValue: 'Désactivée' })}
							</Badge>
						</div>
						{#if item.meta?.description}
							<p class="mt-0.5 truncate text-[11px] text-gray-500 dark:text-gray-400">
								{item.meta.description}
							</p>
						{/if}
					</div>
					<div class="flex shrink-0 items-center gap-1.5">
						<a
							href={`/admin/functions/edit?id=${encodeURIComponent(item.id)}`}
							class="rounded-lg border border-gray-200 px-2.5 py-1 hover:bg-gray-50 dark:border-gray-700 dark:hover:bg-gray-800"
						>
							{$i18n.t('echo.admin.functions_view_source', { defaultValue: 'Voir le code' })}
						</a>
						{#if valvesModalComponent}
							<button
								type="button"
								aria-label={$i18n.t('echo.admin.functions_valves', { defaultValue: 'Valves' })}
								onclick={() => openValves(item)}
								class="rounded-lg border border-gray-200 p-1.5 hover:bg-gray-50 dark:border-gray-700 dark:hover:bg-gray-800"
							>
								<Icon name="settings" className="size-3.5" />
							</button>
						{/if}
					</div>
				</li>
			{/each}
		</ul>
	{/if}
</div>

{#if valvesModalComponent && showValves && selectedFunction}
	{@const ValvesModal = valvesModalComponent}
	<ValvesModal bind:show={showValves} type="function" id={selectedFunction.id} />
{/if}
