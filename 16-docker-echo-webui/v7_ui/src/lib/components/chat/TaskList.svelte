<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import i18n from '$lib/i18n';
	import { requestEchoTabOpen } from '$lib/stores/echo';
	import Icon from '$lib/components/icons/Icon.svelte';

	export interface TaskListItem {
		id: string;
		content: string;
		status: string;
		depth?: number;
		is_container?: boolean;
		leaves_done?: number;
		leaves_total?: number;
		plan_id?: string;
		plan_file?: string;
		plan_title?: string;
	}

	let {
		tasks = [],
		chatId = '',
		active = true
	}: {
		tasks?: TaskListItem[];
		chatId?: string;
		active?: boolean;
	} = $props();

	let collapsed = $state(false);
	let collapsedParents = $state<Set<string>>(new Set());
	let prevActive = $state(true);

	$effect(() => {
		if (prevActive && !active) collapsed = true;
		prevActive = active;
	});

	function taskDepth(task: TaskListItem): number {
		return task.depth ?? (task.id.includes('.') ? task.id.split('.').length - 1 : 0);
	}

	function toggleParent(id: string) {
		const next = new Set(collapsedParents);
		if (next.has(id)) next.delete(id);
		else next.add(id);
		collapsedParents = next;
	}

	function isHiddenByAncestor(task: TaskListItem, set: Set<string>): boolean {
		if (set.size === 0) return false;
		let cur = task.id;
		while (cur.includes('.')) {
			cur = cur.slice(0, cur.lastIndexOf('.'));
			if (set.has(cur)) return true;
		}
		return false;
	}

	let hasHierarchy = $derived(tasks.some((t) => t.is_container || taskDepth(t) > 0));
	let leaves = $derived(hasHierarchy ? tasks.filter((t) => !t.is_container) : tasks);
	let completedCount = $derived(leaves.filter((t) => t.status === 'completed').length);
	let failedCount = $derived(leaves.filter((t) => t.status === 'failed').length);
	let totalCount = $derived(leaves.length);
	let hasActive = $derived(
		leaves.some((t) => t.status === 'pending' || t.status === 'in_progress' || t.status === 'failed')
	);
	let planMeta = $derived(tasks.find((t) => Boolean(t.plan_id)));
</script>

{#if tasks.length > 0 && hasActive}
	<div class="my-2 rounded-2xl border border-gray-200 bg-white dark:border-gray-800 dark:bg-gray-900">
		<div class="flex items-center justify-between gap-2 px-3.5 py-2">
			<div class="flex min-w-0 items-center gap-1.5 text-xs text-gray-600 dark:text-gray-400">
				<Icon name="check" className="size-3.5 shrink-0" />
				<span class="truncate">
					{$i18n.t('echo.tasks.progress', { completed: completedCount, total: totalCount })}
				</span>
				{#if failedCount > 0}
					<span class="whitespace-nowrap font-medium text-red-500">
						{$i18n.t('echo.tasks.failed_badge', { count: failedCount })}
					</span>
				{/if}
			</div>

			<div class="flex shrink-0 items-center gap-1.5">
				{#if planMeta && chatId}
					<button
						type="button"
						class="rounded-lg px-2 py-0.5 text-[11px] font-medium text-gray-500 transition hover:bg-gray-100 hover:text-gray-800 dark:text-gray-400 dark:hover:bg-gray-800 dark:hover:text-gray-200"
						onclick={() =>
							requestEchoTabOpen(chatId, 'echo-codex', {
								workspace: 'plans',
								file: planMeta?.plan_file || ''
							})}
					>
						{$i18n.t('echo.tasks.open_plan')}
					</button>
				{/if}
				<button
					type="button"
					class="p-1 text-gray-400 transition hover:text-gray-600 dark:hover:text-gray-300"
					aria-label={collapsed ? $i18n.t('echo.tasks.expand') : $i18n.t('echo.tasks.collapse')}
					onclick={() => (collapsed = !collapsed)}
				>
					<Icon name={collapsed ? 'chevron-right' : 'chevron-down'} className="size-3" />
				</button>
			</div>
		</div>

		{#if !collapsed}
			<div class="max-h-[25vh] space-y-0.5 overflow-y-auto px-3.5 pb-2.5">
				{#each tasks as task (task.id)}
					{#if !isHiddenByAncestor(task, collapsedParents)}
						{@const depth = Math.min(taskDepth(task), 4)}
						<div class="py-0.5 text-xs" style="padding-left: {depth * 18}px">
							<div
								class="flex items-start gap-1.5 {depth > 0
									? 'border-l border-gray-200 pl-2 dark:border-gray-800'
									: ''}"
							>
								{#if task.is_container}
									<button
										type="button"
										class="mt-0.5 shrink-0 p-0.5 text-gray-400 hover:text-gray-700 dark:hover:text-gray-200"
										aria-label={collapsedParents.has(task.id)
											? $i18n.t('echo.tasks.expand')
											: $i18n.t('echo.tasks.collapse')}
										onclick={() => toggleParent(task.id)}
									>
										<Icon
											name={collapsedParents.has(task.id) ? 'chevron-right' : 'chevron-down'}
											className="size-2.5"
										/>
									</button>
								{:else if hasHierarchy}
									<span class="w-3.5 shrink-0"></span>
								{/if}

								<span
									class="mt-0.5 shrink-0 font-mono text-[11px] {task.status === 'failed'
										? 'text-red-500'
										: task.status === 'completed'
											? 'text-emerald-500'
											: task.status === 'in_progress'
												? 'animate-pulse text-sky-500'
												: 'text-gray-400'}"
								>
									{task.status === 'completed'
										? '✓'
										: task.status === 'in_progress'
											? '●'
											: task.status === 'failed'
												? '✕'
												: task.status === 'cancelled'
													? '−'
													: '○'}
								</span>

								<span
									class="line-clamp-2 {task.is_container ? 'font-medium ' : ''}{task.status === 'completed'
										? 'text-gray-400 line-through dark:text-gray-500'
										: task.status === 'failed'
											? 'text-red-600 dark:text-red-400'
											: task.status === 'cancelled'
												? 'text-gray-400 line-through dark:text-gray-600'
												: 'text-gray-700 dark:text-gray-300'}"
								>
									<span class="mr-1 font-mono opacity-60">{task.id}</span>{task.content}
									{#if task.is_container && typeof task.leaves_total === 'number'}
										<span class="ml-1.5 text-[11px] opacity-60">
											({task.leaves_done ?? 0}/{task.leaves_total})
										</span>
									{/if}
								</span>
							</div>
						</div>
					{/if}
				{/each}
			</div>
		{/if}
	</div>
{/if}
