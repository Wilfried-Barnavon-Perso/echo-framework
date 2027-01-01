<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import i18n from '$lib/i18n';
	import Icon from '$lib/components/icons/Icon.svelte';
	import {
		TOOL_PERMISSION_MODES,
		getToolPermissionLabelKey,
		type ToolPermissionMode
	} from '$lib/utils/toolPermissions';
	import type { ToolItem } from '$lib/types';

	let {
		show = $bindable(false),
		tools = [],
		selectedToolIds = $bindable<string[]>([]),
		permissionMode = $bindable<ToolPermissionMode>('auto'),
		onOpenValves,
		onOpenOrchestratorValves
	}: {
		show?: boolean;
		tools?: ToolItem[];
		selectedToolIds?: string[];
		permissionMode?: ToolPermissionMode;
		onOpenValves?: (toolId: string) => void;
		onOpenOrchestratorValves?: () => void;
	} = $props();

	function toggleTool(id: string) {
		selectedToolIds = selectedToolIds.includes(id)
			? selectedToolIds.filter((item) => item !== id)
			: [...selectedToolIds, id];
	}
</script>

<div class="relative">
	<button
		type="button"
		aria-label={$i18n.t('echo.composer.integrations', { defaultValue: 'Tools & settings' })}
		onclick={() => (show = !show)}
		class="flex h-8 items-center gap-1 rounded-full px-2 text-xs text-gray-600 transition hover:bg-gray-100 hover:text-gray-900 dark:text-gray-300 dark:hover:bg-gray-800 dark:hover:text-gray-100"
	>
		<Icon name="settings" className="size-3.5" />
		{#if selectedToolIds.length > 0}
			<span class="rounded-full bg-indigo-500/15 px-1.5 py-0.5 text-[10px] font-semibold text-indigo-600 dark:text-indigo-300">
				{selectedToolIds.length}
			</span>
		{/if}
	</button>

	{#if show}
		<div
			class="absolute bottom-full left-0 z-50 mb-2 w-64 rounded-2xl border border-gray-200 bg-white p-2 shadow-xl dark:border-gray-700 dark:bg-gray-900"
		>
			<div class="mb-2">
				<div class="px-1.5 pb-1 text-[10px] font-semibold uppercase tracking-wide text-gray-400">
					{$i18n.t('echo.composer.tool_permissions', { defaultValue: 'Tool permissions' })}
				</div>
				<div class="grid grid-cols-3 gap-1">
					{#each TOOL_PERMISSION_MODES as mode (mode)}
						<button
							type="button"
							onclick={() => (permissionMode = mode)}
							class="rounded-lg px-2 py-1 text-[11px] font-medium transition {permissionMode === mode
								? 'bg-gray-900 text-white dark:bg-gray-100 dark:text-gray-900'
								: 'bg-gray-100 text-gray-700 hover:bg-gray-200 dark:bg-gray-800 dark:text-gray-300 dark:hover:bg-gray-700'}"
						>
							{$i18n.t(getToolPermissionLabelKey(mode), { defaultValue: mode })}
						</button>
					{/each}
				</div>
			</div>

			{#if onOpenOrchestratorValves}
				<button
					type="button"
					onclick={() => {
						show = false;
						onOpenOrchestratorValves?.();
					}}
					class="mb-2 flex w-full items-center justify-between rounded-xl px-2 py-1.5 text-left text-xs text-gray-800 hover:bg-gray-100 dark:text-gray-200 dark:hover:bg-gray-800"
				>
					<span>{$i18n.t('echo.composer.orchestrator_valves', { defaultValue: 'Écho parameters' })}</span>
					<Icon name="chevron-right" className="size-3.5 text-gray-400" />
				</button>
			{/if}

			{#if tools.length > 0}
				<div class="border-t border-gray-200 pt-2 dark:border-gray-800">
					<div class="px-1.5 pb-1 text-[10px] font-semibold uppercase tracking-wide text-gray-400">
						{$i18n.t('echo.composer.tools', { defaultValue: 'Tools' })}
					</div>
					<div class="max-h-44 overflow-y-auto">
						{#each tools as tool (tool.id)}
							{@const active = selectedToolIds.includes(tool.id)}
							<div class="flex items-center justify-between gap-1 rounded-lg px-2 py-1.5 hover:bg-gray-100 dark:hover:bg-gray-800">
								<button
									type="button"
									onclick={() => toggleTool(tool.id)}
									class="flex min-w-0 flex-1 items-center gap-2 text-left text-xs text-gray-800 dark:text-gray-200"
								>
									<span class="truncate">{tool.name || tool.id}</span>
									{#if active}
										<Icon name="check" className="size-3.5 shrink-0 text-emerald-500" />
									{/if}
								</button>
								{#if onOpenValves}
									<button
										type="button"
										aria-label={$i18n.t('echo.valves.title', { defaultValue: 'Valves' })}
										onclick={() => {
											show = false;
											onOpenValves?.(tool.id);
										}}
										class="shrink-0 rounded p-1 text-gray-400 hover:bg-gray-200 hover:text-gray-700 dark:hover:bg-gray-700 dark:hover:text-gray-100"
									>
										<Icon name="settings" className="size-3" />
									</button>
								{/if}
							</div>
						{/each}
					</div>
				</div>
			{/if}
		</div>
	{/if}
</div>
