<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 6.68.22.1 -->
<script lang="ts">
	import { WEBUI_BASE_URL } from '$lib/constants';

	export let src: string | undefined = undefined;
	export let alt = '';
	export let className = 'size-6 rounded-full';

	const fallbackSrc = `${WEBUI_BASE_URL}/static/user.png`;

	$: resolvedSrc = src && src.trim().length > 0 ? src : fallbackSrc;

	function handleError(event: Event): void {
		const img = event.currentTarget as HTMLImageElement | null;
		if (img && img.getAttribute('src') !== fallbackSrc) {
			img.setAttribute('src', fallbackSrc);
		}
	}
</script>

<img
	src={resolvedSrc}
	{alt}
	draggable="false"
	class="object-cover {className}"
	on:error={handleError}
/>
