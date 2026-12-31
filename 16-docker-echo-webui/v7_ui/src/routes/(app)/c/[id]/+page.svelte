<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { page } from '$app/stores';
	import { chatId } from '$lib/stores';

	$effect(() => {
		chatId.set($page.params.id ?? '');
	});
</script>

<main class="flex min-h-[60dvh] items-center justify-center p-6 text-xs font-mono text-gray-500">
	{$page.params.id}
</main>
