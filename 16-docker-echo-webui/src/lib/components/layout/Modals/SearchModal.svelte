<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { getContext } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as I18nInstance } from 'i18next';
	import { goto } from '$app/navigation';
	import { searchWorkspace, type SearchWorkspaceItem } from '$lib/apis/search';
	import { tags } from '$lib/stores';
	import { folders } from '$lib/stores/folders';
	import {
		getSearchSuggestions,
		parseSearchQuery
	} from '$lib/utils/searchSuggestions';
	import Icon from '$lib/components/icons/Icon.svelte';
	import HighlightedText from './Search/HighlightedText.svelte';
	import PreviewMarkdown from './Search/PreviewMarkdown.svelte';

	const i18n = getContext<Writable<I18nInstance>>('i18n');

	let {
		show = $bindable(false)
	}: {
		show?: boolean;
	} = $props();

	let query = $state('');
	let loading = $state(false);
	let results = $state<SearchWorkspaceItem[]>([]);
	let activeItem = $state<SearchWorkspaceItem | null>(null);
	let timer: ReturnType<typeof setTimeout> | null = null;

	const getToken = () =>
		typeof localStorage !== 'undefined' ? (localStorage.getItem('token') ?? '') : '';

	const parsed = $derived(parseSearchQuery(query));
	const suggestions = $derived(
		getSearchSuggestions(query, {
			tags: $tags.map((t) => t.name),
			folders: $folders.map((f) => f.name)
		})
	);

	const runSearch = async (value: string) => {
		loading = true;
		try {
			const res = await searchWorkspace(getToken(), value, { page: 1, pageSize: 24 });
			const list = Array.isArray(res.items)
				? res.items
				: Array.isArray(res.chats)
					? res.chats
					: [];
			results = list;
			activeItem = list[0] ?? null;
		} catch {
			results = [];
			activeItem = null;
		} finally {
			loading = false;
		}
	};

	const scheduleSearch = () => {
		if (timer) clearTimeout(timer);
		timer = setTimeout(() => void runSearch(query), 180);
	};

	const applySuggestion = (token: string) => {
		const parts = query.split(/\s+/);
		parts[parts.length - 1] = token;
		query = `${parts.join(' ')} `;
		scheduleSearch();
	};

	const openItem = async (item: SearchWorkspaceItem) => {
		show = false;
		await goto(`/c/${encodeURIComponent(item.id)}`);
	};

	$effect(() => {
		if (show) {
			void runSearch(query);
		}
	});
</script>

<svelte:window
	onkeydown={(e) => {
		if (show && e.key === 'Escape') {
			e.preventDefault();
			show = false;
		}
	}}
/>

{#if show}
	<div class="fixed inset-0 z-[160] flex items-start justify-center bg-black/50 p-4 pt-16">
		<div
			role="dialog"
			aria-modal="true"
			class="flex max-h-[80dvh] w-full max-w-3xl flex-col overflow-hidden rounded-2xl border border-gray-200 bg-white shadow-2xl dark:border-gray-800 dark:bg-gray-900"
		>
			<div class="flex items-center gap-2 border-b border-gray-200 px-3 py-2.5 dark:border-gray-800">
				<Icon name="search" className="size-4 text-gray-400" />
				<input
		id="echo-lib-components-layout-modals-searchmodal-1"
		name="echo-lib-components-layout-modals-searchmodal-1"
					type="search"
					bind:value={query}
					oninput={scheduleSearch}
					placeholder={$i18n.t('echo.shell.search.placeholder')}
					class="min-w-0 flex-1 bg-transparent text-sm text-gray-900 outline-none dark:text-gray-100"
				/>
				<button
					type="button"
					aria-label={$i18n.t('echo.shell.common.dismiss')}
					onclick={() => (show = false)}
					class="rounded-lg p-1 text-gray-500 hover:bg-gray-100 dark:hover:bg-gray-800"
				>
					<Icon name="x" className="size-4" />
				</button>
			</div>

			{#if suggestions.length > 0}
				<div class="flex flex-wrap gap-1 border-b border-gray-100 px-3 py-1.5 dark:border-gray-800/80">
					{#each suggestions.slice(0, 8) as s (s.token)}
						<button
							type="button"
							onclick={() => applySuggestion(s.token)}
							class="rounded-md bg-gray-100 px-2 py-0.5 font-mono text-[0.7rem] text-gray-700 hover:bg-gray-200 dark:bg-gray-800 dark:text-gray-300 dark:hover:bg-gray-700"
						>
							{s.label}
						</button>
					{/each}
				</div>
			{/if}

			<div class="grid min-h-0 flex-1 grid-cols-1 divide-y divide-gray-200 md:grid-cols-2 md:divide-x md:divide-y-0 dark:divide-gray-800">
				<div class="overflow-y-auto p-2">
					{#if loading}
						<p class="py-6 text-center text-xs text-gray-500">
							{$i18n.t('echo.shell.common.loading')}
						</p>
					{:else if results.length === 0}
						<p class="py-6 text-center text-xs text-gray-500">
							{$i18n.t('echo.shell.search.empty')}
						</p>
					{:else}
						<ul class="flex flex-col gap-1">
							{#each results as item (item.id)}
								<li>
									<button
										type="button"
										onmouseenter={() => (activeItem = item)}
										onclick={() => void openItem(item)}
										class="flex w-full flex-col gap-0.5 rounded-lg px-2.5 py-2 text-left text-xs transition {activeItem?.id === item.id
											? 'bg-gray-100 dark:bg-gray-800'
											: 'hover:bg-gray-50 dark:hover:bg-gray-800/50'}"
									>
										<span class="truncate font-semibold text-gray-900 dark:text-gray-100">
											<HighlightedText text={item.title || item.id} query={parsed.text} />
										</span>
										{#if item.snippet}
											<span class="line-clamp-2 text-[0.7rem] text-gray-500">
												<HighlightedText text={item.snippet} query={parsed.text} />
											</span>
										{/if}
									</button>
								</li>
							{/each}
						</ul>
					{/if}
				</div>

				<div class="hidden overflow-y-auto p-3 md:block">
					{#if activeItem}
						<h3 class="mb-2 text-xs font-semibold text-gray-900 dark:text-gray-100">
							{activeItem.title || activeItem.id}
						</h3>
						<PreviewMarkdown content={activeItem.snippet ?? ''} />
					{/if}
				</div>
			</div>
		</div>
	</div>
{/if}
