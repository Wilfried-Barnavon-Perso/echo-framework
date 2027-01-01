<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import EchoMarkdown from '$lib/components/chat/Messages/Markdown/EchoMarkdown.svelte';
	import EchoCodeBlock from '$lib/components/chat/Messages/CodeBlock/EchoCodeBlock.svelte';

	interface NotebookCell {
		cell_type: 'markdown' | 'code' | 'raw' | string;
		source: string[] | string;
		execution_count?: number | null;
		outputs?: Array<{
			text?: string[] | string;
			data?: Record<string, string[] | string>;
			ename?: string;
			evalue?: string;
		}>;
	}

	let {
		content = ''
	}: {
		content?: string;
	} = $props();

	function joinLines(value?: string[] | string): string {
		if (!value) return '';
		return Array.isArray(value) ? value.join('') : String(value);
	}

	const notebook = $derived.by(() => {
		try {
			const parsed = JSON.parse(content) as {
				cells?: NotebookCell[];
				metadata?: { kernelspec?: { language?: string } };
			};
			return parsed && Array.isArray(parsed.cells) ? parsed : null;
		} catch {
			return null;
		}
	});
</script>

{#if !notebook}
	<pre class="overflow-x-auto rounded-lg border border-gray-200 bg-gray-50 p-3 font-mono text-xs dark:border-gray-800 dark:bg-gray-900">{content}</pre>
{:else}
	{@const defaultLang = notebook.metadata?.kernelspec?.language || 'python'}
	<div class="space-y-3">
		{#each notebook.cells ?? [] as cell, idx (idx)}
			{@const src = joinLines(cell.source)}
			{#if cell.cell_type === 'markdown'}
				<div class="rounded-lg border border-gray-200 bg-white px-3 py-2 text-sm dark:border-gray-800 dark:bg-gray-950">
					<EchoMarkdown id={`nb-md-${idx}`} content={src} done={true} allowHtml={false} />
				</div>
			{:else if cell.cell_type === 'code'}
				<div class="space-y-1">
					<div class="text-[10px] font-mono text-gray-400">
						In [{cell.execution_count ?? ' '}]:
					</div>
					<EchoCodeBlock id={`nb-code-${idx}`} lang={defaultLang} code={src} />
					{#if Array.isArray(cell.outputs) && cell.outputs.length > 0}
						<div class="space-y-1 rounded border border-gray-200 bg-gray-50 p-2 font-mono text-[11px] dark:border-gray-800 dark:bg-gray-900">
							{#each cell.outputs as out, oIdx (oIdx)}
								{#if out.text}
									<pre class="whitespace-pre-wrap text-gray-800 dark:text-gray-200">{joinLines(out.text)}</pre>
								{:else if out.data?.['text/plain']}
									<pre class="whitespace-pre-wrap text-gray-700 dark:text-gray-300">{joinLines(out.data['text/plain'])}</pre>
								{:else if out.ename || out.evalue}
									<pre class="whitespace-pre-wrap text-red-600 dark:text-red-400">{out.ename}: {out.evalue}</pre>
								{/if}
							{/each}
						</div>
					{/if}
				</div>
			{:else}
				<pre class="overflow-x-auto rounded border border-gray-200 bg-gray-50 p-2 font-mono text-xs dark:border-gray-800 dark:bg-gray-900">{src}</pre>
			{/if}
		{/each}
	</div>
{/if}
