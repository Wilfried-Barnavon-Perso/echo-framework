<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { getContext } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as I18nInstance } from 'i18next';
	import { getChangelog } from '$lib/apis';
	import { WEBUI_VERSION } from '$lib/constants';
	import Icon from '$lib/components/icons/Icon.svelte';
	import BuildVersion from './BuildVersion.svelte';

	const i18n = getContext<Writable<I18nInstance>>('i18n');

	let {
		show = $bindable(false)
	}: {
		show?: boolean;
	} = $props();

	let loading = $state(false);
	let entries = $state<Array<{ version: string; date?: string; sections: Record<string, string[]> }>>([]);

	function normalizeChangelog(raw: Record<string, unknown>) {
		return Object.entries(raw)
			.slice(0, 12)
			.map(([version, value]) => {
				const obj = value && typeof value === 'object' ? (value as Record<string, unknown>) : {};
				const date = typeof obj.date === 'string' ? obj.date : undefined;
				const sections: Record<string, string[]> = {};
				for (const [k, v] of Object.entries(obj)) {
					if (k === 'date') continue;
					if (Array.isArray(v)) {
						sections[k] = v.map((item) =>
							typeof item === 'string'
								? item
								: item && typeof item === 'object' && 'raw' in item
									? String((item as Record<string, unknown>).raw ?? '')
									: JSON.stringify(item)
						);
					}
				}
				return { version, date, sections };
			});
	}

	async function load() {
		loading = true;
		try {
			const data = await getChangelog();
			entries = normalizeChangelog(data ?? {});
		} catch {
			entries = [];
		} finally {
			loading = false;
		}
	}

	$effect(() => {
		if (show) void load();
	});
</script>

{#if show}
	<div class="fixed inset-0 z-[165] flex items-center justify-center bg-black/55 p-4">
		<div
			role="dialog"
			aria-modal="true"
			aria-labelledby="echo-changelog-title"
			class="flex max-h-[82dvh] w-full max-w-2xl flex-col rounded-2xl border border-gray-200 bg-white shadow-xl dark:border-gray-800 dark:bg-gray-900"
		>
			<div class="flex items-center justify-between border-b border-gray-200 px-5 py-3.5 dark:border-gray-800">
				<div class="flex items-center gap-2.5">
					<h2 id="echo-changelog-title" class="text-sm font-semibold text-gray-900 dark:text-gray-100">
						{$i18n.t('echo.changelog.title', { defaultValue: 'Notes de version ECHO' })}
					</h2>
					<BuildVersion compact />
				</div>
				<button
					type="button"
					aria-label={$i18n.t('echo.shell.common.dismiss', { defaultValue: 'Fermer' })}
					onclick={() => (show = false)}
					class="rounded-lg p-1 text-gray-500 hover:bg-gray-100 dark:hover:bg-gray-800"
				>
					<Icon name="x" className="size-4" />
				</button>
			</div>

			<div class="min-h-0 flex-1 overflow-y-auto px-5 py-4 text-xs text-gray-700 dark:text-gray-300">
				{#if loading}
					<p class="py-8 text-center text-gray-500">
						{$i18n.t('echo.shell.common.loading', { defaultValue: 'Chargement…' })}
					</p>
				{:else if entries.length === 0}
					<p class="py-8 text-center text-gray-500">
						{$i18n.t('echo.changelog.empty', {
							defaultValue: `ECHO Framework v${WEBUI_VERSION} — aucune note détaillée disponible.`
						})}
					</p>
				{:else}
					<div class="space-y-4">
						{#each entries as entry (entry.version)}
							<section class="rounded-xl border border-gray-200/80 p-3.5 dark:border-gray-800">
								<div class="mb-2 flex items-center justify-between">
									<span class="font-mono text-xs font-semibold text-gray-900 dark:text-gray-100">
										{entry.version}
									</span>
									{#if entry.date}
										<span class="text-[11px] text-gray-400">{entry.date}</span>
									{/if}
								</div>
								{#each Object.entries(entry.sections) as [sectionName, items] (sectionName)}
									<div class="mb-2 last:mb-0">
										<div class="mb-1 text-[11px] font-semibold uppercase tracking-wide text-gray-500">
											{sectionName}
										</div>
										<ul class="list-disc space-y-0.5 pl-4">
											{#each items as item, idx (idx)}
												<li>{item}</li>
											{/each}
										</ul>
									</div>
								{/each}
							</section>
						{/each}
					</div>
				{/if}
			</div>
		</div>
	</div>
{/if}
