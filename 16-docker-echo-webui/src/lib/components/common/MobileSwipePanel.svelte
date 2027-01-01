<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import type { Snippet } from 'svelte';

	let {
		open = $bindable(false),
		side = 'left',
		threshold = 64,
		onClose,
		children
	}: {
		open?: boolean;
		side?: 'left' | 'right';
		threshold?: number;
		onClose?: () => void;
		children?: Snippet;
	} = $props();

	let startX: number | null = $state(null);
	let deltaX = $state(0);

	const onTouchStart = (e: TouchEvent) => {
		startX = e.touches[0]?.clientX ?? null;
		deltaX = 0;
	};

	const onTouchMove = (e: TouchEvent) => {
		if (startX === null) return;
		const currentX = e.touches[0]?.clientX ?? startX;
		const diff = currentX - startX;
		deltaX = side === 'left' ? Math.min(0, diff) : Math.max(0, diff);
	};

	const onTouchEnd = () => {
		if (Math.abs(deltaX) >= threshold) {
			open = false;
			onClose?.();
		}
		startX = null;
		deltaX = 0;
	};
</script>

{#if open}
	<div
		role="region"
		ontouchstart={onTouchStart}
		ontouchmove={onTouchMove}
		ontouchend={onTouchEnd}
		style={`transform: translateX(${deltaX}px);`}
		class="transition-transform {startX !== null ? 'duration-0' : 'duration-150'}"
	>
		{@render children?.()}
	</div>
{/if}
