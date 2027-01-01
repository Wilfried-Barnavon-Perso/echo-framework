<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { goto } from '$app/navigation';
	import { page } from '$app/stores';
	import FunctionEditor from '$lib/components/admin/FunctionEditor.svelte';

	const id = $derived($page.url.searchParams.get('id') ?? '');

	$effect(() => {
		if (!id) {
			void goto('/admin/functions', { replaceState: true });
		}
	});
</script>

{#if id}
	<FunctionEditor {id} />
{/if}
