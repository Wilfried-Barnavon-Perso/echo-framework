<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import i18n from '$lib/i18n';
	import type { StatusEntry } from '$lib/utils/toolCallParser';

	let {
		status = null,
		done = false,
		clamp = true
	}: {
		status?: StatusEntry | null;
		done?: boolean;
		clamp?: boolean;
	} = $props();

	let isShimmer = $derived((done || status?.done === true) === false);
	let label = $derived.by(() => {
		if (!status) return '';
		const desc = typeof status.description === 'string' ? status.description : '';
		if (status.action === 'knowledge_search' && status.query) {
			return $i18n.t('echo.status.searching_knowledge', {
				query: String(status.query),
				defaultValue: `Searching knowledge for "${status.query}"`
			});
		}
		if (status.action === 'sources_retrieved' && typeof status.count === 'number') {
			return $i18n.t('echo.status.sources_retrieved', {
				count: status.count,
				defaultValue: `${status.count} sources retrieved`
			});
		}
		if (desc.includes('{{count}}')) {
			const count = Array.isArray(status.urls)
				? status.urls.length
				: Array.isArray(status.items)
					? status.items.length
					: Number(status.count ?? 0);
			return $i18n.t(desc, { count });
		}
		if (desc.includes('{{searchQuery}}')) {
			return $i18n.t(desc, { searchQuery: String(status.query ?? '') });
		}
		return desc ? $i18n.t(desc, { defaultValue: desc }) : '';
	});
</script>

{#if status && status.hidden !== true}
	<div class="status-description flex w-full items-center gap-2 py-0.5 text-left">
		<div class="flex min-w-0 flex-1 flex-col justify-center -space-y-0.5">
			<div
				class="text-[0.90625rem] text-wrap {status.kind === 'error'
					? 'text-amber-600 dark:text-amber-400'
					: 'text-gray-500 dark:text-gray-400'} {isShimmer ? 'animate-pulse' : ''}"
				class:line-clamp-1={clamp}
			>
				{label}
			</div>
			{#if Array.isArray(status.queries) && status.queries.length > 0}
				<div class="mt-1.5 flex flex-wrap gap-1">
					{#each status.queries as query (query)}
						<span
							class="rounded-lg bg-gray-50 px-2 py-0.5 text-xs text-gray-600 dark:bg-gray-850 dark:text-gray-300"
						>
							{query}
						</span>
					{/each}
				</div>
			{/if}
		</div>
	</div>
{/if}
