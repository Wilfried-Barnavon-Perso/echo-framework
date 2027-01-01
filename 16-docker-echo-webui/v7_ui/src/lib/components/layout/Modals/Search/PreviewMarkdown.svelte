<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { marked } from 'marked';
	import DOMPurify from 'dompurify';

	let {
		content = ''
	}: {
		content?: string;
	} = $props();

	const sanitizedHtml = $derived.by(() => {
		if (!content) return '';
		const rendered = marked.parse(content, { async: false });
		const raw = typeof rendered === 'string' ? rendered : '';
		return typeof window !== 'undefined' ? DOMPurify.sanitize(raw) : raw;
	});
</script>

<div class="markdown-prose text-xs text-gray-700 dark:text-gray-300">
	{@html sanitizedHtml}
</div>
