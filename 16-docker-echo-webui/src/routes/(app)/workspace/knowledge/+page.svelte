<script lang="ts">
	import { goto } from '$app/navigation';
	import { onMount } from 'svelte';

	// [ECHO-V6-HOOK] Redirection vers Skills ECHO (vue Knowledge supprimée)
	onMount(() => {
		goto('/workspace/skills', { replaceState: true });
	});
</script>
