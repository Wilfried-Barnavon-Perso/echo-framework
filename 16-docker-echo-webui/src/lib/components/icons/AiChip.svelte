<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	let {
		className = 'w-4 h-4',
		strokeWidth = '1.5'
	}: {
		className?: string;
		strokeWidth?: string | number;
	} = $props();
</script>

<svg
	xmlns="http://www.w3.org/2000/svg"
	fill="none"
	viewBox="0 0 24 24"
	stroke-width={strokeWidth}
	stroke="currentColor"
	aria-hidden="true"
	class={className}
>
	<rect x="5.5" y="5.5" width="13" height="13" rx="2.5" />
	<path
		stroke-linecap="round"
		d="M9.5 2.5V5.5M14.5 2.5V5.5M9.5 18.5V21.5M14.5 18.5V21.5M2.5 9.5H5.5M2.5 14.5H5.5M18.5 9.5H21.5M18.5 14.5H21.5"
	/>
	<path
		stroke-linejoin="round"
		d="M12 8.2C12.35 10.1 13.9 11.65 15.8 12C13.9 12.35 12.35 13.9 12 15.8C11.65 13.9 10.1 12.35 8.2 12C10.1 11.65 11.65 10.1 12 8.2Z"
	/>
</svg>
