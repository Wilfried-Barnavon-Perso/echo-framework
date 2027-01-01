<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import DOMPurify from 'dompurify';

	let {
		html = '',
		inline = false
	}: {
		html?: string;
		inline?: boolean;
	} = $props();

	const sanitized = $derived.by(() => {
		if (!html) return '';
		return typeof window !== 'undefined'
			? DOMPurify.sanitize(html, {
					FORBID_TAGS: ['script', 'style', 'iframe', 'object', 'embed'],
					FORBID_ATTR: ['onerror', 'onload', 'onclick', 'onmouseover']
				})
			: '';
	});
</script>

{#if sanitized}
	{#if inline}
		<span>{@html sanitized}</span>
	{:else}
		<div>{@html sanitized}</div>
	{/if}
{/if}
