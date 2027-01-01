<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import shortCodesRaw from '$lib/emoji-shortcodes.json';

	const SHORTCODES = shortCodesRaw as Record<string, string | string[]>;

	let {
		shortCode = '',
		className = 'size-4'
	}: {
		shortCode?: string;
		className?: string;
	} = $props();

	const matchesShortcode = (entry: string | string[], target: string): boolean =>
		Array.isArray(entry) ? entry.includes(target) : entry === target;

	const hexToEmoji = (input: string): string => {
		const trimmed = input.trim();
		if (!trimmed) return '';
		const byCode = Object.entries(SHORTCODES).find(([, name]) => matchesShortcode(name, trimmed));
		const hex = byCode ? byCode[0] : trimmed;
		if (!/^[0-9a-fA-F-]+$/.test(hex)) {
			return trimmed;
		}
		try {
			return String.fromCodePoint(...hex.split('-').map((p) => Number.parseInt(p, 16)));
		} catch {
			return trimmed;
		}
	};

	const rendered = $derived(hexToEmoji(shortCode));
</script>

<span class="inline-flex items-center justify-center leading-none {className}" aria-hidden="true">
	{rendered}
</span>
