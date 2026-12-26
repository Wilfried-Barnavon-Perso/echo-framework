<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 6.68.22.1 -->
<script lang="ts">
	export let className = '';
</script>

<div
	role="menu"
	class="rounded-2xl border border-gray-200/80 bg-white p-1.5 text-gray-900 shadow-xl dark:border-gray-800 dark:bg-gray-950 dark:text-gray-100 {className}"
>
	<slot />
</div>
