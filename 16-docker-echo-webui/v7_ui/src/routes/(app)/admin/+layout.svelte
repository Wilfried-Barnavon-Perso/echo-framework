<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import type { Snippet } from 'svelte';
	import { goto } from '$app/navigation';
	import { user } from '$lib/stores';
	import AdminLayout from '$lib/components/admin/AdminLayout.svelte';

	let { children }: { children?: Snippet } = $props();

	$effect(() => {
		if ($user !== undefined && $user?.role !== 'admin') {
			void goto('/', { replaceState: true });
		}
	});
</script>

{#if $user?.role === 'admin'}
	<AdminLayout>
		{@render children?.()}
	</AdminLayout>
{/if}
