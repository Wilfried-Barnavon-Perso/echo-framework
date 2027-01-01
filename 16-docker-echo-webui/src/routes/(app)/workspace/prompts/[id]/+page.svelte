<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { page } from '$app/stores';
	import PromptEditor from '$lib/components/workspace/PromptEditor.svelte';

	const promptId = $derived($page.params.id ?? null);
</script>

{#key promptId}
	<PromptEditor {promptId} />
{/key}
