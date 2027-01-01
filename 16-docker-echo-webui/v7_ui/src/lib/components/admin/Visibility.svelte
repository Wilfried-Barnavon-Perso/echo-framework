<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { getContext } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as I18nInstance } from 'i18next';
	import { toast } from 'svelte-sonner';
	import { config } from '$lib/stores';
	import { setInterfaceVisibility } from '$lib/apis/admin';
	import {
		CONTROL_GROUPS,
		CONTROL_LABELS,
		type ControlId,
		type Visibility
	} from '$lib/utils/ui-visibility';

	const i18n = getContext<Writable<I18nInstance>>('i18n');

	let visibility = $state<Visibility>({});
	let saving = $state(false);

	$effect(() => {
		const saved = $config?.ui?.visibility ?? {};
		const next: Visibility = {};
		for (const id of Object.keys(CONTROL_LABELS) as ControlId[]) {
			next[id] = saved[id] !== false;
		}
		visibility = next;
	});

	async function save() {
		saving = true;
		try {
			const token = typeof localStorage !== 'undefined' ? (localStorage.getItem('token') ?? '') : '';
			const res = await setInterfaceVisibility(token, visibility);
			config.update((prev) =>
				prev ? { ...prev, ui: { ...(prev.ui ?? {}), visibility: res.visibility } } : prev
			);
			toast.success($i18n.t('echo.settings.saved', { defaultValue: 'Paramètres enregistrés.' }));
		} catch {
			toast.error($i18n.t('echo.settings.save_error', { defaultValue: 'Échec de l’enregistrement.' }));
		} finally {
			saving = false;
		}
	}
</script>

<section class="space-y-4 rounded-xl border border-gray-200/80 p-4 text-xs dark:border-gray-800">
	<div class="flex items-center justify-between gap-2">
		<h3 class="text-sm font-semibold text-gray-900 dark:text-gray-100">
			{$i18n.t('echo.admin.visibility_title', { defaultValue: 'Visibilité des contrôles' })}
		</h3>
		<button
			type="button"
			disabled={saving}
			onclick={() => void save()}
			class="rounded-lg bg-gray-900 px-3 py-1 text-xs font-medium text-white hover:bg-black disabled:opacity-50 dark:bg-gray-100 dark:text-gray-900 dark:hover:bg-white"
		>
			{$i18n.t('echo.settings.save', { defaultValue: 'Enregistrer' })}
		</button>
	</div>

	<div class="grid gap-4 md:grid-cols-3">
		{#each CONTROL_GROUPS as [prefix, groupLabel] (prefix)}
			{@const keys = (Object.keys(CONTROL_LABELS) as ControlId[]).filter((id) => id.startsWith(prefix))}
			<div class="space-y-2 rounded-lg border border-gray-200/60 p-3 dark:border-gray-800">
				<h4 class="font-semibold text-gray-700 dark:text-gray-200">{groupLabel}</h4>
				{#each keys as id (id)}
					{@const inputId = `admin-vis-${id.replace(/\./g, '-')}`}
					{@const rawLabel = CONTROL_LABELS[id]}
					<label for={inputId} class="flex cursor-pointer items-center justify-between gap-2">
						<span class="truncate">
							{rawLabel.startsWith('echo.') ? $i18n.t(rawLabel, { defaultValue: id }) : rawLabel}
						</span>
						<input
							id={inputId}
							name={id}
							type="checkbox"
							checked={visibility[id] !== false}
							onchange={(e) => {
								visibility = {
									...visibility,
									[id]: (e.currentTarget as HTMLInputElement).checked
								};
							}}
							class="size-4 shrink-0 accent-gray-900 dark:accent-white"
						/>
					</label>
				{/each}
			</div>
		{/each}
	</div>
</section>
