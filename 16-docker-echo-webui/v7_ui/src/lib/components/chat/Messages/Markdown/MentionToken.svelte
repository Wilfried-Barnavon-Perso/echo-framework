<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import type { MentionToken } from '$lib/utils/marked';

	let {
		token
	}: {
		token: MentionToken;
	} = $props();

	const toneClass = $derived(
		token.kind === 'M'
			? 'bg-indigo-100 text-indigo-700 dark:bg-indigo-900/40 dark:text-indigo-300'
			: token.kind === 'C'
				? 'bg-emerald-100 text-emerald-700 dark:bg-emerald-900/40 dark:text-emerald-300'
				: token.kind === 'CMD'
					? 'bg-amber-100 text-amber-800 dark:bg-amber-900/40 dark:text-amber-300'
					: 'bg-sky-100 text-sky-700 dark:bg-sky-900/40 dark:text-sky-300'
	);
</script>

<span
	class="inline-flex items-center rounded px-1.5 py-0.5 text-[11px] font-medium {toneClass}"
	data-mention-kind={token.kind}
	data-mention-id={token.id}
>
	{token.triggerChar}{token.label}
</span>
