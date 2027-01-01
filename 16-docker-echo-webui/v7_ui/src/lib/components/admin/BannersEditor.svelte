<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { getContext } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as I18nInstance } from 'i18next';
	import { toast } from 'svelte-sonner';
	import { banners as bannersStore } from '$lib/stores';
	import { getBannersConfig, setBannersConfig } from '$lib/apis/admin';
	import type { Banner } from '$lib/types';

	const i18n = getContext<Writable<I18nInstance>>('i18n');

	let items = $state<Banner[]>([]);
	let saving = $state(false);

	$effect(() => {
		const token = typeof localStorage !== 'undefined' ? (localStorage.getItem('token') ?? '') : '';
		void getBannersConfig(token)
			.then((res) => {
				items = Array.isArray(res) ? res : [];
			})
			.catch(() => {
				items = [];
			});
	});

	function addBanner() {
		items = [
			...items,
			{
				id: `banner-${Date.now()}`,
				type: 'info',
				title: '',
				content: '',
				dismissible: true,
				timestamp: Math.floor(Date.now() / 1000)
			}
		];
	}

	function removeBanner(id: string) {
		items = items.filter((b) => b.id !== id);
	}

	async function save() {
		saving = true;
		try {
			const token = typeof localStorage !== 'undefined' ? (localStorage.getItem('token') ?? '') : '';
			const cleaned = items.filter((b) => b.content.trim().length > 0);
			const saved = await setBannersConfig(token, cleaned);
			items = Array.isArray(saved) ? saved : cleaned;
			bannersStore.set(items);
			toast.success($i18n.t('echo.settings.saved', { defaultValue: 'Paramètres enregistrés.' }));
		} catch {
			toast.error($i18n.t('echo.settings.save_error', { defaultValue: 'Échec de l’enregistrement.' }));
		} finally {
			saving = false;
		}
	}
</script>

<section class="space-y-3 rounded-xl border border-gray-200/80 p-4 text-xs dark:border-gray-800">
	<div class="flex flex-wrap items-center justify-between gap-2">
		<h3 class="text-sm font-semibold text-gray-900 dark:text-gray-100">
			{$i18n.t('echo.admin.banners_title', { defaultValue: 'Bannières' })}
		</h3>
		<div class="flex items-center gap-2">
			<button
				type="button"
				onclick={addBanner}
				class="rounded-lg border border-gray-200 px-2.5 py-1 hover:bg-gray-50 dark:border-gray-700 dark:hover:bg-gray-800"
			>
				+ {$i18n.t('echo.admin.banners_add', { defaultValue: 'Ajouter' })}
			</button>
			<button
				type="button"
				disabled={saving}
				onclick={() => void save()}
				class="rounded-lg bg-gray-900 px-3 py-1 font-medium text-white hover:bg-black disabled:opacity-50 dark:bg-gray-100 dark:text-gray-900 dark:hover:bg-white"
			>
				{$i18n.t('echo.settings.save', { defaultValue: 'Enregistrer' })}
			</button>
		</div>
	</div>

	{#if items.length === 0}
		<p class="text-[11px] text-gray-500">
			{$i18n.t('echo.admin.banners_empty', { defaultValue: 'Aucune bannière active.' })}
		</p>
	{:else}
		<div class="space-y-2.5">
			{#each items as banner, idx (banner.id)}
				<div class="grid gap-2 rounded-lg border border-gray-200/70 p-3 sm:grid-cols-12 dark:border-gray-800">
					<select
						id={`admin-banner-type-${idx}`}
						name={`bannerType-${idx}`}
						bind:value={banner.type}
						class="rounded-lg border border-gray-200 bg-white px-2 py-1.5 sm:col-span-2 dark:border-gray-700 dark:bg-gray-800"
					>
						<option value="info">Info</option>
						<option value="warning">Warning</option>
						<option value="error">Error</option>
						<option value="success">Success</option>
					</select>
					<input
						id={`admin-banner-title-${idx}`}
						name={`bannerTitle-${idx}`}
						type="text"
						bind:value={banner.title}
						placeholder={$i18n.t('echo.admin.banner_title_placeholder', { defaultValue: 'Titre' })}
						class="rounded-lg border border-gray-200 bg-white px-2.5 py-1.5 sm:col-span-3 dark:border-gray-700 dark:bg-gray-800"
					/>
					<input
						id={`admin-banner-content-${idx}`}
						name={`bannerContent-${idx}`}
						type="text"
						bind:value={banner.content}
						placeholder={$i18n.t('echo.admin.banner_content_placeholder', { defaultValue: 'Message' })}
						class="rounded-lg border border-gray-200 bg-white px-2.5 py-1.5 sm:col-span-5 dark:border-gray-700 dark:bg-gray-800"
					/>
					<label for={`admin-banner-dismiss-${idx}`} class="flex items-center gap-1 sm:col-span-1">
						<input
							id={`admin-banner-dismiss-${idx}`}
							name={`bannerDismissible-${idx}`}
							type="checkbox"
							bind:checked={banner.dismissible}
							class="size-3.5 accent-gray-900 dark:accent-white"
						/>
						<span class="text-[10px]">×</span>
					</label>
					<button
						type="button"
						aria-label={$i18n.t('echo.admin.banners_remove', { defaultValue: 'Supprimer' })}
						onclick={() => removeBanner(banner.id)}
						class="rounded-lg border border-red-200 px-2 py-1 text-red-600 hover:bg-red-50 sm:col-span-1 dark:border-red-900/50 dark:text-red-400 dark:hover:bg-red-950/30"
					>
						×
					</button>
				</div>
			{/each}
		</div>
	{/if}
</section>
