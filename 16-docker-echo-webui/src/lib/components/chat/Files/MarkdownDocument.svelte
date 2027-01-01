<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import EchoMarkdown from '$lib/components/chat/Messages/Markdown/EchoMarkdown.svelte';

	let {
		id = 'doc-md',
		content = '',
		readOnlyTasks = true,
		allowHtml = false
	}: {
		id?: string;
		content?: string;
		readOnlyTasks?: boolean;
		allowHtml?: boolean;
	} = $props();
</script>

<div class="prose prose-sm max-w-none rounded-lg border border-gray-200 bg-white p-4 dark:prose-invert dark:border-gray-800 dark:bg-gray-950">
	<EchoMarkdown {id} {content} done={true} {readOnlyTasks} {allowHtml} />
</div>
