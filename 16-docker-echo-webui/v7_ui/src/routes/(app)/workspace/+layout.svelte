<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import type { Snippet } from 'svelte';
	import WorkspaceLayout from '$lib/components/workspace/WorkspaceLayout.svelte';

	let { children }: { children: Snippet } = $props();
</script>

<WorkspaceLayout>
	{@render children()}
</WorkspaceLayout>
