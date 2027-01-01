<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { getContext } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as I18nInstance } from 'i18next';
	import { getUserPreviewByAdmin, type AdminUserPreview } from '$lib/apis/admin';
	import Icon from '$lib/components/icons/Icon.svelte';

	const i18n = getContext<Writable<I18nInstance>>('i18n');

	let {
		show = $bindable(false),
		userId = '',
		userName = ''
	}: {
		show?: boolean;
		userId?: string;
		userName?: string;
	} = $props();

	let preview = $state<AdminUserPreview | null>(null);
	let loading = $state(false);

	$effect(() => {
		if (!show || !userId) return;
		loading = true;
		const token = typeof localStorage !== 'undefined' ? (localStorage.getItem('token') ?? '') : '';
		void getUserPreviewByAdmin(token, userId)
			.then((res) => {
				preview = res;
			})
			.catch(() => {
				preview = null;
			})
			.finally(() => {
				loading = false;
			});
	});
</script>

{#if show}
	<div class="fixed inset-0 z-[160] flex items-center justify-center bg-black/55 p-4">
		<div
			role="dialog"
			aria-modal="true"
			class="flex max-h-[80dvh] w-full max-w-xl flex-col rounded-2xl border border-gray-200 bg-white p-4 shadow-xl dark:border-gray-800 dark:bg-gray-900"
		>
			<div class="mb-3 flex items-center justify-between gap-2">
				<h2 class="truncate text-sm font-semibold text-gray-900 dark:text-gray-100">
					{$i18n.t('echo.admin.user_preview_title', { defaultValue: 'Accès ressources' })} — {userName || userId}
				</h2>
				<button
					type="button"
					aria-label={$i18n.t('echo.shell.common.dismiss', { defaultValue: 'Fermer' })}
					onclick={() => (show = false)}
					class="rounded-lg p-1 text-gray-500 hover:bg-gray-100 dark:hover:bg-gray-800"
				>
					<Icon name="x" className="size-4" />
				</button>
			</div>

			<div class="min-h-0 flex-1 space-y-3 overflow-y-auto text-xs">
				{#if loading}
					<p class="py-6 text-center text-gray-500">{$i18n.t('echo.shell.common.loading', { defaultValue: 'Chargement…' })}</p>
				{:else if !preview}
					<p class="py-6 text-center text-gray-500">{$i18n.t('echo.admin.user_preview_empty', { defaultValue: 'Aperçu indisponible.' })}</p>
				{:else}
					{#each [
						{ label: $i18n.t('echo.admin.preview_models', { defaultValue: 'Modèles' }), data: preview.models },
						{ label: $i18n.t('echo.admin.preview_knowledge', { defaultValue: 'Bases de connaissances' }), data: preview.knowledge },
						{ label: $i18n.t('echo.admin.preview_tools', { defaultValue: 'Outils' }), data: preview.tools }
					] as block (block.label)}
						<section class="rounded-xl border border-gray-200/80 p-3 dark:border-gray-800">
							<div class="mb-1.5 flex items-center justify-between font-semibold">
								<span>{block.label}</span>
								<span class="font-mono text-[11px] text-gray-500">
									{block.data?.items.length ?? 0} / {block.data?.total ?? 0}
								</span>
							</div>
							{#if (block.data?.items.length ?? 0) === 0}
								<p class="text-[11px] text-gray-400">—</p>
							{:else}
								<div class="flex flex-wrap gap-1.5">
									{#each block.data?.items ?? [] as entry (entry.id)}
										<span class="rounded-md bg-gray-100 px-2 py-0.5 text-[11px] dark:bg-gray-800">
											{entry.name || entry.id}
										</span>
									{/each}
								</div>
							{/if}
						</section>
					{/each}
				{/if}
			</div>
		</div>
	</div>
{/if}
