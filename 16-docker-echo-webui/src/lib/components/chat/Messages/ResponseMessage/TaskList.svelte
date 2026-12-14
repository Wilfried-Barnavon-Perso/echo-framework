<script lang="ts">
	import { getContext } from 'svelte';
	import { slide } from 'svelte/transition';
	import { requestEchoTabOpen } from '$lib/stores/echo';
	import TaskListIcon from '$lib/components/icons/TaskList.svelte';
	import ChevronDown from '$lib/components/icons/ChevronDown.svelte';
	import ChevronRight from '$lib/components/icons/ChevronRight.svelte';
	import ChevronUp from '$lib/components/icons/ChevronUp.svelte';

	const i18n: any = getContext('i18n');

	export let tasks: Array<{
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
	}> = [];
	export let chatId: string = '';
	export let active: boolean = true;

	type TaskItem = (typeof tasks)[number];

	let collapsed = false;
	let prevActive = active;
	$: {
		if (prevActive && !active) {
			collapsed = true;
		}
		prevActive = active;
	}

	let collapsedParents: Set<string> = new Set();

	const toggleParent = (id: string) => {
		const next = new Set(collapsedParents);
		if (next.has(id)) {
			next.delete(id);
		} else {
			next.add(id);
		}
		collapsedParents = next;
	};

	const isHiddenByAncestor = (task: TaskItem, collapsedSet: Set<string>): boolean => {
		if (collapsedSet.size === 0) return false;
		let cur = task.id;
		while (cur.includes('.')) {
			cur = cur.slice(0, cur.lastIndexOf('.'));
			if (collapsedSet.has(cur)) return true;
		}
		return false;
	};
	const taskDepth = (task: TaskItem): number =>
		task.depth ?? (task.id.includes('.') ? task.id.split('.').length - 1 : 0);

	$: hasHierarchy = tasks.some((t) => t.is_container || taskDepth(t) > 0);
	$: leaves = hasHierarchy ? tasks.filter((t) => !t.is_container) : tasks;
	$: completedCount = leaves.filter((t) => t.status === 'completed').length;
	$: failedCount = leaves.filter((t) => t.status === 'failed').length;
	$: totalCount = leaves.length;
	$: hasActive = leaves.some(
		(t) => t.status === 'pending' || t.status === 'in_progress' || t.status === 'failed'
	);
	$: planMeta = tasks.find((t) => Boolean(t.plan_id));
</script>

{#if tasks.length > 0 && hasActive}
	<div
		class="my-2 rounded-2xl border border-gray-50 dark:border-gray-850 bg-white dark:bg-gray-900"
		transition:slide={{ duration: 200 }}
	>
		<!-- Header -->
		<div class="flex items-center justify-between gap-2 px-3.5 py-2">
			<div class="flex items-center gap-1.5 min-w-0 text-xs text-gray-600 dark:text-gray-400">
				<TaskListIcon className="w-3.5 h-3.5 flex-shrink-0" />
				<span class="truncate">
					{$i18n.t('echo.tasks.progress', { completed: completedCount, total: totalCount })}
				</span>
				{#if failedCount > 0}
					<span class="text-red-500 font-medium whitespace-nowrap">
						{$i18n.t('echo.tasks.failed_badge', { count: failedCount })}
					</span>
				{/if}
			</div>

			<div class="flex items-center gap-1.5 flex-shrink-0">
				{#if planMeta && chatId}
					<button
						type="button"
						class="px-2 py-0.5 rounded-lg text-[11px] font-medium text-gray-500 hover:text-gray-800 dark:text-gray-400 dark:hover:text-gray-200 hover:bg-gray-100 dark:hover:bg-gray-800 transition-colors"
						on:click={() =>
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
					class="p-1 text-gray-400 hover:text-gray-600 dark:hover:text-gray-300 transition-colors"
					on:click={() => (collapsed = !collapsed)}
					aria-label={collapsed ? $i18n.t('echo.tasks.expand') : $i18n.t('echo.tasks.collapse')}
				>
					{#if collapsed}
						<ChevronUp className="w-2.5 h-2.5" />
					{:else}
						<ChevronDown className="w-2.5 h-2.5" />
					{/if}
				</button>
			</div>
		</div>

		<!-- Task list -->
		{#if !collapsed}
			<div
				class="max-h-[25vh] overflow-y-auto px-3.5 pb-2.5 space-y-0.5"
				transition:slide={{ duration: 150 }}
			>
				{#each tasks as task (task.id)}
					{#if !isHiddenByAncestor(task, collapsedParents)}
						<div
							class="py-0.5 text-xs"
							style="padding-left: {Math.min(taskDepth(task), 4) * 18}px"
						>
							<div
								class="flex items-start gap-1.5 {taskDepth(task) > 0
									? 'border-l border-gray-200 dark:border-gray-800 pl-2'
									: ''}"
							>
							{#if task.is_container}
								<button
									type="button"
									class="flex-shrink-0 mt-0.5 p-0.5 text-gray-400 hover:text-gray-600 dark:hover:text-gray-300 transition-colors"
									on:click={() => toggleParent(task.id)}
									aria-label={collapsedParents.has(task.id)
										? $i18n.t('echo.tasks.expand')
										: $i18n.t('echo.tasks.collapse')}
								>
									{#if collapsedParents.has(task.id)}
										<ChevronRight className="w-2.5 h-2.5" />
									{:else}
										<ChevronDown className="w-2.5 h-2.5" />
									{/if}
								</button>
							{:else if hasHierarchy}
								<span class="w-3.5 flex-shrink-0"></span>
							{/if}

							<span
								class="flex-shrink-0 mt-0.5 {task.status === 'failed'
									? 'text-red-500'
									: 'text-gray-400 dark:text-gray-500'}"
							>
								{#if task.status === 'completed'}
									<svg
										class="w-3.5 h-3.5"
										viewBox="0 0 24 24"
										fill="none"
										stroke="currentColor"
										stroke-width="2.5"
									>
										<path d="M5 13l4 4L19 7" stroke-linecap="round" stroke-linejoin="round" />
									</svg>
								{:else if task.status === 'in_progress'}
									<svg
										class="w-3.5 h-3.5 animate-spin"
										viewBox="0 0 24 24"
										fill="none"
										stroke="currentColor"
										stroke-width="2.5"
									>
										<path d="M12 3a9 9 0 1 0 9 9" stroke-linecap="round" />
									</svg>
								{:else if task.status === 'failed'}
									<svg
										class="w-3.5 h-3.5"
										viewBox="0 0 24 24"
										fill="none"
										stroke="currentColor"
										stroke-width="2.2"
									>
										<circle cx="12" cy="12" r="9" />
										<path d="M15 9l-6 6M9 9l6 6" stroke-linecap="round" stroke-linejoin="round" />
									</svg>
								{:else if task.status === 'cancelled'}
									<svg
										class="w-3.5 h-3.5"
										viewBox="0 0 24 24"
										fill="none"
										stroke="currentColor"
										stroke-width="2"
									>
										<circle cx="12" cy="12" r="9" stroke-dasharray="4 3" />
									</svg>
								{:else}
									<svg
										class="w-3.5 h-3.5"
										viewBox="0 0 24 24"
										fill="none"
										stroke="currentColor"
										stroke-width="2"
									>
										<circle cx="12" cy="12" r="9" />
									</svg>
								{/if}
							</span>

							<span
								class="line-clamp-2 {task.is_container ? 'font-medium ' : ''}{task.status === 'completed'
									? 'line-through text-gray-400 dark:text-gray-500'
									: task.status === 'failed'
										? 'text-red-600 dark:text-red-400'
										: task.status === 'cancelled'
											? 'line-through text-gray-400 dark:text-gray-600'
											: 'text-gray-700 dark:text-gray-300'}"
							>
								<span class="opacity-60 font-mono mr-1">{task.id}</span>{task.content}{#if task.is_container && typeof task.leaves_total === 'number'}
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
