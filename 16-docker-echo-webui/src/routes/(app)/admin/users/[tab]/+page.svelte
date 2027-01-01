<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { goto } from '$app/navigation';
	import { page } from '$app/stores';
	import Users from '$lib/components/admin/Users.svelte';

	const tab = $derived($page.params.tab ?? 'overview');

	$effect(() => {
		if (tab === 'groups') {
			void goto('/admin/users/overview', { replaceState: true });
		}
	});
</script>

{#if tab !== 'groups'}
	<Users />
{/if}
