<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { parseUnifiedDiff } from '$lib/utils/diff';
	import Badge from '$lib/components/common/Badge.svelte';

	let {
		diff = '',
		title = ''
	}: {
		diff?: string;
		title?: string;
	} = $props();

	const files = $derived(parseUnifiedDiff(diff));
</script>

<div class="my-2 overflow-hidden rounded-lg border border-gray-200 bg-white font-mono text-xs dark:border-gray-800 dark:bg-gray-950">
	{#if files.length === 0}
		<pre class="overflow-x-auto p-3 text-gray-600 dark:text-gray-300">{diff}</pre>
	{:else}
		{#each files as file, fileIdx (`${file.newPath}-${fileIdx}`)}
			<div class="border-b border-gray-200 last:border-b-0 dark:border-gray-800">
				<div class="flex items-center justify-between gap-2 bg-gray-50 px-3 py-1.5 dark:bg-gray-900">
					<span class="truncate font-semibold text-gray-800 dark:text-gray-100">
						{title || file.newPath || file.oldPath || 'diff'}
					</span>
					<div class="flex shrink-0 items-center gap-1.5">
						<Badge tone="success">+{file.additions}</Badge>
						<Badge tone="danger">−{file.deletions}</Badge>
					</div>
				</div>
				<div class="overflow-x-auto">
					{#each file.hunks as hunk, hunkIdx (`${hunk.header}-${hunkIdx}`)}
						<div class="bg-sky-50 px-3 py-0.5 text-[11px] text-sky-700 dark:bg-sky-950/40 dark:text-sky-300">
							{hunk.header}
						</div>
						<table class="w-full border-collapse">
							<tbody>
								{#each hunk.lines as line, lineIdx (`${hunkIdx}-${lineIdx}`)}
									<tr
										class={line.kind === 'add'
											? 'bg-emerald-50/70 dark:bg-emerald-950/30'
											: line.kind === 'delete'
												? 'bg-red-50/70 dark:bg-red-950/30'
												: ''}
									>
										<td class="w-10 select-none px-2 py-0 text-right text-[10px] text-gray-400">
											{line.oldLine ?? ''}
										</td>
										<td class="w-10 select-none px-2 py-0 text-right text-[10px] text-gray-400">
											{line.newLine ?? ''}
										</td>
										<td class="w-5 select-none px-1 py-0 text-center font-bold {line.kind === 'add' ? 'text-emerald-600 dark:text-emerald-400' : line.kind === 'delete' ? 'text-red-600 dark:text-red-400' : 'text-gray-400'}">
											{line.kind === 'add' ? '+' : line.kind === 'delete' ? '−' : ' '}
										</td>
										<td class="whitespace-pre px-2 py-0 text-gray-800 dark:text-gray-100">{line.content}</td>
									</tr>
								{/each}
							</tbody>
						</table>
					{/each}
				</div>
			</div>
		{/each}
	{/if}
</div>
