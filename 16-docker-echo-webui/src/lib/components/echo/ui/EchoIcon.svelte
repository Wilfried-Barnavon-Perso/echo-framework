<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 6.68.22.1 -->
<script lang="ts" context="module">
	export type EchoIconName =
		| 'copy'
		| 'speaker'
		| 'refresh'
		| 'terminal'
		| 'chevron-right'
		| 'settings'
		| 'x-mark'
		| 'download'
		| 'clipboard'
		| 'edit-pencil'
		| 'map'
		| 'trash'
		| 'hashtag';
</script>

<script lang="ts">
	export let name: EchoIconName;
	export let size: number | undefined = undefined;
	export let strokeWidth: string | number = 1.75;
	export let className = '';

	$: extraClass = typeof $$restProps.class === 'string' ? $$restProps.class : '';
	$: mergedClass = [className, extraClass].filter(Boolean).join(' ') || (size === undefined ? 'size-4' : '');
</script>

<svg
	xmlns="http://www.w3.org/2000/svg"
	viewBox="0 0 24 24"
	fill="none"
	stroke="currentColor"
	stroke-width={strokeWidth}
	stroke-linecap="round"
	stroke-linejoin="round"
	width={size}
	height={size}
	class={mergedClass || undefined}
	aria-hidden="true"
>
	{#if name === 'copy'}
		<rect x="9" y="9" width="11" height="11" rx="2" />
		<path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1" />
	{:else if name === 'speaker'}
		<path d="M11 5L6 9H3v6h3l5 4V5z" />
		<path d="M15.5 8.5a5 5 0 0 1 0 7" />
		<path d="M18.5 5.5a9 9 0 0 1 0 13" />
	{:else if name === 'refresh'}
		<path d="M20 11a8 8 0 1 0-2.3 5.7" />
		<path d="M20 4v7h-7" />
	{:else if name === 'terminal'}
		<rect x="3" y="4" width="18" height="16" rx="2" />
		<path d="M7 9l3.5 3L7 15" />
		<path d="M13 15h4" />
	{:else if name === 'chevron-right'}
		<path d="M9 6l6 6-6 6" />
	{:else if name === 'settings'}
		<circle cx="12" cy="12" r="3" />
		<path
			d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 1 1-4 0v-.09a1.65 1.65 0 0 0-1-1.51 1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 1 1 0-4h.09a1.65 1.65 0 0 0 1.51-1 1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33h.01a1.65 1.65 0 0 0 1-1.51V3a2 2 0 1 1 4 0v.09a1.65 1.65 0 0 0 1 1.51h.01a1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82v.01a1.65 1.65 0 0 0 1.51 1H21a2 2 0 1 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z"
		/>
	{:else if name === 'x-mark'}
		<path d="M6 6l12 12" />
		<path d="M18 6L6 18" />
	{:else if name === 'download'}
		<path d="M12 4v11" />
		<path d="M7.5 10.5L12 15l4.5-4.5" />
		<path d="M4 19h16" />
	{:else if name === 'clipboard'}
		<rect x="6" y="4" width="12" height="16" rx="2" />
		<rect x="9" y="2.5" width="6" height="3.5" rx="1" />
		<path d="M9 11h6" />
		<path d="M9 15h4" />
	{:else if name === 'edit-pencil'}
		<path d="M4 20h4l10.5-10.5a2.1 2.1 0 0 0-3-3L5 17v3z" />
		<path d="M13.5 6.5l4 4" />
	{:else if name === 'map'}
		<path d="M3 6l6-2 6 2 6-2v14l-6 2-6-2-6 2V6z" />
		<path d="M9 4v14" />
		<path d="M15 6v14" />
	{:else if name === 'trash'}
		<path d="M4 7h16" />
		<path d="M9 7V4h6v3" />
		<path d="M6 7l1 13a2 2 0 0 0 2 1.8h6a2 2 0 0 0 2-1.8L18 7" />
		<path d="M10 11v6" />
		<path d="M14 11v6" />
	{:else if name === 'hashtag'}
		<path d="M5 9h14" />
		<path d="M5 15h14" />
		<path d="M10 4L8 20" />
		<path d="M16 4l-2 16" />
	{/if}
</svg>
